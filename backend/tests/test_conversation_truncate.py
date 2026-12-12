"""Integration contracts for conversation rollback."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import sqlite3
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest

from pipeline_patch import patch_pipeline
from app import db as db_module
from app import models
from app.services.memory_v11.recall import MemoryScope, RecallRequest, recall_stable_facts
from app.services.memory_v11.reconciler import apply_validated_memory_operations


def _facts_scope(session_id: str) -> dict[str, str]:
    return {"session_id": session_id, "worldline": "steins_gate", "identity_mode": "self"}


def _db_rows(sql: str, params: tuple = ()) -> list[dict]:
    async def _read() -> list[dict]:
        db = await db_module.get_db("steins_gate", "memory")
        try:
            rows = await (await db.execute(sql, params)).fetchall()
            return [dict(row) for row in rows]
        finally:
            await db.close()

    return asyncio.run(_read())


def _db_execute(sql: str, params: tuple = ()) -> None:
    async def _run() -> None:
        db = await db_module.get_db("steins_gate", "memory")
        try:
            await db.execute(sql, params)
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_run())


def _s3d2_obs(
    *,
    ref: str,
    display_text: str,
    source_message_id: int,
    confidence: float = 0.96,
) -> dict:
    return {
        "observation_ref": ref,
        "source_message_ids": [source_message_id],
        "display_text": display_text,
        "semantic": {"subject": "user", "predicate": "marker", "object": display_text[:12]},
        "evidence_kind": "direct_user",
        "memory_class": "stable_candidate",
        "confidence": confidence,
        "expires_at": None,
    }


def _create_conversation(client, session_id: str, title: str) -> str:
    created = client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "title": title,
            "identity_mode": "self",
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


def _seed_fact_via_reconciler(
    *,
    session_id: str,
    display_text: str,
    source_message_id: int,
    conversation_id: str,
    excerpt: str | None = None,
    identity_mode: str = "self",
) -> tuple[str, str]:
    async def _seed() -> tuple[str, str]:
        obs = {
            "observation_ref": "o1",
            "source_message_ids": [source_message_id],
            "display_text": display_text,
            "semantic": {
                "subject": "user",
                "predicate": "likes",
                "object": {"name": display_text[:12]},
            },
            "evidence_kind": "direct_user",
            "memory_class": "stable_candidate",
            "confidence": 0.96,
            "expires_at": None,
        }
        result = await apply_validated_memory_operations(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode=identity_mode,
            observations=[obs],
            operations=[
                {
                    "op": "CREATE",
                    "observation_ref": "o1",
                    "target_fact_id": None,
                    "expected_version": None,
                    "fact_text": display_text,
                    "reason_code": "direct_durable_statement",
                }
            ],
            source_evidence=[
                {
                    "source_message_id": source_message_id,
                    "conversation_id": conversation_id,
                    "source_role": "user",
                    "source_fingerprint": f"fp-{source_message_id}",
                    "source_created_at": "2026-08-01T00:00:00+00:00",
                    "excerpt": excerpt if excerpt is not None else display_text,
                }
            ],
            candidate_allowlist=[],
        )
        fact_id = str(result["created_facts"][0]["fact_id"])
        db = await db_module.get_db("steins_gate", "memory")
        try:
            row = await (
                await db.execute(
                    "SELECT observation_id FROM stable_fact_evidence WHERE fact_id=? LIMIT 1",
                    (fact_id,),
                )
            ).fetchone()
            return fact_id, str(row["observation_id"])
        finally:
            await db.close()

    return asyncio.run(_seed())


def _change(
    owner, fact, expected, conversation, message, text, *, op="REFINE",
    worldline="steins_gate", identity_mode="self",
):
    return asyncio.run(apply_validated_memory_operations(
        session_id=owner, worldline=worldline, identity_mode=identity_mode,
        observations=[_s3d2_obs(ref="o1", display_text=text, source_message_id=message)],
        operations=[{
            "op": op, "observation_ref": "o1", "target_fact_id": fact,
            "expected_version": expected, "fact_text": text if op != "ATTACH" else None,
            "reason_code": {
                "CREATE": "new_fact", "REFINE": "compatible_refinement", "ATTACH": "equivalent_evidence",
            }[op],
        }],
        source_evidence=[{
            "source_message_id": message, "conversation_id": conversation,
            "source_role": "user", "source_fingerprint": f"source-{message}",
            "source_created_at": "2026-11-22T08:00:00+00:00", "excerpt": text,
        }],
        candidate_allowlist=[fact] if fact else [],
    ))


def _message(client, owner, text):
    conversation = _create_conversation(client, owner, text)
    return conversation, asyncio.run(models.save_message(owner, "user", text, conversation_id=conversation))


def _source(client, owner, text):
    conversation = _create_conversation(client, owner, text)
    message = asyncio.run(models.save_message(owner, "user", text, conversation_id=conversation))
    fact, observation = _seed_fact_via_reconciler(
        session_id=owner, display_text=text, source_message_id=message,
        conversation_id=conversation, excerpt=text,
    )
    return conversation, message, fact, observation


def _details(client, owner, fact):
    response = client.get(f"/api/memory/facts/{fact}/details", params=_facts_scope(owner))
    assert response.status_code == 200, response.text
    return response.json()


def _recall(owner, text):
    result = asyncio.run(recall_stable_facts(
        scope=MemoryScope(**_facts_scope(owner)), request=RecallRequest(needs=(text,)),
    ))
    return " ".join(result.records.values())


@pytest.fixture
def isolated_client(app_client, monkeypatch):
    from app.services.memory import EmbeddingAdapter, memory_service

    class _DeterministicEmbedder(EmbeddingAdapter):
        def __init__(self):
            super().__init__(model_name="test-deterministic-768", dimensions=768)

        def _vec(self, seed: str) -> list[float]:
            values: list[float] = []
            for block in range(24):
                digest = hashlib.sha256(f"{seed}:{block}".encode("utf-8")).digest()
                values.extend(int(byte) - 127.5 for byte in digest)
            norm = sum(v * v for v in values) ** 0.5
            return [v / norm for v in values]

        async def encode_passage(self, text: str) -> list[float]:
            return self._vec(f"passage:{text}")

        async def encode_query(self, text: str) -> list[float]:
            return self._vec(f"query:{text}")

        async def encode_cached_passage(self, text: str) -> list[float]:
            return await self.encode_passage(text)

    monkeypatch.setattr(memory_service, "embedder", _DeterministicEmbedder())
    return app_client


def truncate(client, owner, conversation, cutoff, last=None):
    return client.post(
        f"/api/conversations/{conversation}/truncate", params={"session_id": owner},
        json={"from_message_id": cutoff, "expected_last_message_id": last or cutoff},
    )


def save(owner, conversation, text, role="user"):
    return asyncio.run(models.save_message(owner, role, text, conversation_id=conversation))


def test_truncate_keeps_prefix_and_history_only_memory(isolated_client):
    client, owner = isolated_client, "truncate-prefix"
    conversation, _, fact, _ = _source(client, owner, "Remembered before clearing history")
    path = f"/api/conversations/{conversation}"
    params = {"session_id": owner}
    assert client.post(f"{path}/forget", params=params, json={"forget_long_term": False}).status_code == 200
    ids = [
        asyncio.run(models.save_message(owner, role, text, conversation_id=conversation))
        for role, text in (("user", "keep"), ("user", "cut"), ("assistant", "cut reply"))
    ]
    response = truncate(client, owner, conversation, ids[1], ids[-1])
    assert response.status_code == 200, response.text
    assert response.json()["messages_deleted"] == 2
    messages = client.get(f"{path}/messages", params=params).json()
    assert [(row["id"], row["content"]) for row in messages] == [(ids[0], "keep")]
    assert _details(client, owner, fact)["fact"]["display_text"] == "Remembered before clearing history"
    assert _db_rows(
        "SELECT cutoff_message_id,source_message_ids FROM conversation_erasure_requests WHERE cutoff_message_id IS NOT NULL",
    ) == [{"cutoff_message_id": ids[1], "source_message_ids": json.dumps(ids[1:])}]


def test_truncate_recomputes_facts(isolated_client, monkeypatch):
    from app.services.memory import memory_service

    client = isolated_client
    # Run non-retaining cases first so the DB-wide memory export check verifies zero "lighthouse" leakage;
    # run pinned/edited cases last since they intentionally retain their pinned/edited versions.
    for case in ("exclusive", "current", "restore", "support", "unavailable", "pinned", "edited"):
        owner = f"facts-{case}"
        with monkeypatch.context() as mp:
            conversation, _, fact, _ = _source(client, owner, "I run every week")
            cutoff = save(owner, conversation, "I run at the lighthouse")
            if case == "exclusive":
                fact, _ = _seed_fact_via_reconciler(
                    session_id=owner, display_text="I run at the lighthouse",
                    source_message_id=cutoff, conversation_id=conversation,
                )
            else:
                _change(owner, fact, 1, conversation, cutoff, "I run at the lighthouse")
            if case in ("current", "support"):
                other, last = _message(client, owner, "I run on weekends")
                _change(owner, fact, 2, other, last, "I run on weekends", op="REFINE" if case == "current" else "ATTACH")
            if case == "pinned":
                assert client.patch(f"/api/memory/facts/{fact}/presentation", params=_facts_scope(owner),
                                    json={"is_pinned": True}).status_code == 200
            if case == "edited":
                assert client.patch(f"/api/memory/facts/{fact}", params=_facts_scope(owner),
                                    json={"expected_version": 2, "display_text": "edited"}).status_code == 200
            if case == "unavailable":
                mp.setattr(memory_service.embedder, "encode_cached_passage", AsyncMock(side_effect=RuntimeError))
            before = _details(client, owner, fact)
            assert truncate(client, owner, conversation, cutoff).status_code == 200
            if case == "exclusive":
                assert client.get(f"/api/memory/facts/{fact}/details", params=_facts_scope(owner)).status_code == 404
                continue
            details = _details(client, owner, fact)
            if case in ("pinned", "edited"):
                assert details["versions"] == before["versions"]
                continue
            assert details["fact"]["active_version"] == 3
            assert [row["version_no"] for row in details["versions"]] == [1, 3]
            assert "lighthouse" not in str(details)
            assert details["fact"]["display_text"] == ("I run on weekends" if case == "current" else "I run every week")
            assert details["versions"][-1]["restored_from_version"] == (None if case == "current" else 1)
            exported = client.get("/api/data/export?kind=memory&worldline=sg")
            with ZipFile(BytesIO(exported.content)) as archive:
                assert "lighthouse" not in archive.read("sg/memory.json").decode("utf-8")
            vectors = _db_rows("SELECT version_no FROM stable_fact_version_embeddings WHERE fact_id=?", (fact,))
            assert vectors == ([] if case == "unavailable" else [{"version_no": 3}])
            if case in ("support", "unavailable"):
                assert "I run every week" in _recall(owner, "run every week")
                assert "lighthouse" not in _recall(owner, "lighthouse")


def test_diary_windows_at_cutoff(isolated_client):
    from app.services.memory_v11 import diaries

    client = isolated_client
    for state in ("written", "pending", "deleted"):
        for position in ("before", "across", "after"):
            owner = f"diary-cutoff-{state}-{position}"
            conversation, _ = _message(client, owner, "first")
            ids = [save(owner, conversation, str(n)) for n in range(6)]
            first, last = {"before": ids[0:2], "across": ids[1:4:2], "after": ids[4:6]}[position]
            scope = _facts_scope(owner)
            window = dict(**scope, conversation_id=conversation, first_message_id=first, last_message_id=last,
                          due_at=datetime(2099, 1, 1, tzinfo=timezone.utc))
            diary_id = asyncio.run(diaries.register_diary_window(**window))
            assert diary_id
            body = dict(body_ja="日記", body_zh="日记", verified_phrases=[])
            if state == "written":
                assert asyncio.run(diaries.commit_diary(**scope, diary_id=diary_id, **body))
            _db_execute(
                """INSERT INTO memory_ingest_jobs(job_id,session_id,identity_mode,conversation_id,source_message_id,
                            pipeline_version,provider_id,model_id,state,created_at,updated_at,next_attempt_at)
                   VALUES(?,?,'self',?,?,'diary-v1','test','test','pending','now','now','2099-01-01')""",
                (diary_id, owner, conversation, first),
            )
            if state == "deleted":
                asyncio.run(diaries.delete_diary(**scope, diary_id=diary_id))
            assert truncate(client, owner, conversation, ids[2], ids[-1]).status_code == 200
            rows = _db_rows("SELECT last_message_id,state,body_zh FROM memory_diaries WHERE diary_id=?", (diary_id,))
            retained = state == "written" and position == "before" or state == "deleted" and position != "after"
            assert _db_rows("SELECT state FROM memory_ingest_jobs WHERE job_id=?", (diary_id,)) == [
                {"state": "pending" if state == "written" and retained else "cancelled"}
            ]
            assert rows == ([{"last_message_id": ids[1] if position == "across" else last,
                              "state": "discarded" if state == "deleted" else "written",
                              "body_zh": None if state == "deleted" else "日记"}] if retained else [])
            assert not asyncio.run(diaries.commit_diary(**scope, diary_id=diary_id, **body))
            if position == "before" and state == "pending":
                new_id = asyncio.run(diaries.register_diary_window(**window))
                assert new_id and new_id != diary_id
                assert asyncio.run(diaries.commit_diary(**scope, diary_id=new_id, **body))
            if position == "across" and state == "deleted":
                assert asyncio.run(diaries.register_diary_window(**{**window, "last_message_id": ids[1]})) is None


def test_late_extraction_respects_cutoff(isolated_client, monkeypatch):
    from app.services.memory_v11 import jobs

    client = isolated_client
    monkeypatch.setattr(jobs, "process_due_jobs_once", AsyncMock())
    for source_cut, outcome in ((True, "content"), (False, "empty"), (False, "error"), (False, "content")):
        owner = f"truncate-extraction-{source_cut}-{outcome}"
        conversation, prefix = _message(client, owner, "kept user")
        cutoff = save(owner, conversation, "cut user")
        message = cutoff if source_cut else prefix

        async def create_job():
            return await jobs.enqueue_memory_job(
                **_facts_scope(owner), conversation_id=conversation, source_message_id=message,
                provider_id="test", model_id="test",
            )

        def result(text):
            return {
                "observations": [_s3d2_obs(ref="o1", display_text=text, source_message_id=message)],
                "operations": [{"op": "CREATE", "observation_ref": "o1", "fact_text": text,
                                "reason_code": "direct_durable_statement"}],
            }

        async def stale_completion(**kwargs):
            response = await asyncio.to_thread(truncate, client, owner, conversation, cutoff)
            assert response.status_code == 200, response.text
            if outcome == "error":
                raise OSError("provider interrupted")
            return {"observations": [], "operations": []} if outcome == "empty" else result("stale details")

        job_id = asyncio.run(create_job())["job_id"]

        def run(completion):
            return asyncio.run(jobs.process_memory_job(
                job_id=job_id, worldline="steins_gate", memory_completion=completion,
            ))

        job = run(stale_completion)
        assert job["state"] == ("cancelled" if source_cut else "pending")
        assert not _db_rows(
            "SELECT * FROM memory_ingest_receipts WHERE conversation_id=?", (conversation,),
        )
        assert not _db_rows("SELECT * FROM stable_facts WHERE session_id=?", (owner,))
        if not source_cut:
            assert job["attempt_count"] == 0
            fresh = run(AsyncMock(return_value=result("fresh prefix")))
            assert (fresh["state"], fresh["attempt_count"]) == ("completed", 1)
            assert _db_rows(
                """SELECT v.display_text FROM stable_fact_versions v
                   JOIN stable_facts f ON f.fact_id = v.fact_id WHERE f.session_id=?""",
                (owner,),
            ) == [{"display_text": "fresh prefix"}]


def test_recovery_replays_only_history(isolated_client):
    from app.services import conversation_erasure as erasure

    client, owner = isolated_client, "truncate-recovery"
    conversation, cutoff, fact, _ = _source(client, owner, "erase this")
    history_path = db_module.get_data_root() / "worldlines" / "sg" / "history.sqlite3"
    with closing(sqlite3.connect(history_path)) as conn:
        conn.execute(
            """CREATE TRIGGER fail_truncate_history BEFORE DELETE ON messages
               BEGIN SELECT RAISE(ABORT, 'history interrupted'); END"""
        )
        conn.commit()
    try:
        with pytest.raises(sqlite3.IntegrityError, match="history interrupted"):
            truncate(client, owner, conversation, cutoff)
    finally:
        with closing(sqlite3.connect(history_path)) as conn:
            conn.execute("DROP TRIGGER IF EXISTS fail_truncate_history")
            conn.commit()

    assert len(asyncio.run(models.get_session_messages(owner, conversation_id=conversation))) == 1
    assert client.get(f"/api/memory/facts/{fact}/details", params=_facts_scope(owner)).status_code == 404
    # Replaying recovery deletes the interrupted history slice without re-erasing newer rows.
    asyncio.run(erasure.resume_erasures(worldline="steins_gate"))
    new = save(owner, conversation, "new history")
    asyncio.run(erasure.resume_erasures(worldline="steins_gate"))
    assert [row["id"] for row in asyncio.run(models.get_recent_messages(owner, conversation_id=conversation))] == [new]


def test_truncate_conflicts_and_scope(isolated_client):
    from app.routers.chat_ws import SessionState, sessions
    from app.services.conversations import conversation_service

    client, owner = isolated_client, "truncate-conflict"
    conversation, cutoff = _message(client, owner, "cut me")
    reply = save(owner, conversation, "reply", "assistant")
    other = asyncio.run(conversation_service.create(owner, "steins_gate", identity_mode="okabe"))["id"]
    other_message = save(owner, other, "other identity")
    beta = asyncio.run(conversation_service.create(owner, "beta", identity_mode="self"))["id"]
    asyncio.run(models.save_message(owner, "user", "beta only", "beta", conversation_id=beta))
    session = SessionState(owner)
    session.conversation_id = conversation
    session.is_busy = True
    sessions[owner] = session
    try:
        busy = truncate(client, owner, conversation, cutoff, reply)
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "conversation_busy"
        session.is_busy = False
        changed = truncate(client, owner, conversation, cutoff)
        assert changed.status_code == 409 and changed.json()["detail"]["code"] == "conversation_changed"
        assert truncate(client, owner, conversation, reply).status_code == 422
        assert truncate(client, owner, conversation, other_message, reply).status_code == 422
        assert truncate(client, "distinct-owner", conversation, cutoff, reply).status_code == 404
        assert not _db_rows("SELECT * FROM conversation_erasure_requests")
        assert truncate(client, owner, conversation, cutoff, reply).status_code == 200
        assert session.last_assistant_emotion == "neutral" and session.history == []
        for cid, worldline, kept in [(other, "steins_gate", "other identity"), (beta, "beta", "beta only")]:
            assert [m["content"] for m in asyncio.run(models.get_session_messages(owner, worldline, cid))] == [kept]
    finally:
        sessions.pop(owner, None)


def test_truncate_blocks_stale_title_and_summary_but_retitles_prefix(
    isolated_client, isolated_provider_credentials, monkeypatch,
):
    from app.services.conversations import conversation_service

    client, owner = isolated_client, "truncate-late-writers"
    isolated_provider_credentials.set("deepseek", "test-credential")
    params = {"session_id": owner}
    created = client.post("/api/conversations", json=params)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    prefix = save(owner, cid, "kept user")
    prefix_reply = save(owner, cid, "kept reply", "assistant")
    cutoff = save(owner, cid, "cut old details")
    scheduled = []
    monkeypatch.setattr(conversation_service, "schedule_auto_title", lambda *args, **kwargs: scheduled.append((args, kwargs)))

    async def stale_title(**kwargs):
        response = await asyncio.to_thread(truncate, client, owner, cid, cutoff)
        assert response.status_code == 200, response.text
        return {"title": "stale title"}

    snapshot = SimpleNamespace(require=lambda _task: None, model_id="test",
                               adapter=SimpleNamespace(complete_json=stale_title))

    async def run_writers():
        epoch = await models.get_conversation_content_epoch(owner, conversation_id=cid)
        record = await conversation_service.generate_auto_title(
            cid, owner, "steins_gate", user_text="cut old details", assistant_text="", api_key="test",
            provider_snapshot=snapshot,
        )
        assert record["title"] == "New Conversation"
        assert not await models.save_memory_summary(owner, "stale summary", conversation_id=cid, expected_epoch=epoch)
        (args, kwargs), = scheduled
        assert (kwargs["user_text"], kwargs["assistant_text"]) == ("kept user", "kept reply")
        assert kwargs["expected_erasure"] > 0
        await models.invalidate_memory_summaries(owner, "steins_gate")
        snapshot.adapter.complete_json = AsyncMock(return_value={"title": "retained prefix"})
        kwargs["provider_snapshot"] = snapshot
        retitled = await conversation_service.generate_auto_title(*args, **kwargs)
        assert retitled["title"] == "retained prefix"

    asyncio.run(run_writers())
    assert [m["content"] for m in asyncio.run(models.get_session_messages(owner, conversation_id=cid))] == [
        "kept user", "kept reply"
    ]
    assert not asyncio.run(models.get_latest_summary(owner, conversation_id=cid))
    assert truncate(client, owner, cid, prefix, prefix_reply).status_code == 200
    assert len(scheduled) == 1


@pytest.mark.parametrize("operation", ["delete_fact", "truncate", "forget", "delete"])
def test_streaming_reply_across_memory_or_history_erasure(
    isolated_client, isolated_provider_credentials, monkeypatch, operation,
):
    from app.routers import chat_ws
    from app.services.conversation_erasure import request_erasure
    from app.services.memory_v11 import jobs
    from test_emotion_per_conversation import _ScriptedDeepSeek, _SilentTTS

    client, owner = isolated_client, "streaming-erasure"
    isolated_provider_credentials.set("deepseek", "test-credential")
    _, _, fact, _ = _source(client, owner, "I like jasmine tea")
    record = client.post("/api/conversations", json={"session_id": owner, "identity_mode": "self"})
    assert record.status_code == 201, record.text
    cid = record.json()["id"]
    started, release = Event(), Event()
    reply = "[EMO:sad] そうね。"

    class Provider(_ScriptedDeepSeek):
        async def get_chat_stream(self, active_history, **kwargs):
            yield {"content": reply, "tool_calls": None}
            started.set()
            assert await asyncio.to_thread(release.wait, 10)

        async def complete_json(self, **kwargs):
            return {"title": "流式回复标题"}

    patch_pipeline(monkeypatch, "deepseek_service", Provider([]))
    monkeypatch.setattr(chat_ws, "tts_manager", _SilentTTS())
    monkeypatch.setattr(jobs, "process_due_jobs_once", AsyncMock())
    try:
        with client.websocket_connect(f"/ws/chat?session_id={owner}") as ws:
            ws.send_json({"type": "auth", "protocol_version": 2, "client": "desktop",
                          "conversation_mode": "history", "conversation_id": cid})
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "chat.send", "content": "next user message"})
            try:
                assert started.wait(5)
                if operation == "delete_fact":
                    deleted = client.delete(f"/api/memory/facts/{fact}", params={
                        **_facts_scope(owner), "expected_version": 1,
                    })
                    assert deleted.status_code == 200, deleted.text
                else:
                    cutoff = None
                    if operation == "truncate":
                        rows = asyncio.run(models.get_session_messages(owner, conversation_id=cid))
                        cutoff = (rows[-1]["id"], rows[-1]["id"])
                    asyncio.run(request_erasure(
                        session_id=owner, identity_mode="self", worldline="steins_gate",
                        conversation_id=cid, action="delete" if operation == "delete" else "forget",
                        forget_long_term=operation == "truncate", cutoff=cutoff,
                    ))
            finally:
                release.set()

            terminal = None
            status_done = False
            for _ in range(100):
                frame = ws.receive_json()
                if frame["type"] == "status" and frame["state"] == "done":
                    status_done = True
                if frame["type"] in {"turn.completed", "turn.cancelled", "error"}:
                    terminal = frame["type"]
                if terminal and (status_done or terminal != "turn.completed"):
                    break
            expected = "turn.completed" if operation == "delete_fact" else "turn.cancelled"
            assert terminal == expected
        history = client.get(f"/api/conversations/{cid}/messages", params={"session_id": owner})
        if operation == "delete_fact":
            assert [(row["role"], row["content"]) for row in history.json()] == [
                ("user", "next user message"), ("assistant", reply),
            ]
            deadline = time.monotonic() + 3.0
            title = ""
            while time.monotonic() < deadline:
                title = client.get(f"/api/conversations/{cid}", params={"session_id": owner}).json()["title"]
                if title == "流式回复标题":
                    break
                time.sleep(0.01)
            assert title == "流式回复标题"
        elif operation == "delete":
            assert history.status_code == 404
        else:
            assert history.json() == []
    finally:
        chat_ws.sessions.pop(owner, None)


def test_truncate_succeeds_when_retitle_raises(isolated_client, monkeypatch):
    from app.services.conversations import conversation_service

    client, owner = isolated_client, "truncate-retitle-error"
    cid, kept, _, _ = _source(client, owner, "kept context")
    cut = save(owner, cid, "cut context")
    retitle = AsyncMock(side_effect=RuntimeError)
    monkeypatch.setattr(conversation_service, "retitle_after_truncate", retitle)
    response = truncate(client, owner, cid, cut)
    assert response.status_code == 200, response.text
    assert response.json()["messages_deleted"] == 1
    retitle.assert_awaited_once()
    assert _db_rows("SELECT state FROM conversation_erasure_requests") == [{"state": "completed"}]
    rows = asyncio.run(models.get_session_messages(owner, conversation_id=cid))
    assert [row["id"] for row in rows] == [kept]


def test_websocket_waits_for_truncate_and_uses_reloaded_prompt(
    isolated_client, isolated_provider_credentials, monkeypatch,
):
    from app.routers import chat_ws, conversations
    from app.services.conversations import conversation_service
    from app.services.memory_v11 import jobs
    from test_emotion_per_conversation import _ScriptedDeepSeek, _SilentTTS

    client, owner, other_owner = isolated_client, "truncate-live", "truncate-other"
    isolated_provider_credentials.set("deepseek", "test-credential")
    cid, _, fact, _ = _source(client, owner, "I run every week")
    save(owner, cid, "[EMO:sad] かなしいわ。", "assistant")
    cutoff = save(owner, cid, "cut the secret lighthouse")
    _change(owner, fact, 1, cid, cutoff, "cut the secret lighthouse")
    last = save(owner, cid, "[EMO:happy] 実験成功よ！", "assistant")
    other_cid, _ = _message(client, other_owner, "parallel conversation")
    asyncio.run(models.save_memory_summary(owner, "cut old summary", conversation_id=cid))
    monkeypatch.setattr(jobs, "process_due_jobs_once", AsyncMock())
    monkeypatch.setattr(conversation_service, "schedule_auto_title", lambda *a, **kw: None)
    monkeypatch.setattr(chat_ws, "tts_manager", _SilentTTS())
    captured = []

    class Provider(_ScriptedDeepSeek):
        async def get_chat_stream(self, active_history, **kwargs):
            captured.append(str((active_history, kwargs.get("system_prompt"))))
            async for part in super().get_chat_stream(active_history, **kwargs):
                yield part

    patch_pipeline(monkeypatch, "deepseek_service", Provider(["[EMO:sad] そうね。", "[EMO:sad] そうね。"]))
    paused, release, attempted, admitted = Event(), Event(), Event(), Event()
    original_request_erasure = conversations.request_erasure
    admission = chat_ws.session_admission

    async def pause(*args, **kwargs):
        if kwargs.get("cutoff") is not None:
            paused.set()
            assert await asyncio.to_thread(release.wait, 10)
        return await original_request_erasure(*args, **kwargs)

    @asynccontextmanager
    async def observe(session):
        if session.session_id == owner:
            attempted.set()
        async with admission(session):
            if session.session_id == owner:
                admitted.set()
            yield

    monkeypatch.setattr(conversations, "request_erasure", pause)
    monkeypatch.setattr(chat_ws, "session_admission", observe)

    def auth(socket, conversation):
        socket.send_json({"type": "auth", "protocol_version": 2, "client": "desktop",
                          "conversation_mode": "history", "conversation_id": conversation})
        assert socket.receive_json()["type"] == "session.ready"

    def completed(socket):
        for _ in range(24):
            frame = socket.receive_json()
            assert frame["type"] != "error", frame
            if frame["type"] == "turn.completed":
                return
        pytest.fail("No completed turn")

    try:
        with client.websocket_connect(f"/ws/chat?session_id={owner}") as ws, \
                client.websocket_connect(f"/ws/chat?session_id={other_owner}") as other_ws, \
                ThreadPoolExecutor() as pool:
            auth(ws, cid)
            auth(other_ws, other_cid)
            pending = pool.submit(truncate, client, owner, cid, cutoff, last)
            try:
                assert paused.wait(5)
                ws.send_json({"type": "chat.send", "content": "next user message"})
                assert attempted.wait(5)
                other_ws.send_json({"type": "chat.send", "content": "parallel user message"})
                completed(other_ws)
                assert not admitted.is_set()
            finally:
                release.set()
            assert pending.result(timeout=10).status_code == 200
            completed(ws)
            assert chat_ws.sessions[owner].last_assistant_emotion == "sad"
            assert chat_ws.sessions[owner].content_epoch == 1
        prompt, = [text for text in captured if "next user message" in text]
        assert "かなしいわ。" in prompt
        assert "実験成功よ！" not in prompt and "cut old summary" not in prompt and "lighthouse" not in prompt
        rows = asyncio.run(models.get_session_messages(owner, conversation_id=cid))
        assert "next user message" in [row["content"] for row in rows]
        clean = client.post(f"/api/conversations/{cid}/forget", params={"session_id": owner}, json={})
        assert clean.status_code == 200 and chat_ws.sessions[owner].last_assistant_emotion == "neutral"
    finally:
        chat_ws.sessions.pop(owner, None)
        chat_ws.sessions.pop(other_owner, None)


def test_truncate_does_not_reuse_fact_version_numbers(isolated_client):
    from app.services.memory_v11.contracts import MemoryValidationError

    client, owner = isolated_client, "truncate-aba"
    cid, _, fact, _ = _source(client, owner, "I run every week")
    cutoff = save(owner, cid, "I run at the lighthouse")
    _change(owner, fact, 1, cid, cutoff, "I run at the lighthouse")
    delayed, delayed_source = _message(client, owner, "I run at dawn")
    assert truncate(client, owner, cid, cutoff).status_code == 200
    restored = _details(client, owner, fact)["fact"]["active_version"]
    later, later_source = _message(client, owner, "I run at midday")
    _change(owner, fact, restored, later, later_source, "I run at midday")
    with pytest.raises(MemoryValidationError) as rejected:
        _change(owner, fact, 2, delayed, delayed_source, "I run at dawn")
    assert rejected.value.code == "expected_version_mismatch"
    assert _details(client, owner, fact)["fact"]["active_version"] == 4


def test_preparation_error_preserves_history_and_memory(isolated_client, monkeypatch):
    from app.services.memory_v11 import indexing

    client, owner = isolated_client, "truncate-preflight"
    cid, _, fact, _ = _source(client, owner, "I run every week")
    cutoff = save(owner, cid, "I run at the lighthouse")
    _change(owner, fact, 1, cid, cutoff, "I run at the lighthouse")
    monkeypatch.setattr(indexing, "prepare_passage_embedding", AsyncMock(side_effect=OSError("preparation failure")))
    with pytest.raises(OSError, match="preparation failure"):
        truncate(client, owner, cid, cutoff)
    assert len(asyncio.run(models.get_session_messages(owner, conversation_id=cid))) == 2
    assert _details(client, owner, fact)["fact"]["active_version"] == 2
    assert not _db_rows("SELECT * FROM conversation_erasure_requests")
