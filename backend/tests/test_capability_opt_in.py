"""Opting in to an ungated ability on a compatible endpoint, through the HTTP surface.

Refusal paths (404/409/422) run directly against the real capability judges.
Success paths below are simulated-judge integration tests (substituting
`JUDGES["vision"]` until [623] wires a real judge); full black-box coverage of
the 200 opt-in lifecycle will replace that fixture once [623] lands.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import capabilities
from tests.contract_validator import validate_http_response

MODEL = "kimi-k3.1-pro"


def _client(data_dir, monkeypatch):
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(data_dir))
    reset_initialization_cache()
    return TestClient(app, base_url="http://localhost", headers={"host": "localhost", "origin": "http://localhost:1420"})


@pytest.fixture
def ungated_vision(monkeypatch):
    async def judge(context):
        return capabilities.entry("ready")

    monkeypatch.setitem(capabilities.JUDGES, "vision", judge)


def _profile(client, base_url="https://openrouter.ai/api/v1"):
    created = client.post("/api/providers/custom-profiles", json={
        "display_name": "Aggregator", "base_url": base_url, "default_model": MODEL})
    assert created.status_code == 200, created.text
    return created.json()["provider_id"]


def _vision(client, provider_id, model=MODEL):
    r = client.get("/api/capabilities", params={"provider_id": provider_id, "model": model})
    assert r.status_code == 200
    validate_http_response("GET", "/api/capabilities", 200, r.json(), content_type=r.headers["content-type"])
    return r.json()["capabilities"]["vision"]


def _opt_in(client, provider_id, enabled, model=MODEL, capability="vision"):
    return client.patch("/api/capabilities/opt-in", json={
        "provider_id": provider_id, "model": model, "capability": capability, "enabled": enabled})


def test_a_compatible_endpoint_keeps_an_ungated_ability_off_until_the_user_turns_it_on(
        isolated_provider_credentials, tmp_path, monkeypatch, ungated_vision):
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _profile(client)
        assert _vision(client, provider_id) == {"state": "off", "gate": "unverified", "sends_to": [],
                                                "reason": "opt_in_required",
                                                "opt_in": {"required": True, "enabled": False}}
        turned_on = _opt_in(client, provider_id, True)
        assert turned_on.status_code == 200
        validate_http_response("PATCH", "/api/capabilities/opt-in", 200, turned_on.json(),
                               content_type=turned_on.headers["content-type"])
        assert turned_on.json()["capabilities"]["vision"]["state"] == "ready"
        assert _vision(client, provider_id)["opt_in"] == {"required": True, "enabled": True}
        assert _vision(client, provider_id, model="another-model")["state"] == "off"

        turned_off = _opt_in(client, provider_id, False)
        assert turned_off.json()["capabilities"]["vision"]["reason"] == "opt_in_required"
        assert _vision(client, provider_id)["opt_in"] == {"required": True, "enabled": False}


def test_the_choice_survives_a_restart(isolated_provider_credentials, tmp_path, monkeypatch, ungated_vision):
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _profile(client)
        assert _opt_in(client, provider_id, True).status_code == 200
    with _client(tmp_path, monkeypatch) as client:
        vision = _vision(client, provider_id)
        assert (vision["state"], vision["opt_in"]) == ("ready", {"required": True, "enabled": True})


def test_moving_the_profile_to_another_address_asks_again(
        isolated_provider_credentials, tmp_path, monkeypatch, ungated_vision):
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _profile(client)
        assert _opt_in(client, provider_id, True).status_code == 200
        moved = client.patch(f"/api/providers/custom-profiles/{provider_id}",
                             json={"base_url": "https://opencode.ai/zen/go/v1"})
        assert moved.status_code == 200, moved.text
        assert _vision(client, provider_id)["opt_in"] == {"required": True, "enabled": False}


def test_a_built_in_service_unknown_provider_and_invalid_capability_refuse_without_fake_judge(
        isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _profile(client)
        built_in = _opt_in(client, "deepseek", True, model="deepseek-chat")
        assert built_in.status_code == 409
        assert built_in.json() == {"detail": {"code": "opt_in_not_required"}}
        assert _vision(client, "deepseek", model="deepseek-chat")["opt_in"] == {"required": False, "enabled": False}
        unknown = _opt_in(client, "custom:00000000-0000-4000-8000-000000000000", True)
        assert unknown.status_code == 404
        assert unknown.json() == {"detail": {"code": "provider_not_found"}}
        for bad_capability in ("voice_input", "sheets", "not_a_capability"):
            invalid = _opt_in(client, provider_id, True, capability=bad_capability)
            assert invalid.status_code == 422


def test_an_ability_with_nothing_to_turn_on_refuses_the_switch(isolated_provider_credentials, tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _profile(client)
        for capability in ("vision", "web_search"):
            r = _opt_in(client, provider_id, True, capability=capability)
            assert r.status_code == 409
            assert r.json()["detail"]["code"] == "opt_in_not_required"
