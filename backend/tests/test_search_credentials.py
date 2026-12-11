from __future__ import annotations

import json

import httpx
import pytest

from app.db import init_db, reset_initialization_cache
from app.services.credentials import InMemoryCredentialStore
from app.services.search import (
    SEARCH_ACTIVE_PROVIDER_ID,
    SEARCH_CREDENTIAL_BY_PROVIDER,
    SEARCH_CREDENTIAL_ID,
    SearchService,
)


def _mock_async_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: original_client(*args, **{**kwargs, "transport": transport}),
    )


def test_search_credential_is_write_only_and_blank_preserves_existing(
    app_client,
    monkeypatch,
):
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)

    initial = app_client.get("/api/search/settings")
    saved = app_client.put(
        "/api/search/credential",
        json={"provider": "tavily", "api_key": "tvly-super-secret"},
    )
    preserved = app_client.put(
        "/api/search/credential",
        json={"provider": "tavily", "api_key": ""},
    )
    configured = app_client.get("/api/search/settings")

    assert initial.json()["providers"]["tavily"]["configured"] is False
    assert saved.json()["providers"]["tavily"]["configured"] is True
    assert preserved.json()["providers"]["tavily"]["configured"] is True
    assert store.get(SEARCH_CREDENTIAL_ID) == "tvly-super-secret"
    serialized = json.dumps(configured.json())
    assert configured.json()["providers"]["tavily"]["configured"] is True
    assert "tvly-super-secret" not in serialized
    assert "api_key" not in serialized


def test_search_supports_firecrawl_provider_and_reordering(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)

    saved = app_client.put(
        "/api/search/credential",
        json={"provider": "firecrawl", "api_key": "fc-test-key"},
    )
    switched = app_client.patch(
        "/api/search/settings",
        json={"order": ["firecrawl", "tavily", "tinyfish", "exa", "gemini_native"]},
    )
    settings = app_client.get("/api/search/settings")

    assert saved.json()["providers"]["firecrawl"]["configured"] is True
    assert store.get(SEARCH_CREDENTIAL_BY_PROVIDER["firecrawl"]) == "fc-test-key"
    assert switched.json()["order"][0] == "firecrawl"
    body = settings.json()
    assert body["order"][0] == "firecrawl"
    assert body["providers"]["firecrawl"]["configured"] is True
    assert body["providers"]["tavily"]["configured"] is False
    assert "fc-test-key" not in json.dumps(body)


def test_search_credential_can_be_deleted(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_ID, "tvly-secret")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)

    response = app_client.delete("/api/search/credential?provider=tavily")

    assert response.json()["providers"]["tavily"]["configured"] is False
    assert store.get(SEARCH_CREDENTIAL_ID) is None


def test_saved_single_choice_becomes_the_order(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "firecrawl")
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)

    order = app_client.get("/api/search/settings").json()["order"]

    assert order.index("firecrawl") < order.index("tavily")
    assert sorted(order) == sorted(["tinyfish", "exa", "tavily", "firecrawl", "gemini_native"])


def test_deleting_one_key_leaves_the_others(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_BY_PROVIDER["tavily"], "tvly-secret")
    store.set(SEARCH_CREDENTIAL_BY_PROVIDER["firecrawl"], "fc-secret")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)

    response = app_client.delete("/api/search/credential?provider=tavily")
    body = response.json()

    assert body["providers"]["tavily"]["configured"] is False
    assert body["providers"]["firecrawl"]["configured"] is True
    assert store.get(SEARCH_CREDENTIAL_BY_PROVIDER["firecrawl"]) == "fc-secret"


