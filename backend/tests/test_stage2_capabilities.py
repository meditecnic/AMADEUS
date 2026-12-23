"""Black-box checks of the stage 2 capability and search pool HTTP surface."""

import asyncio

import httpx
from fastapi.testclient import TestClient

from app.services.model_catalog import model_catalog
from app.main import app
from app.services.search import search_service
from tests.contract_validator import validate_http_response


def _client(tmp_path, monkeypatch):
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    return TestClient(app, base_url="http://localhost",
                      headers={"host": "localhost", "origin": "http://localhost:1420"})


def test_web_search_capability_follows_the_search_pool(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        def web():
            r = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"})
            assert r.status_code == 200
            validate_http_response("GET", "/api/capabilities", 200, r.json(), content_type=r.headers["content-type"])
            return r.json()["capabilities"]["web_search"]

        assert web()["state"] == "off" and web()["reason"] == "no_search_key"
        client.put("/api/search/credential", json={"provider": "firecrawl", "api_key": "fc-placeholder"})
        assert web() == {"state": "ready", "sends_to": ["firecrawl"], "reason": None}
        client.patch("/api/search/settings", json={"enabled": False})
        assert web()["reason"] == "search_disabled"


def test_a_model_without_tools_cannot_look_things_up(isolated_provider_credentials, tmp_path, monkeypatch):
    monkeypatch.setattr(type(model_catalog), "supports_tools", lambda *_: False)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tinyfish", "api_key": "tf-placeholder"})
        r = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"})
        for name in ("web_search", "web_fetch"):
            found = r.json()["capabilities"][name]
            assert (found["state"], found["reason"]) == ("off", "model_no_tools")


def test_unopened_abilities_say_so(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"})
        capabilities = r.json()["capabilities"]
        assert (capabilities["sheets"]["state"], capabilities["sheets"]["sends_to"]) == ("ready", ["deepseek"])


def test_vision_and_ocr_capabilities_report_real_state(isolated_provider_credentials, tmp_path, monkeypatch):
    isolated_provider_credentials.delete("deepseek")
    with _client(tmp_path, monkeypatch) as client:
        vision_ready = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-flash"})
        assert vision_ready.status_code == 200
        body = vision_ready.json()
        validate_http_response("GET", "/api/capabilities", 200, body, content_type=vision_ready.headers["content-type"])
        assert body["model_supports"] == {"image_input": True, "pdf_input": False, "source": "models_dev"}
        assert body["capabilities"]["vision"]["state"] == "ready"
        assert body["capabilities"]["vision"]["sends_to"] == ["deepseek"]
        assert body["capabilities"]["ocr"]["state"] == "off"
        assert body["capabilities"]["ocr"]["reason"] == "no_deepseek_key"

        text_only = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-v4-pro"}).json()
        assert text_only["model_supports"]["image_input"] is False
        assert text_only["capabilities"]["vision"]["state"] == "off"
        assert text_only["capabilities"]["vision"]["reason"] == "model_text_only"

        isolated_provider_credentials.set("deepseek", "sk-ds-test")
        ds_ocr = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-v4-pro"}).json()
        assert ds_ocr["capabilities"]["ocr"]["state"] == "ready"
        assert ds_ocr["capabilities"]["ocr"]["sends_to"] == ["deepseek"]

        other_ocr = client.get("/api/capabilities", params={"provider_id": "openai", "model": "gpt-6-luna"}).json()
        assert other_ocr["model_supports"] == {"image_input": True, "pdf_input": True, "source": "models_dev"}
        assert other_ocr["capabilities"]["vision"]["state"] == "ready"
        assert other_ocr["capabilities"]["ocr"]["state"] == "via"
        assert other_ocr["capabilities"]["ocr"]["sends_to"] == ["deepseek"]


def test_the_model_list_says_what_each_model_takes(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        deepseek = next(row for row in client.get("/api/providers").json() if row["id"] == "deepseek")
        rows = {row["id"]: row for row in deepseek["catalog"]}
        assert (rows["deepseek-flash"]["takes_images"], rows["deepseek-flash"]["takes_tools"]) == (True, True)
        assert (rows["deepseek-v4-pro"]["takes_images"], rows["deepseek-v4-pro"]["takes_tools"]) == (False, True)


def test_search_order_keeps_every_service_once(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/search/settings").json()["order"] == [
            "tinyfish", "exa", "tavily", "firecrawl", "gemini_native"]
        bad = client.patch("/api/search/settings", json={"order": ["tavily", "tavily"]})
        assert bad.status_code == 422
        moved = client.patch("/api/search/settings",
                             json={"order": ["firecrawl", "tinyfish", "exa", "tavily", "gemini_native"]})
        assert moved.json()["order"][0] == "firecrawl"


def test_fallback_switches_start_off_and_the_models_own_search_stays_closed(isolated_provider_credentials, tmp_path,
                                                                           monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        snapshot = client.get("/api/search/settings").json()
        assert not snapshot["keyless_fallback"]["enabled"]
        assert not snapshot["deepseek_search_fallback"]["enabled"]
        assert client.patch("/api/search/settings", json={"model_native_paid_fallback": True}).status_code == 501
        for change in ({"keyless_fallback": True}, {"deepseek_search_fallback": True}):
            assert client.patch("/api/search/settings", json=change).status_code == 200
        snapshot = client.get("/api/search/settings").json()
        assert snapshot["keyless_fallback"]["enabled"] and snapshot["deepseek_search_fallback"]["enabled"]
        assert not snapshot["model_native_paid_fallback"]["enabled"]


def test_web_search_names_every_service_a_query_can_fall_back_to(isolated_provider_credentials, tmp_path, monkeypatch):
    reached: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        reached.append(request.url.host)
        if request.url.host == "api.tavily.com":
            return httpx.Response(500)
        return httpx.Response(200, json={"data": {"web": [{"title": "t", "url": "https://example.org", "description": "d"}]}})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: original(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    monkeypatch.setattr(search_service, "minute_limit", 100)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-placeholder"})
        client.put("/api/search/credential", json={"provider": "firecrawl", "api_key": "fc-placeholder"})
        client.patch("/api/search/settings", json={"order": ["tavily", "firecrawl", "tinyfish", "exa", "gemini_native"]})
        disclosed = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"}
                               ).json()["capabilities"]["web_search"]["sends_to"]
        assert disclosed == ["tavily", "firecrawl"]

        async def run():
            search_service.credentials_changed()
            try:
                return await search_service.search("stage two disclosure check")
            finally:
                await search_service.close()

        assert asyncio.run(run()).source == "firecrawl"
    assert reached == ["api.tavily.com", "api.firecrawl.dev"]
    assert {host.split(".")[1] for host in reached} == set(disclosed)


def test_a_custom_service_is_looked_up_at_its_saved_endpoint(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        created = client.post("/api/providers/custom-profiles", json={
            "display_name": "Catalogued endpoint", "base_url": "https://api.modular.com/v1",
            "default_model": "meta-models/Muse-Glimmer-30B"})
        assert created.status_code == 200, created.text
        r = client.get("/api/capabilities", params={"provider_id": created.json()["provider_id"],
                                                    "model": "meta-models/Muse-Glimmer-30B"})
        body = r.json()
        assert body["model_supports"] == {"image_input": True, "pdf_input": False, "source": "models_dev"}
        assert body["capabilities"]["vision"]["state"] == "ready"
        assert body["capabilities"]["vision"]["sends_to"] == [created.json()["provider_id"]]
        unlisted = client.get("/api/capabilities", params={"provider_id": created.json()["provider_id"],
                                                           "model": "released-this-morning"}).json()
        assert unlisted["model_supports"]["source"] == "unknown"
        assert unlisted["capabilities"]["vision"]["state"] == "ready"
