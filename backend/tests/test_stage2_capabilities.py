"""Black-box checks of the stage 2 capability and search pool HTTP surface."""

from fastapi.testclient import TestClient

from app.main import app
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
        assert web() == {"state": "ready", "gate": "not_applicable", "sends_to": "firecrawl", "reason": None,
                         "opt_in": {"required": False, "enabled": False}}
        client.patch("/api/search/settings", json={"enabled": False})
        assert web()["reason"] == "search_disabled"


def test_unopened_abilities_say_so(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"})
        capabilities = r.json()["capabilities"]
        for name in ("vision", "ocr", "web_fetch", "voice_input", "sheets"):
            assert capabilities[name]["state"] == "unavailable"
            assert capabilities[name]["reason"] == "not_open"


def test_search_order_keeps_every_service_once(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/search/settings").json()["order"] == [
            "tinyfish", "exa", "tavily", "firecrawl", "gemini_native"]
        bad = client.patch("/api/search/settings", json={"order": ["tavily", "tavily"]})
        assert bad.status_code == 422
        moved = client.patch("/api/search/settings",
                             json={"order": ["firecrawl", "tinyfish", "exa", "tavily", "gemini_native"]})
        assert moved.json()["order"][0] == "firecrawl"


def test_paid_and_keyless_fallbacks_stay_closed(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        for change in ({"keyless_fallback": True}, {"deepseek_search_fallback": True},
                       {"model_native_paid_fallback": True}):
            r = client.patch("/api/search/settings", json=change)
            assert r.status_code == 501
        snapshot = client.get("/api/search/settings").json()
        assert not snapshot["keyless_fallback"]["enabled"]
        assert not snapshot["deepseek_search_fallback"]["enabled"]
        assert not snapshot["model_native_paid_fallback"]["enabled"]
