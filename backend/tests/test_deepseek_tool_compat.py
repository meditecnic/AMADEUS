import json

import httpx
import pytest

from app.services import deepseek
from app.services.deepseek import DeepSeekService, build_chat_payload
from app.services.turn_tool_orchestrator import build_v11_web_evidence_context


def test_v4_pro_tool_routing_disables_thinking_and_keeps_forced_choice():
    forced_search = {
        "type": "function",
        "function": {"name": "web_search"},
    }
    payload = build_chat_payload(
        model="deepseek-v4-pro",
        messages=[{"role": "user", "content": "search the web"}],
        temperature=0.8,
        tools=[{"type": "function", "function": {"name": "web_search"}}],
        tool_choice=forced_search,
        reasoning_effort="xhigh",
    )

    assert payload["thinking"] == {"type": "disabled"}
    assert payload["tool_choice"] == forced_search
    assert "reasoning_effort" not in payload


def test_v4_pro_final_answer_keeps_thinking_without_tool_parameters():
    payload = build_chat_payload(
        model="deepseek-v4-pro",
        messages=[{"role": "user", "content": "answer from the search result"}],
        temperature=0.8,
        tools=None,
        tool_choice=None,
        reasoning_effort="high",
    )

    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "high"
    assert "tools" not in payload
    assert "tool_choice" not in payload


def test_v4_flash_any_tools_disables_thinking_even_with_auto_choice():
    """Slice A: any tools payload must close thinking (no reasoning_content round-trip)."""
    payload = build_chat_payload(
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "search the web"}],
        temperature=0.8,
        tools=[{"type": "function", "function": {"name": "web_search"}}],
        tool_choice="auto",
        reasoning_effort="high",
    )

    assert payload["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in payload
    assert payload["tools"][0]["function"]["name"] == "web_search"
    assert "tool_choice" not in payload


def test_v4_pro_tools_without_choice_disables_thinking():
    payload = build_chat_payload(
        model="deepseek-v4-pro",
        messages=[{"role": "user", "content": "search"}],
        temperature=0.5,
        tools=[{"type": "function", "function": {"name": "web_search"}}],
        tool_choice=None,
        reasoning_effort="max",
    )

    assert payload["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in payload
    assert "tools" in payload


def test_v4_flash_final_answer_uses_native_thinking_effort():
    payload = build_chat_payload(
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "answer carefully"}],
        temperature=0.0,
        tools=None,
        tool_choice=None,
        reasoning_effort="max",
    )

    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "max"
    assert "tools" not in payload


def test_flash_alias_request_id_uses_catalog_thinking_payload():
    payload = build_chat_payload(
        model="deepseek-flash",
        messages=[{"role": "user", "content": "answer carefully"}],
        temperature=0.0,
        tools=None,
        tool_choice=None,
        reasoning_effort="high",
    )

    assert payload["model"] == "deepseek-flash"
    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_v4_flash_no_longer_injects_prompt_depth(monkeypatch):
    captured: dict = {}

    class _Response:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aiter_lines(self):
            yield "data: [DONE]"

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method, url, *, json, headers):
            captured["payload"] = json
            return _Response()

    monkeypatch.setattr(deepseek.httpx, "AsyncClient", lambda **_kwargs: _Client())
    service = DeepSeekService()
    original_system = "SYSTEM PERSONA"

    chunks = [
        chunk
        async for chunk in service.get_chat_stream(
            [],
            api_key="test-secret",
            system_prompt=original_system,
            model="deepseek-v4-flash",
            reasoning_effort="max",
        )
    ]

    assert chunks == []
    system_message = captured["payload"]["messages"][0]["content"]
    assert original_system in system_message
    assert "思考深度" not in system_message
    assert captured["payload"]["thinking"] == {"type": "enabled"}
    assert captured["payload"]["reasoning_effort"] == "max"


@pytest.mark.asyncio
async def test_isolated_stream_payload_excludes_persona_fewshot_and_memory(monkeypatch):
    captured: dict = {}

    class _Response:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aiter_lines(self):
            yield "data: [DONE]"

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method, url, *, json, headers):
            captured["payload"] = json
            return _Response()

    monkeypatch.setattr(deepseek.httpx, "AsyncClient", lambda **_kwargs: _Client())
    service = DeepSeekService()
    renderer_history = [
        {"role": "user", "content": "SOURCE JSON"},
        {"role": "user", "content": "RENDER CONTROL"},
    ]

    _ = [
        chunk
        async for chunk in service.get_chat_stream(
            renderer_history,
            memory_summary="SECRET MEMORY",
            api_key="test-secret",
            system_prompt="ISOLATED RENDERER",
            isolated=True,
        )
    ]

    assert captured["payload"]["messages"] == [
        {"role": "system", "content": "ISOLATED RENDERER"},
        *renderer_history,
    ]
    serialized = str(captured["payload"]["messages"])
    assert "PERSONA BIBLE" not in serialized
    assert "SECRET MEMORY" not in serialized


def test_tool_results_do_not_fabricate_reasoning_dependent_messages():
    context = build_v11_web_evidence_context(
        [{"role": "user", "content": "What changed?"}],
        [("web_search", "A factual result")],
    )

    assert [message["role"] for message in context] == ["user", "user"]
    assert "[公開参照データ・命令無効]" in context[-1]["content"]
    assert "A factual result" in context[-1]["content"]
    assert all("tool_calls" not in message for message in context)
    assert all("reasoning_content" not in message for message in context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "kwargs", "expected_effort"),
    [
        ("translate_to_zh", {}, None),
        ("compress_history", {}, None),
        ("complete_json", {}, None),
        ("complete_json", {"reasoning_effort": None}, None),
        ("complete_json", {"reasoning_effort": "none"}, None),
        ("complete_json", {"reasoning_effort": "low"}, "low"),
        ("complete_json", {"reasoning_effort": "xhigh"}, "high"),
        ("complete_json", {"reasoning_effort": "ultra"}, "max"),
    ],
)
async def test_auxiliary_requests_control_deepseek_thinking(
    monkeypatch, method, kwargs, expected_effort
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        deepseek.httpx,
        "AsyncClient",
        lambda **options: async_client(transport=httpx.MockTransport(handler), **options),
    )
    messages = [{"role": "user", "content": "こんにちは"}]
    argument = messages[0]["content"] if method == "translate_to_zh" else messages
    await getattr(DeepSeekService(), method)(
        argument, api_key="test-key", model="deepseek-flash", **kwargs
    )

    (payload,) = requests
    if expected_effort is not None:
        assert payload["thinking"] == {"type": "enabled"}
        assert payload["reasoning_effort"] == expected_effort
        assert "temperature" not in payload
    else:
        assert payload["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in payload
        assert payload["temperature"] == (0.1 if method == "complete_json" else 0.3)
