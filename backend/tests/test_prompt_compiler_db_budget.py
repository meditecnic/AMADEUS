"""Regression tests for per-turn SQLite connection sharing and bounded prompt queries."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import aiosqlite
import pytest

from app import models
from app.db import get_db, init_db, reset_initialization_cache
from app.services.conversations import conversation_service
from app.services.memory_v11.repository import create_stable_fact
from app.services.prompt_compiler import (
    DIARY_MAX_ITEMS,
    _select_v11_prompt_diaries,
    _self_familiarity,
    compile_for_session,
)
from app.services.turn_pipeline.processor import TurnState


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


async def _seed_rich_self_session(
    *,
    session_id: str,
    worldline: str = "steins_gate",
    fact_count: int = 40,
    diary_count: int = 20,
    message_count: int = 12,
) -> tuple[str, list[dict]]:
    conv = await conversation_service.create(
        session_id,
        worldline,
        identity_mode="self",
    )
    conv_id = str(conv["id"])

    history: list[dict] = []
    for i in range(message_count):
        role = "user" if i % 2 == 0 else "assistant"
        mid = await models.save_message(
            session_id,
            role,
            f"message {i} 关于量子力学实验",
            worldline=worldline,
            conversation_id=conv_id,
        )
        history.append({"id": int(mid), "role": role, "content": f"message {i}"})

    for i in range(fact_count):
        await create_stable_fact(
            session_id=session_id,
            worldline=worldline,
            identity_mode="self",
            display_text=f"FACT_{i:02d} 喜欢量子力学与热咖啡",
            semantic_json={"subject": "user", "relation": "likes", "object": f"topic_{i}"},
        )

    mdb = await get_db(worldline, "memory")
    try:
        base_time = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        for i in range(6):
            obs_id = f"obs-{i}-{uuid4().hex[:8]}"
            exp_id = f"exp-{i}-{uuid4().hex[:8]}"
            created = (base_time + timedelta(hours=i)).isoformat()
            await mdb.execute(
                """INSERT INTO memory_observations(
                       observation_id, session_id, identity_mode, display_text,
                       semantic_json, semantic_fingerprint, evidence_kind,
                       memory_class, confidence, status, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,'direct_user','episodic',0.9,'attached',?,?)""",
                (
                    obs_id,
                    session_id,
                    "self",
                    f"昨天讨论了量子力学实验 {i}",
                    "{}",
                    f"fp-exp-{i}",
                    created,
                    created,
                ),
            )
            await mdb.execute(
                """INSERT INTO experiences(
                       experience_id, session_id, identity_mode, conversation_id,
                       observation_id, display_text, semantic_json, semantic_fingerprint,
                       confidence, status, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,0.9,'active',?,?)""",
                (
                    exp_id,
                    session_id,
                    "self",
                    conv_id,
                    obs_id,
                    f"昨天讨论了量子力学实验 {i}",
                    "{}",
                    f"fp-exp-{i}",
                    created,
                    created,
                ),
            )
        other_conv = f"older-conv-{uuid4().hex[:8]}"
        for i in range(diary_count):
            diary_id = f"diary-{i:03d}-{uuid4().hex[:6]}"
            written = (base_time + timedelta(hours=i)).isoformat()
            await mdb.execute(
                """INSERT INTO memory_diaries(
                       diary_id, session_id, identity_mode, conversation_id,
                       first_message_id, last_message_id, source_count,
                       source_fingerprint, content_epoch, due_at, state,
                       body_ja, body_zh, verified_phrases_json, created_at, written_at
                   ) VALUES(?,?,?,?,?,?,4,?,0,?,'written',?,?,?, ?, ?)""",
                (
                    diary_id,
                    session_id,
                    "self",
                    other_conv,
                    i * 10 + 1,
                    i * 10 + 4,
                    f"dfp-{i}",
                    written,
                    f"量子力学の話をした日記 {i}",
                    f"聊了量子力学的日记 {i}",
                    "[]",
                    written,
                    written,
                ),
            )
        await mdb.commit()
    finally:
        await mdb.close()

    return conv_id, history


def _install_connect_spy(monkeypatch):
    real_connect = aiosqlite.connect
    opened: list[dict] = []
    executed_sql: list[tuple[str, str]] = []

    class _TracingConnection:
        def __init__(self, conn: aiosqlite.Connection, record: dict):
            self._conn = conn
            self._record = record

        @property
        def row_factory(self):
            return self._conn.row_factory

        @row_factory.setter
        def row_factory(self, value):
            self._conn.row_factory = value

        async def execute(self, sql, parameters=None):
            executed_sql.append((self._record["name"], str(sql)))
            if parameters is None:
                return await self._conn.execute(sql)
            return await self._conn.execute(sql, parameters)

        async def close(self):
            self._record["closed"] = True
            return await self._conn.close()

        def __getattr__(self, item):
            return getattr(self._conn, item)

    class _TracingConnectAwaitable:
        def __init__(self, path: str, pending):
            self._path = path
            self._pending = pending

        def __await__(self):
            async def _open():
                conn = await self._pending
                record = {"path": str(self._path), "name": Path(str(self._path)).name, "closed": False}
                opened.append(record)
                return _TracingConnection(conn, record)

            return _open().__await__()

        def __getattr__(self, item):
            return getattr(self._pending, item)

    def spy_connect(database, *args, **kwargs):
        return _TracingConnectAwaitable(str(database), real_connect(database, *args, **kwargs))

    monkeypatch.setattr(aiosqlite, "connect", spy_connect)
    return opened, executed_sql


@pytest.mark.asyncio
async def test_compile_for_session_shares_at_most_two_connections_and_closes_promptly(
    isolated_store, monkeypatch
):
    session_id = f"budget-conn-{uuid4().hex[:8]}"
    conv_id, history = await _seed_rich_self_session(session_id=session_id)
    session = SimpleNamespace(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        conversation_id=conv_id,
        base_system_prompt="You are Amadeus Kurisu.",
        system_prompt="You are Amadeus Kurisu.",
        memory_summary="",
        history=history,
        self_name="",
        identity_acknowledged=False,
    )

    opened, executed_sql = _install_connect_spy(monkeypatch)
    prompt = await compile_for_session(session, "量子力学与热咖啡实验")

    assert prompt
    assert len(opened) <= 2, f"expected <=2 SQLite opens, got {len(opened)}: {[r['name'] for r in opened]}"
    names = [r["name"] for r in opened]
    assert names.count("memory.sqlite3") <= 1
    assert names.count("history.sqlite3") <= 1
    assert all(r["closed"] for r in opened), "all per-turn SQLite connections must be closed immediately"

    stable_fact_queries = [
        sql for db_name, sql in executed_sql if db_name == "memory.sqlite3" and "FROM stable_facts" in sql
    ]
    assert len(stable_fact_queries) == 1, (
        f"expected stable_facts to be queried once per turn, got {len(stable_fact_queries)}"
    )

    diary_queries = [
        sql for db_name, sql in executed_sql if db_name == "memory.sqlite3" and "FROM memory_diaries" in sql
    ]
    assert diary_queries and all("LIMIT" in sql.upper() for sql in diary_queries), (
        f"expected bounded LIMIT on memory_diaries queries, got: {diary_queries}"
    )

    familiarity_count_queries = [
        sql
        for db_name, sql in executed_sql
        if db_name == "history.sqlite3" and "COUNT(*)" in sql.upper() and "FROM messages" in sql
    ]
    assert familiarity_count_queries and all("LIMIT 6" in sql.upper() for sql in familiarity_count_queries), (
        f"expected bounded LIMIT 6 subquery for _self_familiarity, got: {familiarity_count_queries}"
    )


@pytest.mark.asyncio
async def test_standalone_diary_and_familiarity_helpers_issue_bounded_queries(
    isolated_store, monkeypatch
):
    session_id = f"budget-helpers-{uuid4().hex[:8]}"
    conv_id, history = await _seed_rich_self_session(
        session_id=session_id, fact_count=4, diary_count=15, message_count=12
    )
    session = SimpleNamespace(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        conversation_id=conv_id,
        history=history,
    )

    opened, executed_sql = _install_connect_spy(monkeypatch)
    diaries = await _select_v11_prompt_diaries(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        sent_message_ids=[m["id"] for m in history],
        conversation_id=conv_id,
    )
    familiarity = await _self_familiarity(session, [], user_message="你好")

    assert len(diaries) == DIARY_MAX_ITEMS
    assert familiarity == "familiar"
    assert all(r["closed"] for r in opened)

    diary_queries = [
        sql for db_name, sql in executed_sql if db_name == "memory.sqlite3" and "FROM memory_diaries" in sql
    ]
    assert diary_queries and all("LIMIT" in sql.upper() for sql in diary_queries)

    familiarity_queries = [
        sql
        for db_name, sql in executed_sql
        if db_name == "history.sqlite3" and "COUNT(*)" in sql.upper()
    ]
    assert familiarity_queries and all("LIMIT 6" in sql.upper() for sql in familiarity_queries)


@pytest.mark.asyncio
async def test_get_db_avoids_redundant_busy_timeout_pragmas_and_preserves_safety(
    isolated_store, monkeypatch
):
    opened, executed_sql = _install_connect_spy(monkeypatch)
    db = await get_db("steins_gate", "memory")
    try:
        pragmas = [sql for _, sql in executed_sql if sql.upper().startswith("PRAGMA ")]
        busy_pragmas = [p for p in pragmas if "busy_timeout" in p.lower()]
        assert len(busy_pragmas) == 1, f"expected 1 busy_timeout PRAGMA, got {len(busy_pragmas)}: {pragmas}"
        assert any("journal_mode=wal" in p.lower() for p in pragmas)
        assert any("foreign_keys=on" in p.lower() for p in pragmas)
        assert any("secure_delete=on" in p.lower() for p in pragmas)

        sec_del = await (await db.execute("PRAGMA secure_delete")).fetchone()
        fk = await (await db.execute("PRAGMA foreign_keys")).fetchone()
        jm = await (await db.execute("PRAGMA journal_mode")).fetchone()
        assert int(sec_del[0]) == 1
        assert int(fk[0]) == 1
        assert str(jm[0]).lower() == "wal"
    finally:
        await db.close()
    assert all(r["closed"] for r in opened)


@pytest.mark.asyncio
async def test_turn_state_preparation_reuses_shared_connections(isolated_store, monkeypatch):
    session_id = f"budget-turn-{uuid4().hex[:8]}"
    conv_id, history = await _seed_rich_self_session(
        session_id=session_id, fact_count=10, diary_count=10, message_count=12
    )
    from app.services.provider_runtime import provider_registry

    default_model = provider_registry.snapshot("deepseek").model_id
    current_epoch = await models.get_conversation_content_epoch(session_id, "steins_gate", conv_id)
    session = SimpleNamespace(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        default_identity_mode="self",
        conversation_id=conv_id,
        conversation_mode="history",
        base_system_prompt="You are Amadeus Kurisu.",
        system_prompt="You are Amadeus Kurisu.",
        memory_summary="",
        history=list(history),
        _history=list(history),
        self_name="",
        identity_acknowledged=False,
        erasure_pending=False,
        active_turn_id=None,
        turn=SimpleNamespace(replacement=SimpleNamespace(user_id=history[-2]["id"], reply_id=history[-1]["id"]), hidden=False),
        api_key="test-key",
        provider_id="deepseek",
        model=default_model,
        temperature=0.7,
        reasoning_effort=None,
        content_epoch=current_epoch,
        protocol_version=1,
        revision=0,
        client_type="text",
    )

    send_queue: asyncio.Queue = asyncio.Queue()
    turn = TurnState(session, "量子力学实验", send_queue, 1, ())

    opened, _ = _install_connect_spy(monkeypatch)
    ok = await turn.receive(lambda: None)
    assert ok is True
    await turn.prepare_context()

    assert len(opened) <= 2, f"expected <=2 SQLite opens across receive+prepare_context, got {len(opened)}: {[r['name'] for r in opened]}"
    assert all(r["closed"] for r in opened)


@pytest.mark.asyncio
async def test_familiarity_threshold_and_tombstone_exclusion_preserved(isolated_store):
    session_id = f"budget-fam-{uuid4().hex[:8]}"
    conv = await conversation_service.create(session_id, "steins_gate", identity_mode="self")
    conv_id = str(conv["id"])

    for i in range(4):
        await models.save_message(
            session_id, "user", f"u{i}", worldline="steins_gate", conversation_id=conv_id
        )

    session = SimpleNamespace(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        conversation_id=conv_id,
        base_system_prompt="You are Amadeus Kurisu.",
        system_prompt="You are Amadeus Kurisu.",
        memory_summary="",
        history=[],
        self_name="",
        identity_acknowledged=False,
    )

    await compile_for_session(session, "第五句")
    assert session.turn_compiled_prompt.inputs.familiarity == "initial"

    await models.save_message(
        session_id, "user", "u4", worldline="steins_gate", conversation_id=conv_id
    )
    await compile_for_session(session, "第六句")
    assert session.turn_compiled_prompt.inputs.familiarity == "familiar"


@pytest.mark.asyncio
async def test_diary_query_uses_idx_memory_diaries_written(isolated_store):
    mdb = await get_db("steins_gate", "memory")
    try:
        plan_rows = await (
            await mdb.execute(
                """EXPLAIN QUERY PLAN
                   SELECT diary_id,conversation_id,first_message_id,last_message_id,source_count,content_epoch,
                          body_ja,body_zh,verified_phrases_json,written_at
                   FROM memory_diaries
                   WHERE session_id=? AND identity_mode=? AND state='written' AND deleted_at IS NULL
                   ORDER BY written_at DESC,diary_id
                   LIMIT ?""",
                ("s1", "self", 12),
            )
        ).fetchall()
        plan_text = " ".join(str(r["detail"]) for r in plan_rows)
        assert "idx_memory_diaries_written" in plan_text, f"unexpected query plan: {plan_text}"
        assert "TEMP B-TREE" not in plan_text.upper(), f"unexpected temp sort in plan: {plan_text}"
    finally:
        await mdb.close()
