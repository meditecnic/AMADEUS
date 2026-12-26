from contextlib import closing
import sqlite3

from app import db

FIRST = "2026-01-01T00:00:00Z"
LATER = "2026-02-01T00:00:00Z"


def _memory(worldline: str = "steins_gate"):
    namespace = "sg" if worldline == "steins_gate" else "beta"
    conn = sqlite3.connect(db.get_data_root() / "worldlines" / namespace / "memory.sqlite3")
    conn.execute("PRAGMA foreign_keys=ON")
    return closing(conn)


def _fact(conn, fid, *, mode="self", session="chart-session", state="active"):
    conn.execute(
        "INSERT INTO stable_facts VALUES(?,?,?,NULL,?,1,0,?,?,NULL)",
        (fid, session, mode, state, FIRST, LATER),
    )
    conn.execute(
        """INSERT INTO stable_fact_versions(
               fact_id,version_no,display_text,semantic_json,semantic_fingerprint,confidence,
               change_kind,previous_version,valid_from,invalid_at) VALUES(?,1,?,'{}',?,0.9,'create',NULL,?,NULL)""",
        (fid, f"认知 {fid} v1", fid, FIRST),
    )


def _experience(conn, eid, *, mode="self", session="chart-session", expires=None):
    conn.execute(
        """INSERT INTO memory_observations(
               observation_id,session_id,identity_mode,evidence_kind,memory_class,
               status,created_at,updated_at
           ) VALUES(?,?,?,'direct_user','stable_candidate','attached',?,?)""",
        (eid, session, mode, FIRST, FIRST),
    )
    conn.execute(
        "INSERT INTO experiences VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,0)",
        (eid, session, "conversation", mode, eid, f"片段 {eid}", "{}", eid, 0.9, "active", expires, FIRST, LATER),
    )


def test_summary_matches_six_frontend_reads(app_client):
    session = "chart-session"
    for line in ("steins_gate", "beta"):
        app_client.portal.call(db.init_db)
        with _memory(line) as memory:
            _fact(memory, f"{line}-self")
            _fact(memory, f"{line}-okabe", mode="okabe")
            _fact(memory, f"{line}-other", session="other")
            _experience(memory, f"{line}-expired", expires="2000-01-01T00:00:00Z")
            _experience(memory, f"{line}-active", mode="okabe")
            _fact(memory, f"{line}-deleted", state="deleted")
            memory.commit()
        for mode in ("self", "okabe"):
            assert app_client.post("/api/conversations", json={
                "session_id": session, "worldline": line, "identity_mode": mode,
            }).status_code == 201
    summary = app_client.get("/api/worldlines/summary", params={"session_id": session})
    assert summary.status_code == 200
    for line in ("steins_gate", "beta"):
        conversations = app_client.get("/api/conversations", params={"session_id": session, "worldline": line}).json()
        count = 0
        for mode in ("self", "okabe"):
            chart = app_client.get("/api/memory/chart", params={"session_id": session, "worldline": line, "identity_mode": mode}).json()
            count += chart["counts"]["facts"] + chart["counts"]["experiences"]
        assert summary.json()[line] == {"conversations": len(conversations), "memories": count,
            "last_active_at": max(row["last_active_at"] for row in conversations)}
        assert count == 3
    empty = app_client.get("/api/worldlines/summary", params={"session_id": "empty"}).json()["beta"]
    # Looking begins nothing: a conversation exists from its first line on.
    assert empty == {"conversations": 0, "memories": 0, "last_active_at": None}


def test_summary_propagates_unavailable_chart(app_client, monkeypatch):
    from app.services.memory_v11 import chart

    async def unavailable(scope):
        raise chart.ChartError("chart_unavailable", "unavailable")

    monkeypatch.setattr(chart, "build_chart", unavailable)
    response = app_client.get("/api/worldlines/summary?session_id=test")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "chart_unavailable"
