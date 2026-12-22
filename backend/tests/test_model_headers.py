import httpx
import pytest

from app.services.model_headers import model_headers
from app.services.provider_adapters import (
    GeminiAdapter,
    OpenAICompatibleAdapter,
    OpenAIResponsesAdapter,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("version,expected", [("1.2.3", "AMADEUS/1.2.3"), ("", "AMADEUS/dev")])
async def test_model_identity_headers(monkeypatch, version, expected):
    monkeypatch.setenv("AMADEUS_APP_VERSION", version)
    assert model_headers()["User-Agent"] == expected

    seen_agents: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_agents.append(request.headers.get("User-Agent", ""))
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}], "models": [{"name": "models/m"}]})
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handle)
    builder = lambda *_args: []
    adapters = [
        OpenAICompatibleAdapter(
            provider_id="glm",
            base_url="https://open.bigmodel.cn/api/paas/v4",
            default_model="glm-5.3",
            message_builder=builder,
            transport=transport,
        ),
        OpenAICompatibleAdapter(
            provider_id="custom",
            base_url="http://127.0.0.1:1234/v1",
            default_model="local-model",
            message_builder=builder,
            credential_required=False,
            transport=transport,
        ),
        OpenAIResponsesAdapter(message_builder=builder, transport=transport),
        GeminiAdapter(message_builder=builder, transport=transport),
    ]
    for adapter in adapters:
        await adapter.list_models(api_key="fake")
    assert seen_agents == [expected] * len(adapters)


@pytest.mark.parametrize("endpoint,header,lookalikes", [
    ("https://opencode.ai/inference/go/v1", "x-opencode-session", [
        "https://opencode.ai/inference/gone",
        "https://opencode.ai.evil/inference/go",
        "https://example.invalid/v1",
    ]),
    ("https://api.commandcode.ai/provider/v1", "CommandCode-Session-Id", [
        "https://api.commandcode.ai/providers/v1",
        "https://api.commandcode.ai.evil/provider/v1",
        "https://example.invalid/provider/v1",
    ]),
])
def test_provider_session_is_scoped_private_and_inherited(endpoint, header, lookalikes):
    from app.services.model_usage import usage_scope

    first = model_headers(endpoint)[header]
    assert first != model_headers(endpoint)[header]
    with usage_scope(source="chat", conversation_id="private-conversation"):
        session = model_headers(endpoint)[header]
        assert "private-conversation" not in session
        with usage_scope(source="memory"):
            assert model_headers(endpoint)[header] == session
        with usage_scope(source="translation"):
            assert model_headers(endpoint)[header] == session
    with usage_scope(source="chat", conversation_id="other"):
        assert model_headers(endpoint)[header] != session
    for address in lookalikes:
        assert header not in model_headers(address)


@pytest.mark.asyncio
async def test_commandcode_chat_keeps_one_session_id_per_conversation():
    from app.services.model_usage import usage_scope

    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        session = request.headers.get("CommandCode-Session-Id", "")
        if not session:
            return httpx.Response(400, json={"error": {"code": "session_id_required"}})
        seen.append(session)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"うん。"}}]}\n\ndata: [DONE]\n\n')

    adapter = OpenAICompatibleAdapter(
        provider_id="custom",
        base_url="https://api.commandcode.ai/provider/v1",
        default_model="deepseek/deepseek-v4-flash",
        message_builder=lambda *_args: [{"role": "user", "content": "やあ"}],
        transport=httpx.MockTransport(handle),
    )

    async def say(conversation: str) -> str:
        with usage_scope(source="chat", conversation_id=conversation):
            return "".join([
                chunk["content"] or ""
                async for chunk in adapter.get_chat_stream([], api_key="fake")
            ])

    assert [await say("a"), await say("a"), await say("b")] == ["うん。"] * 3
    assert seen[0] == seen[1] != seen[2]
    assert all(value.isascii() and value.isprintable() and len(value) <= 256 for value in seen)
