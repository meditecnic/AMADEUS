from __future__ import annotations

import asyncio
import json
from weakref import ref

import httpx
import pytest

from app.services import provider_adapters
from app.services.deepseek import DeepSeekService
from app.services.model_catalog import model_catalog
from app.services.provider_adapters import (
    GeminiAdapter,
    OpenAICompatibleAdapter,
    OpenAIResponsesAdapter,
)
from app.services.provider_runtime import deepseek_service, provider_registry


def test_model_pool_reuses_client_across_requests_but_not_across_event_loops(monkeypatch):
    seen_transports: list[httpx.AsyncHTTPTransport] = []
    closed_transports: set[httpx.AsyncHTTPTransport] = set()
    requests: list[httpx.Request] = []
    original_aclose = httpx.AsyncHTTPTransport.aclose

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if self not in seen_transports:
            seen_transports.append(self)
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "offline-model"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    async def track_aclose(self) -> None:
        closed_transports.add(self)
        await original_aclose(self)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "aclose", track_aclose)
    adapters = [
        DeepSeekService(),
        OpenAICompatibleAdapter(
            provider_id="fake-compatible", base_url="https://compatible.example/v1",
            default_model="offline-model", message_builder=deepseek_service.build_persona_messages,
        ),
    ]

    async def run_turns():
        for adapter in adapters:
            await adapter.list_models(api_key="offline")
            result = await adapter.complete_json([{"role": "user", "content": "test"}], api_key="offline")
            assert result == {"ok": True}

    asyncio.run(run_turns())
    assert len(seen_transports) == 2
    assert not (set(seen_transports) & closed_transports)
    assert [item.extensions["timeout"]["read"] for item in requests] == [20, 30, 20, 30]

    async def run_next_loop():
        await run_turns()
        await provider_adapters.close_model_http_clients()
        assert set(seen_transports[2:]).issubset(closed_transports)
        await run_turns()
        await provider_adapters.close_model_http_clients()

    asyncio.run(run_next_loop())
    assert len(seen_transports) == 6
    assert set(seen_transports[2:]).issubset(closed_transports)


async def test_model_pool_does_not_retain_a_replaced_adapter(monkeypatch):
    async def handle(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "offline-model"}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)

    async def discover_models():
        adapter = OpenAICompatibleAdapter(
            provider_id="custom:replace", base_url="https://offline-check.invalid/v1",
            default_model="offline-model", message_builder=deepseek_service.build_persona_messages,
        )
        assert await adapter.list_models(api_key="offline") == [{"id": "offline-model"}]
        return ref(adapter)

    old_adapter = await discover_models()
    try:
        assert old_adapter() is None
    finally:
        await provider_adapters.close_model_http_clients()


@pytest.mark.asyncio
async def test_openai_compatible_stream_preserves_canonical_persona_and_tools():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=(
                'data: {"choices":[{"delta":{"content":"[EMO:neutral] テスト"}}]}\n\n'
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1","type":"function","function":{"name":"search_web","arguments":"{}"}}]}}]}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )

    adapter = OpenAICompatibleAdapter(
        provider_id="fake-compatible",
        base_url="https://compatible.example/v1",
        default_model="fake-chat",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )

    chunks = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "你好"}],
            api_key="provider-secret",
            system_prompt="SYSTEM",
            tools=[{"type": "function", "function": {"name": "search_web"}}],
            tool_choice="auto",
        )
    ]

    payload = json.loads(requests[0].content)
    assert requests[0].url.path == "/v1/chat/completions"
    assert "[EMO:neutral|" in payload["messages"][0]["content"]
    assert payload["messages"][-1]["content"] == "你好"
    assert payload["tools"][0]["function"]["name"] == "search_web"
    assert chunks[0]["content"] == "[EMO:neutral] テスト"
    assert chunks[1]["tool_calls"][0]["function"]["name"] == "search_web"


