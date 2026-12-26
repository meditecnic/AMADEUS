"""Trial branch only: a fresh trial copy has something on the table; the real app has not."""

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize("trial, titles", [("table", 3), (None, 0)])
def test_a_fresh_trial_copy_opens_with_three_sheets_half_way(monkeypatch, tmp_path, trial, titles):
    from app import db
    from app.main import app

    monkeypatch.setenv("AMADEUS_TRIAL", trial) if trial else monkeypatch.delenv("AMADEUS_TRIAL", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path / "data"))
    assert db is not None
    scope = {"session_id": "trial", "worldline": "steins_gate"}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        rows = [row for row in client.get("/api/conversations", params=scope).json() if "赌" in row["title"]]
        assert len(rows) == titles
        stands = [client.get(f"/api/conversations/{row['id']}/estimates", params=scope).json()["estimates"][0] for row in rows]
        assert sorted((sheet["guess"]["you"] is None, sheet["offer"] is not None) for sheet in stands) == ([(False, False), (False, True), (True, False)] if trial else [])
