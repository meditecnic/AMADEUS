import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.routers import providers
from app.services.provider_adapters import ProviderRequestError


DISCOVERY_ERROR_CASES = [
    (ProviderRequestError("custom", 401), 401, "credential_rejected"),
    (ProviderRequestError("custom", 403), 401, "credential_rejected"),
    (ProviderRequestError("custom", 404), 502, "address_unreachable"),
    (ProviderRequestError("custom", 429), 429, "rate_limited"),
    (ProviderRequestError("custom", 402), 402, "insufficient_balance"),
    (httpx.ConnectError("private address"), 502, "address_unreachable"),
    (httpx.ReadTimeout("private address"), 504, "discovery_timeout"),
    (TimeoutError(), 504, "discovery_timeout"),
    (RuntimeError("private key"), 502, "provider_unavailable"),
]

BUILTIN_HTTP_FAILURE_CASES = [
    (401, 401, "credential_rejected"),
    (403, 401, "credential_rejected"),
    (404, 502, "address_unreachable"),
    (429, 429, "rate_limited"),
    (402, 402, "insufficient_balance"),
]


def test_discovery_reasons(app_client, monkeypatch):
    snapshot = providers.provider_registry.snapshot("custom")
    for operation in ("models", "chat-check"):
        for error, status, code in DISCOVERY_ERROR_CASES:
            providers.provider_model_cache.clear("custom")
            with monkeypatch.context() as m:
                if operation == "models":
                    m.setattr(type(snapshot.adapter), "list_models", AsyncMock(side_effect=error))
                    response = app_client.get("/api/providers/custom/models?refresh=true")
                else:
                    async def stream(_err=error, **kwargs):
                        raise _err
                        yield

                    m.setattr(type(snapshot.adapter), "get_chat_stream", staticmethod(stream))
                    response = app_client.post("/api/providers/custom/chat-check", json={"model_id": "local-model"})
            # Listing: a 404 from the service means it has no model list, not a wrong address.
            expected_code = (
                "model_list_not_found"
                if operation == "models" and getattr(error, "status_code", None) == 404
                else code
            )
            assert response.status_code == status, (operation, error, response.text)
            assert response.json() == {"detail": {"code": expected_code}}


def test_builtin_http_failures_keep_status(app_client, monkeypatch):
    client = httpx.AsyncClient
    for provider_id in ("deepseek", "glm", "openai", "gemini"):
        providers.credential_store.set(provider_id, "fake-rework-key")
        model = providers.provider_registry.snapshot(provider_id, allow_unavailable=True).model_id
        for operation in ("models", "chat-check"):
            for upstream, status, code in BUILTIN_HTTP_FAILURE_CASES:
                providers.provider_model_cache.clear(provider_id)
                requests = []

                def reject(request, _upstream=upstream, _requests=requests):
                    _requests.append(request)
                    return httpx.Response(_upstream, text="private upstream body fake-rework-key")

                transport = httpx.MockTransport(reject)
                with monkeypatch.context() as m:
                    m.setattr(
                        httpx,
                        "AsyncClient",
                        lambda *args, _t=transport, **kwargs: client(*args, **{**kwargs, "transport": _t}),
                    )
                    if operation == "models":
                        response = app_client.get(f"/api/providers/{provider_id}/models?refresh=true")
                    else:
                        response = app_client.post(
                            f"/api/providers/{provider_id}/chat-check", json={"model_id": model},
                        )
                expected_code = "model_list_not_found" if operation == "models" and upstream == 404 else code
                assert response.status_code == status, (provider_id, operation, upstream, response.text)
                assert response.json() == {"detail": {"code": expected_code}}
                assert len(requests) == 1


SAID = {"type": "response.output_text.delta", "delta": "OK"}


@pytest.mark.parametrize(("after", "status"), [
    ([{"type": "response.completed", "response": {}}], 200),
    # Cut off by the length that the test itself sets: the model did answer.
    ([{"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}}], 200),
    ([{"type": "response.failed", "response": {"error": {"code": "server_error", "message": "broke"}}}], 502),
    ([{"type": "error", "code": 429, "message": "slow down"}], 429),
])
def test_the_connection_test_hears_the_answer_out(app_client, monkeypatch, after, status):
    providers.credential_store.set("openai", "fake-key")
    client = httpx.AsyncClient
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in (SAID, *after))
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, text=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs: client(*args, **{**kwargs, "transport": transport}))
    model = providers.provider_registry.snapshot("openai", allow_unavailable=True).model_id
    assert app_client.post("/api/providers/openai/chat-check", json={"model_id": model}).status_code == status


def test_the_connection_test_passes_when_time_runs_out_in_the_middle_of_an_answer(app_client, monkeypatch):
    async def slow(**_kwargs):
        yield {"content": "OK", "tool_calls": None}
        raise TimeoutError

    monkeypatch.setattr(type(providers.provider_registry.snapshot("custom").adapter), "get_chat_stream", staticmethod(slow))
    assert app_client.post("/api/providers/custom/chat-check", json={"model_id": "local-model"}).status_code == 200