@pytest.mark.asyncio
@pytest.mark.parametrize(("base_url", "model"), [
    ("http://127.0.0.1:11434/v1", "qwen3:8b"),
    ("https://api.siliconflow.cn/v1", "uncataloged-chat"),
])
async def test_custom_model_discovery_keeps_tools_without_catalog_metadata(base_url, model):
    provider_id = "custom:2bf5a98b-0468-4d54-af93-2d8991f1405d"
    tools = [{"type": "function", "function": {"name": "web_search"}}]

    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": model}]})
        payload = json.loads(request.content)
        assert payload["model"] == model
        assert payload.get("tools") == tools
        assert payload.get("tool_choice") == "auto"
        return httpx.Response(200, text="data: [DONE]\n\n")

    adapter = OpenAICompatibleAdapter(
        provider_id=provider_id,
        base_url=base_url,
        default_model=model,
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    discovered = await adapter.list_models(api_key="fake")
    assert [row["id"] for row in discovered] == [model]
    model_catalog.reconcile(provider_id, [model], discovered, base_url=base_url)
    async for _ in adapter.get_chat_stream(
        active_history=[{"role": "user", "content": "hello"}],
        api_key="fake", tools=tools, tool_choice="auto",
    ):
        pass


@pytest.mark.asyncio
async def test_openai_compatible_isolated_stream_bypasses_persona_envelope():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="data: [DONE]\n\n")

    adapter = OpenAICompatibleAdapter(
        provider_id="fake-compatible",
        base_url="https://compatible.example/v1",
        default_model="fake-chat",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    history = [{"role": "user", "content": "SOURCE JSON"}]
    _ = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=history,
            memory_summary="SECRET MEMORY",
            api_key="provider-secret",
            system_prompt="ISOLATED RENDERER",
            isolated=True,
        )
    ]

    payload = json.loads(requests[0].content)
    assert payload["messages"] == [
        {"role": "system", "content": "ISOLATED RENDERER"},
        *history,
    ]


@pytest.mark.asyncio
async def test_compatible_translation_hides_reasoning_across_content_parts():
    answer = "可见译文"
    parts = [
        {"type": "text", "text": "  <think>hidden fixture"},
        {"type": "reasoning", "text": "structured fixture"},
        {"type": "output_text", "text": f"</think> {answer}  "},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": parts}}]})

    adapter = OpenAICompatibleAdapter(
        provider_id="fake-compatible", base_url="https://offline.invalid/v1",
        default_model="fake-chat", message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )

    assert await adapter.translate_to_zh("原文", api_key="fake") == answer


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["compatible", "deepseek", "responses", "gemini"])
async def test_json_mode_declined_once_for_memory_and_title(kind, monkeypatch):
    sent = []
    field = {"responses": "text", "gemini": "responseMimeType"}.get(kind, "response_format")

    def handler(request):
        body = json.loads(request.content)
        sent.append(field in body.get("generationConfig", body))
        if sent[-1]:
            return httpx.Response(400, json={"error": "json_object unsupported"})
        result = '{"observations":[]}' if len(sent) == 2 else '{"title":"星图"}'
        if kind == "responses":
            return httpx.Response(200, json={"output_text": result})
        if kind == "gemini":
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": result}]}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

    transport = httpx.MockTransport(handler)
    options = dict(message_builder=deepseek_service.build_persona_messages, transport=transport)
    if kind == "compatible":
        adapter = OpenAICompatibleAdapter(provider_id="custom", base_url="https://plain.example/v1",
                                          default_model="plain", **options)
    elif kind == "deepseek":
        client = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
        adapter = DeepSeekService()
    else:
        adapter = (GeminiAdapter if kind == "gemini" else OpenAIResponsesAdapter)(**options)
    args = dict(api_key="test", model="json-fallback-test")
    assert await adapter.complete_json([{"role": "user", "content": "提取 JSON"}], **args) == {"observations": []}
    assert await adapter.complete_json([{"role": "user", "content": "标题 JSON"}], **args) == {"title": "星图"}
    assert sent == [True, False, False]


