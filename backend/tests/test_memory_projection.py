"""Public HTTP black-box contracts for /api/memory/graph/projection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_db, init_db, reset_initialization_cache
from app.routers.system_api import router as system_router
from app.services.memory import EmbeddingAdapter, memory_service
from app.services.memory_v11 import projection as projection_module
from app.services.memory_v11.repository import create_stable_fact
from app.services.memory_v11.topics import prepare_topic_label


def _unit_vector(seed: str) -> list[float]:
    values: list[float] = []
    for block in range(24):
        digest = hashlib.sha256(f"{seed}:{block}".encode("utf-8")).digest()
        values.extend(int(byte) - 127.5 for byte in digest)
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values]


class _OfflineEmbedder(EmbeddingAdapter):
    def __init__(self) -> None:
        super().__init__(model_name="test-deterministic-768", dimensions=768)

    async def encode_passage(self, text: str) -> list[float]:
        return _unit_vector(f"passage:{text}")

    async def encode_query(self, text: str) -> list[float]:
        return _unit_vector(f"query:{text}")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    asyncio.run(init_db())
    monkeypatch.setattr(memory_service, "embedder", _OfflineEmbedder())
    app = FastAPI()
    app.include_router(system_router)
    with TestClient(app) as test_client:
        yield test_client
    reset_initialization_cache()


def _get(client: TestClient, **params: object):
    query = [(k, str(v)) for k, v in params.items() if v is not None]
    return client.get("/api/memory/graph/projection", params=query)


def _seed_topic(session_id: str, label: str, *, identity_mode: str = "self", worldline: str = "steins_gate") -> str:
    prepared = prepare_topic_label(label)
    assert prepared is not None
    display, norm = prepared
    topic_id = str(uuid4())
    stamp = "2026-08-01T00:00:00+00:00"

    async def _run() -> None:
        db = await get_db(worldline, "memory")
        try:
            await db.execute(
                "INSERT INTO memory_topics(topic_id,session_id,identity_mode,normalized_label,display_label,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (topic_id, session_id, identity_mode, norm, display, stamp, stamp),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_run())
    return topic_id


def _seed_fact(
    session_id: str,
    text: str,
    *,
    topic_id: str | None = None,
    is_pinned: bool = False,
    identity_mode: str = "self",
    worldline: str = "steins_gate",
) -> str:
    row = asyncio.run(
        create_stable_fact(
            session_id=session_id,
            worldline=worldline,
            identity_mode=identity_mode,
            display_text=text,
            semantic_json={"subject": "user", "predicate": "states", "object": {"text": text}},
            topic_id=topic_id,
            is_pinned=is_pinned,
        )
    )
    return str(row["fact_id"])


def _seed_experience(
    session_id: str,
    text: str,
    *,
    is_pinned: bool = False,
    identity_mode: str = "self",
    worldline: str = "steins_gate",
    status: str = "active",
    expires_at: str | None = None,
) -> str:
    stamp = "2026-08-01T00:00:00+00:00"

    async def _run() -> str:
        db = await get_db(worldline, "memory")
        try:
            obs_id = str(uuid4())
            exp_id = str(uuid4())
            semantic = {"subject": "user", "predicate": "event", "object": text[:24]}
            fp = hashlib.sha256(json.dumps(semantic, sort_keys=True).encode("utf-8")).hexdigest()
            await db.execute(
                "INSERT INTO memory_observations(observation_id,session_id,identity_mode,display_text,"
                "semantic_json,semantic_fingerprint,evidence_kind,memory_class,confidence,status,"
                "extractor_version,reanalysis_count,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'direct_user','episodic',0.9,'attached','memory-v11-1',0,?,?)",
                (obs_id, session_id, identity_mode, text, json.dumps(semantic), fp, stamp, stamp),
            )
            await db.execute(
                "INSERT INTO experiences(experience_id,session_id,conversation_id,identity_mode,observation_id,"
                "display_text,semantic_json,semantic_fingerprint,confidence,status,expires_at,created_at,updated_at,deleted_at,is_pinned) "
                "VALUES(?,?,?,?,?,?,?,?,0.9,?,?,?,?,NULL,?)",
                (exp_id, session_id, "conv-proj", identity_mode, obs_id, text, json.dumps(semantic), fp, status, expires_at, stamp, stamp, int(is_pinned)),
            )
            await db.commit()
            return exp_id
        finally:
            await db.close()

    return asyncio.run(_run())


def test_projection_overview_returns_scoped_topics_facts_and_experiences(client):
    sid = f"proj-{uuid4().hex[:8]}"
    tid = _seed_topic(sid, "饮品")
    fid = _seed_fact(sid, "喜欢黑咖啡", topic_id=tid, is_pinned=True)
    eid = _seed_experience(sid, "周末去了咖啡馆", is_pinned=True)
    # Other identity & worldline must never leak.
    _seed_fact(sid, "冈部的秘密", identity_mode="okabe")
    _seed_fact(sid, "beta事实", worldline="beta")
    _seed_experience(sid, "已删除经历", status="deleted")

    res = _get(client, session_id=sid, worldline="steins_gate", identity_mode="self", view="overview")
    assert res.status_code == 200, res.text
    body = res.json()
    labels = [n.get("label") for n in body["nodes"]]
    assert "饮品" in labels
    assert "喜欢黑咖啡" in labels
    assert "周末去了咖啡馆" in labels
    assert "冈部的秘密" not in labels
    assert "beta事实" not in labels
    assert "已删除经历" not in labels
    assert fid and eid


def test_projection_query_and_literal_percent_and_pinned_only(client):
    sid = f"proj-q-{uuid4().hex[:8]}"
    _seed_fact(sid, "喜欢黑咖啡", is_pinned=True)
    _seed_fact(sid, "percent_100 普通记录", is_pinned=False)
    _seed_fact(sid, "折扣 50% 优惠", is_pinned=False)

    q_res = _get(client, session_id=sid, worldline="steins_gate", identity_mode="self", view="overview", query="黑咖啡")
    assert q_res.status_code == 200
    assert [n["label"] for n in q_res.json()["nodes"] if n["kind"] == "fact"] == ["喜欢黑咖啡"]

    pct = _get(client, session_id=sid, worldline="steins_gate", identity_mode="self", view="overview", query="%")
    assert pct.status_code == 200
    pct_labels = [n["label"] for n in pct.json()["nodes"] if n["kind"] == "fact"]
    assert "折扣 50% 优惠" in pct_labels
    assert "percent_100 普通记录" not in pct_labels

    pinned = _get(client, session_id=sid, worldline="steins_gate", identity_mode="self", view="overview", pinned_only="true")
    assert pinned.status_code == 200
    assert [n["label"] for n in pinned.json()["nodes"] if n["kind"] == "fact"] == ["喜欢黑咖啡"]


@pytest.mark.parametrize(
    "params",
    [
        {"worldline": "steins_gate", "identity_mode": "self"},
        {"session_id": "s", "worldline": "invalid", "identity_mode": "self"},
        {"session_id": "s", "worldline": "steins_gate", "identity_mode": "invalid"},
        {"session_id": "s", "worldline": "steins_gate", "identity_mode": "self", "view": "unknown_view"},
    ],
)
def test_projection_rejects_invalid_scope_and_view_with_422(client, params):
    res = _get(client, **params)
    assert res.status_code == 422


def test_projection_unavailable_store_returns_503_without_leaking_internals(client, monkeypatch):
    sentinel = "PRIVATE_SQL_LEAK_SENTINEL"

    async def broken_db(worldline: str = "steins_gate", kind: str = "history"):
        raise sqlite3.OperationalError(f"disk I/O error: {sentinel}")

    monkeypatch.setattr(projection_module, "get_db", broken_db)
    res = _get(client, session_id="s-503", worldline="steins_gate", identity_mode="self", view="overview")
    assert res.status_code == 503
    assert sentinel not in res.text


def test_experience_pin_column_backfilled_by_public_init_db(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    mem_path = tmp_path / "worldlines" / "sg" / "memory.sqlite3"
    mem_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(mem_path) as conn:
        conn.executescript(
            """
            CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO schema_meta VALUES('schema_version', '11');
            CREATE TABLE experiences (
                experience_id TEXT PRIMARY KEY, session_id TEXT, conversation_id TEXT,
                identity_mode TEXT, observation_id TEXT, display_text TEXT,
                semantic_json TEXT, semantic_fingerprint TEXT, confidence REAL,
                status TEXT, expires_at TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT
            );
            INSERT INTO experiences VALUES(
                'exp-old','s','c','self','obs','old','{}','fp',0.5,'active',NULL,'t','t',NULL
            );
            """
        )
    asyncio.run(init_db())
    with sqlite3.connect(mem_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(experiences)")}
        assert "is_pinned" in cols
        assert conn.execute("SELECT is_pinned FROM experiences WHERE experience_id='exp-old'").fetchone()[0] == 0
    reset_initialization_cache()