def test_an_old_client_still_switches_and_reads_the_active_search_service(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    tavily = app_client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-one"})
    firecrawl = app_client.put("/api/search/credential", json={"provider": "firecrawl", "api_key": "fc-two"})
    assert (tavily.json()["provider"], tavily.json()["configured"]) == ("tavily", True)
    assert (firecrawl.json()["provider"], firecrawl.json()["configured"]) == ("firecrawl", True)
    assert firecrawl.json()["active_provider"] == "tavily"

    switched = app_client.patch("/api/search/settings", json={"active_provider": "firecrawl"})
    assert switched.status_code == 200, switched.text
    reopened = app_client.get("/api/search/settings").json()
    assert reopened["active_provider"] == reopened["provider"] == "firecrawl"
    assert reopened["fallback"] is None and reopened["fallback_note"]
    assert reopened["order"].index("firecrawl") < reopened["order"].index("tavily")
    assert reopened["providers"]["firecrawl"]["configured"] is True

    removed = app_client.delete("/api/search/credential?provider=tavily").json()
    assert (removed["provider"], removed["configured"]) == ("tavily", False)
    assert removed["active_provider"] == "firecrawl"
    removed = app_client.delete("/api/search/credential?provider=firecrawl").json()
    assert (removed["provider"], removed["configured"]) == ("firecrawl", False)


def test_saving_the_first_key_makes_it_active_and_deleting_the_active_one_moves_on(app_client, monkeypatch):
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_BY_PROVIDER["tavily"], "tvly-secret")
    monkeypatch.setattr("app.routers.system_api.credential_store", store)
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    app_client.patch("/api/search/settings", json={"active_provider": "firecrawl"})
    saved = app_client.put("/api/search/credential", json={"provider": "firecrawl", "api_key": "fc-secret"}).json()
    assert saved["active_provider"] == "firecrawl"

    removed = app_client.delete("/api/search/credential?provider=firecrawl").json()
    assert removed["active_provider"] == "tavily"
    assert (removed["provider"], removed["configured"]) == ("firecrawl", False)


def test_order_and_active_provider_must_agree(app_client):
    order = ["tavily", "firecrawl", "tinyfish", "exa", "gemini_native"]
    assert app_client.patch("/api/search/settings", json={"order": order, "active_provider": "firecrawl"}).status_code == 422
    agreed = app_client.patch("/api/search/settings", json={"order": order, "active_provider": "tavily"})
    assert agreed.json()["order"] == order


@pytest.mark.asyncio
async def test_search_credential_change_invalidates_cached_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    _mock_async_client(
        monkeypatch,
        lambda request: httpx.Response(200, json={"answer": "fresh verified evidence"}),
    )

    service = SearchService()
    try:
        first = await service.search("same query")
        second = await service.search("same query")
        assert first.source == "none" and first.cached is False
        assert second.source == "none" and second.cached is True

        store.set(SEARCH_CREDENTIAL_ID, "tvly-fresh")
        service.credentials_changed()
        recovered = await service.search("same query")
        assert recovered.cached is False
        assert recovered.source == "tavily"
        assert "fresh verified evidence" in recovered.evidence
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_search_reads_latest_stored_tavily_key_without_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_ID, "tvly-latest")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"answer": "verified evidence"})

    _mock_async_client(monkeypatch, handle)
    service = SearchService()
    try:
        response = await service.search("query")
    finally:
        await service.close()

    assert response.source == "tavily"
    assert "verified evidence" in response.evidence
    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.tavily.com/search"
    assert requests[0].headers["Authorization"] == "Bearer tvly-latest"
    assert "api_key" not in json.loads(requests[0].content)


@pytest.mark.asyncio
async def test_search_uses_active_firecrawl_provider_and_formats_web_hits(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_BY_PROVIDER["firecrawl"], "fc-latest")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "firecrawl")
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "web": [
                        {
                            "title": "Spain win",
                            "url": "https://example.test/final",
                            "description": "Spain defeated Argentina.",
                        }
                    ]
                },
            },
        )

    _mock_async_client(monkeypatch, handle)
    service = SearchService()
    try:
        response = await service.search("query")
    finally:
        await service.close()

    assert response.source == "firecrawl"
    assert "Spain win" in response.evidence
    assert "https://example.test/final" in response.evidence
    assert "Spain defeated Argentina" in response.evidence
    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.firecrawl.dev/v2/search"
    assert requests[0].headers["Authorization"] == "Bearer fc-latest"


@pytest.mark.asyncio
async def test_keyless_search_does_not_consume_tavily_credit(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    service = SearchService()
    try:
        response = await service.search("query")
        health = await service.health()
    finally:
        await service.close()

    assert health["local_used"]["tavily"] == 0
    assert response.source == "none"
    assert response.failure_code == "unavailable"