@pytest.mark.asyncio
async def test_unrelated_bad_request_does_not_disable_json():
    sent = []

    def handler(request):
        sent.append("response_format" in json.loads(request.content))
        if len(sent) == 1:
            return httpx.Response(400, json={"error": "context too long"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    adapter = OpenAICompatibleAdapter(
        provider_id="custom", base_url="https://other.example/v1", default_model="json-fallback-test",
        message_builder=deepseek_service.build_persona_messages, transport=httpx.MockTransport(handler),
    )
    with pytest.raises(provider_adapters.ProviderRequestError):
        await adapter.complete_json([], api_key="test")
    assert await adapter.complete_json([], api_key="test") == {"ok": True}
    assert sent == [True, True]


@pytest.mark.asyncio
async def test_openai_compatible_structured_output_and_model_listing():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "model-z"}, {"id": "model-a"}]},
            )
        payload = json.loads(request.content)
        assert payload["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok": true}'}}]},
        )

    adapter = OpenAICompatibleAdapter(
        provider_id="fake-compatible",
        base_url="https://compatible.example/v1/",
        default_model="fake-chat",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )

    result = await adapter.complete_json(
        [{"role": "user", "content": "Return JSON"}],
        api_key="provider-secret",
    )
    models = await adapter.list_models(api_key="provider-secret")

    assert result == {"ok": True}
    assert models == [{"id": "model-z"}, {"id": "model-a"}]


def test_glm_and_custom_are_registered_without_kimi():
    definitions = {row.id: row for row in provider_registry.list_definitions()}

    assert set(definitions) == {"deepseek", "glm", "custom", "openai", "chatgpt", "gemini"}
    assert "kimi" not in definitions
    assert definitions["glm"].default_model == "glm-5.3"
    assert definitions["custom"].base_url_configurable is True
    assert definitions["custom"].credential_required is False
    assert definitions["glm"].capabilities.tools is True


@pytest.mark.asyncio
async def test_optional_credential_compatible_adapter_omits_authorization_header():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "local-model"}]})

    adapter = OpenAICompatibleAdapter(
        provider_id="local",
        base_url="http://127.0.0.1:1234/v1",
        default_model="local-model",
        message_builder=deepseek_service.build_persona_messages,
        credential_required=False,
        transport=httpx.MockTransport(handler),
    )

    assert await adapter.list_models(api_key=None) == [{"id": "local-model"}]
    assert "authorization" not in requests[0].headers


@pytest.mark.asyncio
async def test_openai_responses_stream_uses_instructions_and_delta_events():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=(
                'data: {"type":"response.output_text.delta","delta":"[EMO:intellectual] 仮説を検証するわ。"}\n\n'
                'data: {"type":"response.completed"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )

    adapter = OpenAIResponsesAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    chunks = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "验证这个假设"}],
            api_key="openai-secret",
            model="gpt-5.6-luna",
            reasoning_effort="high",
        )
    ]

    payload = json.loads(requests[0].content)
    assert requests[0].url.path == "/v1/responses"
    assert "[EMO:neutral|" in payload["instructions"]
    assert payload["input"][-1]["content"] == "验证这个假设"
    assert payload["reasoning"] == {"effort": "high"}
    assert chunks == [
        {"content": "[EMO:intellectual] 仮説を検証するわ。", "tool_calls": None}
    ]


@pytest.mark.asyncio
async def test_openai_responses_isolated_stream_bypasses_persona_envelope():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text='data: {"type":"response.completed"}\n\n',
            headers={"content-type": "text/event-stream"},
        )

    adapter = OpenAIResponsesAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    _ = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "SOURCE JSON"}],
            memory_summary="SECRET MEMORY",
            api_key="openai-secret",
            system_prompt="ISOLATED RENDERER",
            isolated=True,
        )
    ]

    payload = json.loads(requests[0].content)
    assert payload["instructions"] == "ISOLATED RENDERER"
    assert payload["input"] == [{"role": "user", "content": "SOURCE JSON"}]


