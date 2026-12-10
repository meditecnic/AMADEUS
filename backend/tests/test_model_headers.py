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


def test_opencode_session_is_scoped_private_and_inherited():
    from app.services.model_usage import usage_scope

    endpoint = "https://opencode.ai/inference/go/v1"
    first = model_headers(endpoint)["x-opencode-session"]
    assert first != model_headers(endpoint)["x-opencode-session"]
    with usage_scope(source="chat", conversation_id="private-conversation"):
        session = model_headers(endpoint)["x-opencode-session"]
        assert "private-conversation" not in session
        with usage_scope(source="memory"):
            assert model_headers(endpoint)["x-opencode-session"] == session
        with usage_scope(source="translation"):
            assert model_headers(endpoint)["x-opencode-session"] == session
    with usage_scope(source="chat", conversation_id="other"):
        assert model_headers(endpoint)["x-opencode-session"] != session
    for address in [
        "https://opencode.ai/inference/gone",
        "https://opencode.ai.evil/inference/go",
        "https://example.invalid/v1",
    ]:
        assert "x-opencode-session" not in model_headers(address)
