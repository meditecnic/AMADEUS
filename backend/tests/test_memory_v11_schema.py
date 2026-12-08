"""Public-API contracts for v11 memory schema initialization, constraints, and migration safety."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app import db as db_module
from app.db import get_data_root, init_db, reset_initialization_cache, validate_schema
from app.services.memory_v11 import repository

V11_MEMORY_TABLES = (
    "memory_ingest_jobs",
    "memory_ingest_receipts",
    "memory_observations",
    "memory_observation_sources",
    "memory_topics",
    "memory_topic_aliases",
    "stable_facts",
    "stable_fact_versions",
    "stable_fact_evidence",
    "stable_fact_version_embeddings",
    "memory_tombstones",
    "memory_consolidation_proposals",
    "experiences",
    "memory_diaries",
    "memory_deleted_sources",
)

FROZEN_V10_MEMORY_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS episodic_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    identity_mode TEXT NOT NULL DEFAULT 'okabe' CHECK(identity_mode IN ('okabe','self')),
    content TEXT NOT NULL,
    confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
    importance REAL NOT NULL CHECK(importance BETWEEN 0 AND 1),
    source_message_ids TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_referenced_at TEXT
);
CREATE TABLE IF NOT EXISTS core_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    identity_mode TEXT NOT NULL DEFAULT 'okabe' CHECK(identity_mode IN ('okabe','self')),
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
    importance REAL NOT NULL CHECK(importance BETWEEN 0 AND 1),
    is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    is_pinned INTEGER NOT NULL DEFAULT 0 CHECK(is_pinned IN (0,1)),
    is_dismissed INTEGER NOT NULL DEFAULT 0 CHECK(is_dismissed IN (0,1)),
    source_message_ids TEXT NOT NULL,
    superseded_by INTEGER REFERENCES core_facts(id),
    created_at TEXT NOT NULL,
    last_referenced_at TEXT
);
CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_type TEXT NOT NULL CHECK(memory_type IN ('episodic','core')),
    memory_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK(dimensions=384),
    vector BLOB NOT NULL,
    PRIMARY KEY(memory_type, memory_id)
);
CREATE TABLE IF NOT EXISTS emotion_states (
    session_id TEXT NOT NULL,
    identity_mode TEXT NOT NULL DEFAULT 'okabe' CHECK(identity_mode IN ('okabe','self')),
    trust REAL NOT NULL,
    attachment REAL NOT NULL,
    irritation REAL NOT NULL,
    anxiety REAL NOT NULL,
    jealousy REAL NOT NULL,
    volatility REAL NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY(session_id, identity_mode)
);
"""


def _memory_path(worldline: str = "steins_gate") -> Path:
    ns = "sg" if worldline == "steins_gate" else "beta"
    return get_data_root() / "worldlines" / ns / "memory.sqlite3"


def _open_memory(worldline: str = "steins_gate") -> sqlite3.Connection:
    conn = sqlite3.connect(_memory_path(worldline))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


@pytest.mark.asyncio
async def test_fresh_init_creates_all_v11_tables_and_passes_validate_schema(isolated_store):
    for worldline in ("steins_gate", "beta"):
        with closing(_open_memory(worldline)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(V11_MEMORY_TABLES) <= tables
            version = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
            assert int(version) == db_module.SCHEMA_VERSION
    status = await validate_schema()
    assert status["ok"] is True
    assert all(status["databases"].values())


@pytest.mark.asyncio
async def test_v10_memory_store_upgrades_additively_without_losing_legacy_rows(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()

    mem_path = tmp_path / "worldlines" / "sg" / "memory.sqlite3"
    mem_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(mem_path)) as conn:
        conn.executescript(FROZEN_V10_MEMORY_DDL)
        conn.execute("INSERT INTO schema_meta(key,value) VALUES('schema_version','10')")
        conn.execute(
            "INSERT INTO core_facts(session_id,identity_mode,fact_key,fact_value,confidence,importance,"
            "is_current,is_pinned,is_dismissed,source_message_ids,created_at) "
            "VALUES('legacy-u','self','drink','coffee',0.9,0.8,1,0,0,'[1]','2026-07-01T00:00:00Z')"
        )
        conn.commit()

    await init_db()
    with closing(_open_memory("steins_gate")) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert set(V11_MEMORY_TABLES) <= tables
        version = int(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0])
        assert version == db_module.SCHEMA_VERSION
        kept = conn.execute("SELECT fact_value FROM core_facts WHERE session_id='legacy-u'").fetchone()
        assert kept is not None and kept["fact_value"] == "coffee"
    assert (await validate_schema())["ok"] is True


@pytest.mark.asyncio
async def test_active_version_constraints_and_invariant_checker(isolated_store):
    fact = await repository.create_stable_fact(
        session_id="schema-u",
        worldline="steins_gate",
        identity_mode="self",
        display_text="喜欢科学",
        semantic_json={"subject": "user", "relation": "likes", "object": "科学"},
    )
    await repository.validate_active_version_invariants(
        worldline="steins_gate", session_id="schema-u", identity_mode="self"
    )
    # Foreign key & CHECK constraints prevent orphan versions and invalid identity modes.
    with closing(_open_memory("steins_gate")) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO stable_facts(fact_id,session_id,identity_mode,state,active_version,is_pinned,created_at,updated_at) "
                "VALUES('bad-mode','schema-u','invalid_mode','active',1,0,'2026-01-01','2026-01-01')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO stable_fact_versions(fact_id,version_no,display_text,semantic_json,semantic_fingerprint,"
                "confidence,change_kind,valid_from) VALUES('missing-fact',1,'x','{}','fp',0.9,'create','2026-01-01')"
            )
    assert fact["version_no"] == 1


@pytest.mark.asyncio
async def test_ingest_job_cursor_uniqueness_enforced_at_db_level(isolated_store):
    with closing(_open_memory("steins_gate")) as conn:
        sql = (
            "INSERT INTO memory_ingest_jobs(job_id,session_id,conversation_id,identity_mode,source_message_id,"
            "pipeline_version,provider_id,model_id,state,attempt_count,retryable,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?, 'pending', 0, 1, '2026-01-01', '2026-01-01')"
        )
        conn.execute(sql, ("j1", "u", "c1", "self", 7, "memory-v11-1", "deepseek", "m"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, ("j2", "u", "c1", "self", 7, "memory-v11-1", "deepseek", "m"))
        # Different pipeline_version on same cursor is permitted.
        conn.execute(sql, ("j3", "u", "c1", "self", 7, "memory-v11-2", "deepseek", "m"))


@pytest.mark.asyncio
async def test_validate_schema_detects_outdated_memory_schema_version(isolated_store):
    with closing(_open_memory("steins_gate")) as conn:
        conn.execute("UPDATE schema_meta SET value='1' WHERE key='schema_version'")
        conn.commit()
    status = await validate_schema()
    assert status["ok"] is False
    assert status["databases"]["steins_gate:memory"] is False