@pytest.mark.asyncio
async def test_gemini_stream_maps_persona_roles_and_native_parts():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=(
                'data: {"candidates":[{"content":{"parts":[{"text":"[EMO:neutral] データを確認したわ。"}]},"finishReason":"STOP"}]}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )

    adapter = GeminiAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    chunks = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "检查数据"}],
            api_key="gemini-secret",
            model="gemini-3.6-flash",
            reasoning_effort="low",
        )
    ]

    payload = json.loads(requests[0].content)
    assert requests[0].url.path.endswith(
        "/models/gemini-3.6-flash:streamGenerateContent"
    )
    assert "[EMO:neutral|" in payload["systemInstruction"]["parts"][0]["text"]
    assert payload["contents"][-1] == {
        "role": "user",
        "parts": [{"text": "检查数据"}],
    }
    assert payload["generationConfig"]["thinkingConfig"] == {
        "thinkingLevel": "low"
    }
    assert chunks[0]["content"] == "[EMO:neutral] データを確認したわ。"
    assert chunks[0]["tool_calls"] is None


@pytest.mark.asyncio
async def test_gemini_same_event_text_and_function_call_stay_one_chunk():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=(
                'data: {"candidates":[{"content":{"parts":['
                '{"text":"前言"},'
                '{"functionCall":{"name":"recall_memory","args":{"needs":["pet"]}}}'
                ']},"finishReason":"STOP"}]}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )

    adapter = GeminiAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    chunks = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "宠物"}],
            api_key="gemini-secret",
            model="gemini-3.5-flash",
        )
    ]
    assert len(chunks) == 1
    assert chunks[0]["content"] == "前言"
    assert chunks[0]["tool_calls"][0]["function"]["name"] == "recall_memory"
    assert chunks[0]["tool_calls"][0]["id"].startswith("gemini-")


@pytest.mark.asyncio
async def test_gemini_isolated_stream_bypasses_persona_envelope():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text='data: {"candidates":[]}\n\n',
            headers={"content-type": "text/event-stream"},
        )

    adapter = GeminiAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    _ = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "SOURCE JSON"}],
            memory_summary="SECRET MEMORY",
            api_key="gemini-secret",
            system_prompt="ISOLATED RENDERER",
            isolated=True,
        )
    ]

    payload = json.loads(requests[0].content)
    assert payload["systemInstruction"] == {
        "parts": [{"text": "ISOLATED RENDERER"}]
    }
    assert payload["contents"] == [
        {"role": "user", "parts": [{"text": "SOURCE JSON"}]}
    ]


def test_openai_and_gemini_native_providers_are_registered():
    definitions = {row.id: row for row in provider_registry.list_definitions()}

    assert definitions["openai"].default_model == "gpt-6-luna"
    assert "reasoning_effort" in definitions["openai"].capabilities.parameters
    assert definitions["gemini"].default_model == "gemini-4-hydrogen"
    assert definitions["gemini"].capabilities.model_discovery is True


@pytest.mark.asyncio
async def test_glm_native_thinking_payload_is_model_controlled():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=(
                'data: {"choices":[{"delta":{"content":"[EMO:neutral] 検証するわ。"}}]}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )

    adapter = OpenAICompatibleAdapter(
        provider_id="glm",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-5.2",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )

    _ = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "验证"}],
            api_key="glm-secret",
            model="glm-5.2",
            reasoning_effort="minimal",
        )
    ]

    payload = json.loads(requests[0].content)
    assert payload["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in payload


@pytest.mark.asyncio
async def test_custom_compatible_provider_never_guesses_reasoning_parameters():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text="data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    adapter = OpenAICompatibleAdapter(
        provider_id="custom",
        base_url="http://127.0.0.1:1234/v1",
        default_model="unknown-local",
        message_builder=deepseek_service.build_persona_messages,
        credential_required=False,
        transport=httpx.MockTransport(handler),
    )

    _ = [
        chunk
        async for chunk in adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "验证"}],
            api_key=None,
            reasoning_effort="high",
        )
    ]

    payload = json.loads(requests[0].content)
    assert "thinking" not in payload
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("model_id", ["gpt-6.2-astra", "gpt-6.2-sol"])
@pytest.mark.parametrize(("requested", "expected"), [(None, "medium"), ("none", "low"), ("max", "max")])
async def test_custom_openai_gpt62_chat_completions_uses_supported_effort_without_functions(
    model_id, requested, expected,
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')

    adapter = OpenAICompatibleAdapter(
        provider_id="custom:00000000-0000-0000-0000-000000000001",
        base_url="https://api.openai.com/v1",
        default_model=model_id,
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in adapter.get_chat_stream(
        [{"role": "user", "content": "Hello"}], api_key="fake", isolated=True,
        tools=[{"type": "function", "function": {"name": "lookup"}}],
        tool_choice="auto", reasoning_effort=requested, max_output_tokens=512,
    )]
    assert chunks[0]["content"] == "OK"
    (request,) = requests
    payload = json.loads(request.content)
    assert request.url.path == "/v1/chat/completions"
    assert payload["model"] == model_id
    assert payload["reasoning_effort"] == expected
    assert payload["max_completion_tokens"] == 512
    assert not {"tools", "tool_choice", "temperature", "reasoning"} & payload.keys()


@pytest.mark.parametrize(("url", "model", "effort", "want"), [
    ("https://api.minimax.io/v1", "MiniMax-M3", "enabled", {"thinking": {"type": "adaptive"}, "reasoning_split": True}),
    ("https://api.minimax.cn/v1", "MiniMax-M3", "disabled", {"thinking": {"type": "disabled"}, "reasoning_split": True}),
    ("https://api.minimax.io/v1", "MiniMax-M4", "xhigh", {"reasoning_effort": "xhigh", "reasoning_split": True}),
    ("https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "low", {"reasoning_effort": "low", "reasoning_split": True}),
    ("https://api.kimi.ai/coding/v1", "k3.1-pro", "high", {"reasoning_effort": "high"}),
    ("https://api.z.ai/api/paas/v4", "glm-5.4", "low", {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}),
    ("https://api.x.ai/v1", "grok-4.7", "medium", {"reasoning_effort": "medium"}),
    ("https://api.openai.com/v1", "gpt-6-luna", "high", {"reasoning_effort": "none"}),
])
async def test_official_chat_payload_and_visible_text(url, model, effort, want):
    payloads = []

    def handle(request):
        payloads.append(json.loads(request.content))
        parts = [
            {"type": "reasoning", "text": "PRIVATE"},
            {"type": "text", "text": "OK"},
        ]
        chunk = {"choices": [{"delta": {"content": parts, "reasoning_content": "PRIVATE"}}]}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

    adapter = OpenAICompatibleAdapter(
        provider_id="custom", base_url=url, default_model=model,
        message_builder=deepseek_service.build_persona_messages, transport=httpx.MockTransport(handle),
    )
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {
        "type": "object", "properties": {"id": {"enum": ["a", "b"], "pattern": "[[a]"}},
    }}}]
    chunks = [item async for item in adapter.get_chat_stream(
        [{"role": "user", "content": "Hello"}], api_key="fake", isolated=True,
        tools=tools, tool_choice="auto", reasoning_effort=effort,
    )]
    assert [item["content"] for item in chunks] == ["OK"]
    payload, = payloads
    assert payload["model"] == model
    assert {key: payload[key] for key in ("thinking", "reasoning_effort", "reasoning_split") if key in payload} == want
    schema = payload["tools"][0]["function"]["parameters"]
    if model == "k3.1-pro":
        assert "temperature" not in payload
        assert schema["properties"]["id"]["type"] == "string"
    if model == "grok-4.7":
        assert schema["required"] == []
        assert schema["properties"]["id"]["pattern"] == r"[\[a]"
    if model == "glm-5.4":
        assert payload["tool_stream"] is True
    if model == "gpt-6-luna":
        assert payload["tool_choice"] == "auto"


async def test_openai_gpt62_responses_retains_functions_and_uses_low_effort_for_auxiliary_work():
    payloads = []

    def handler(request):
        assert request.url.path == "/v1/responses"
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload.get("stream"):
            return httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"OK"}\n\n')
        return httpx.Response(200, json={"output_text": '{"ok": true}'})

    adapter = OpenAIResponsesAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    messages = [{"role": "user", "content": "Hello"}]
    chunks = [chunk async for chunk in adapter.get_chat_stream(
        messages, api_key="fake", model="gpt-6.2-sol", isolated=True,
        tools=[{"type": "function", "function": {"name": "lookup"}}],
        tool_choice="auto", reasoning_effort="xhigh",
    )]
    assert chunks[0]["content"] == "OK"
    assert await adapter.complete_json(messages, api_key="fake", model="gpt-6.2-sol") == {"ok": True}
    stream, auxiliary = payloads
    assert stream["tools"][0]["name"] == "lookup"
    assert stream["tool_choice"] == "auto" and stream["reasoning"] == {"effort": "xhigh"}
    assert auxiliary["reasoning"] == {"effort": "low"}


async def test_newly_discovered_builtin_model_gets_the_tools_but_no_guessed_effort():
    payloads = []

    def handler(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')

    model_id = "glm-newly-discovered"
    adapter = OpenAICompatibleAdapter(
        provider_id="glm", base_url="https://compatible.invalid/v1", default_model=model_id,
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    model_catalog.reconcile("glm", [model_id])
    try:
        chunks = [chunk async for chunk in adapter.get_chat_stream(
            [{"role": "user", "content": "Hello"}], api_key="fake", isolated=True,
            tools=[{"type": "function", "function": {"name": "lookup"}}],
            tool_choice="auto", reasoning_effort="high",
        )]
    finally:
        model_catalog.clear_discovery("glm")

    assert chunks[0]["content"] == "OK"
    (payload,) = payloads
    assert [tool["function"]["name"] for tool in payload["tools"]] == ["lookup"]
    assert not {"thinking", "reasoning_effort"} & payload.keys()


@pytest.mark.parametrize("compatible", [False, True])
async def test_openai_discovery_omits_models_for_other_endpoints(compatible):
    def handler(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": model} for model in (
            "gpt-6.2-sol", "gpt-6.2-sol-healthcare", "gpt-4o-audio-preview", "text-embedding-3-large", "gpt-image-1",
        )]})

    options = {
        "message_builder": deepseek_service.build_persona_messages,
        "transport": httpx.MockTransport(handler),
    }
    if compatible:
        adapter = OpenAICompatibleAdapter(
            provider_id="custom", base_url="https://api.openai.com/v1", default_model="gpt-6.2-sol", **options,
        )
    else:
        adapter = OpenAIResponsesAdapter(**options)
    models = await adapter.list_models(api_key="fake")
    assert [row["id"] for row in models] == (
        ["gpt-6.2-sol"] if compatible else ["gpt-6.2-sol", "gpt-6.2-sol-healthcare"]
    )


async def test_gemini_discovery_reads_every_page_and_preserves_display_names():
    tokens = []

    def handler(request):
        assert request.url.path == "/v1beta/models"
        token = request.url.params.get("pageToken")
        tokens.append(token)
        if token is None:
            return httpx.Response(200, json={"models": [
                {"name": "models/embed-only", "supportedGenerationMethods": ["embedContent"]},
            ], "nextPageToken": "page-2"})
        return httpx.Response(200, json={"models": [{
            "name": "models/gemini-new", "displayName": "Gemini New",
            "supportedGenerationMethods": ["generateContent"], "inputTokenLimit": 1000,
        }]})

    adapter = GeminiAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    models = await adapter.list_models(api_key="fake")
    assert tokens == [None, "page-2"]
    assert [(row["id"], row["display_name"], row["context_window"]) for row in models] == [
        ("gemini-new", "Gemini New", 1000),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_id", "model", "kwargs", "thinking_fields"),
    [
        ("glm", "glm-5.2", {}, {"thinking": {"type": "disabled"}}),
        (
            "glm", "glm-5.2", {"reasoning_effort": "low"},
            {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
        ),
        ("deepseek", "deepseek-flash", {}, {"thinking": {"type": "disabled"}}),
        ("glm", "uncatalogued", {}, {}),
        ("custom:00000000-0000-0000-0000-000000000001", "glm-5.2", {}, {}),
        (
            "custom:00000000-0000-0000-0000-000000000001", "glm-5.2",
            {"reasoning_effort": "low"}, {},
        ),
    ],
)
async def test_compatible_auxiliary_thinking_follows_the_catalog(
    provider_id, model, kwargs, thinking_fields
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    adapter = OpenAICompatibleAdapter(
        provider_id=provider_id,
        base_url="https://compatible.example/v1",
        default_model="local-model",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    result = await adapter.complete_json(
        [{"role": "user", "content": "Return JSON"}],
        api_key="test-key", model=model, **kwargs,
    )

    assert result == {"ok": True}
    (payload,) = requests
    assert {
        key: payload[key]
        for key in ("thinking", "reasoning_effort", "reasoning") if key in payload
    } == thinking_fields


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter_type", "response", "config_field", "effort_field", "default_effort"),
    [
        (OpenAIResponsesAdapter, {"output_text": '{"ok": true}'}, "reasoning", "effort", "none"),
        (
            GeminiAdapter,
            {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]},
            "thinkingConfig", "thinkingLevel", "low",
        ),
    ],
)
async def test_native_auxiliary_thinking_is_lowest_unless_requested(
    adapter_type, response, config_field, effort_field, default_effort
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response)

    adapter = adapter_type(
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    await adapter.translate_to_zh("こんにちは", api_key="test-key")

    def thinking_config(payload):
        return payload.get("generationConfig", payload)[config_field]

    assert thinking_config(requests[0]) == {effort_field: default_effort}
    result = await adapter.complete_json(
        [{"role": "user", "content": "Return JSON"}],
        api_key="test-key", reasoning_effort="high",
    )
    assert result == {"ok": True}
    assert thinking_config(requests[1]) == {effort_field: "high"}


# ---------------------------------------------------------------------------
# MEMORY-V11-S3E-3: D38 identity-aware compression construction.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openai_compatible_compression_uses_d38_identity_contract():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "比較中、候補Bの確認待ち"}}]},
        )

    adapter = OpenAICompatibleAdapter(
        provider_id="fake-compatible",
        base_url="https://compatible.example/v1",
        default_model="fake-chat",
        message_builder=deepseek_service.build_persona_messages,
        transport=httpx.MockTransport(handler),
    )
    history = [{"role": "user", "content": "こんにちは"}]
    result = await adapter.compress_history(
        history=history,
        api_key="provider-secret",
        old_summary="",
        model="fake-chat",
        identity_mode="self",
    )
    assert result == "比較中、候補Bの確認待ち"
    self_payload = json.loads(requests[0].content)
    sys_self = self_payload["messages"][0]["content"]
    assert "利用者を岡部と決めつけない" in sys_self
    assert "ユーザーは岡部と呼ぶ" not in sys_self
    assert "紅莉栖の会話メモ" in sys_self
    assert "比較中" not in sys_self

    await adapter.compress_history(
        history=history,
        api_key="provider-secret",
        old_summary="",
        model="fake-chat",
        identity_mode="okabe",
    )
    okabe_payload = json.loads(requests[1].content)
    assert "ユーザーは岡部と呼ぶ" in okabe_payload["messages"][0]["content"]

    await adapter.compress_history(
        history=history,
        api_key="provider-secret",
        old_summary="比較中、候補Bの確認待ち",
        model="fake-chat",
        identity_mode="self",
    )
    with_old_payload = json.loads(requests[2].content)
    user_content = with_old_payload["messages"][1]["content"]
    assert "比較中、候補Bの確認待ち" in user_content
    assert "これまでの作業コンテキスト" in user_content
