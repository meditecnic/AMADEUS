"""Public black-box contracts for ephemeral memory WS notifications and referenced items."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app import models
from app.db import get_db, init_db, reset_initialization_cache
from app.routers import chat_ws
from app.services.conversations import conversation_service
from app.services.memory import EmbeddingAdapter, memory_service
from app.services.memory_v11 import events, jobs, repository
from app.services.prompt_compiler import CompiledPrompt
from app.services.turn_pipeline.session_state import SessionState


class _OfflineEmbedder(EmbeddingAdapter):
    def __init__(self) -> None:
        super().__init__(model_name="test-deterministic-768", dimensions=768)

    async def encode_passage(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 767

    async def encode_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 767


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    monkeypatch.setattr(memory_service, "embedder", _OfflineEmbedder())
    yield tmp_path
    reset_initialization_cache()


async def _make_job(*, session: str, identity_mode: str = "self", text: str = "我喜欢猫") -> dict:
    conv = await conversation_service.create(session, "steins_gate", identity_mode=identity_mode)
    cid = str(conv["id"])
    mid = await models.save_message(session, "user", text, worldline="steins_gate", turn_id="t1", conversation_id=cid)
    return await jobs.enqueue_memory_job(
        session_id=session,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode=identity_mode,
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )


async def _create_completion(**_kwargs) -> dict:
    return {
        "observations": [
            {
                "observation_ref": "o1",
                "display_text": "用户喜欢猫",
                "semantic": {"subject": "user", "relation": "likes", "object": "猫"},
                "evidence_kind": "direct_user",
                "memory_class": "stable_candidate",
                "confidence": 0.95,
            },
            {
                "observation_ref": "e1",
                "display_text": "周末去了猫咖",
                "semantic": {"subject": "user", "relation": "visited", "object": "猫咖"},
                "evidence_kind": "direct_user",
                "memory_class": "episodic",
                "confidence": 0.9,
            },
        ],
        "operations": [
            {
                "op": "CREATE",
                "observation_ref": "o1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "用户喜欢猫",
                "reason_code": "direct_durable_statement",
            },
            {
                "op": "CREATE",
                "observation_ref": "e1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "周末去了猫咖",
                "reason_code": "direct_durable_statement",
            },
        ],
    }


def test_failed_memory_notifies_its_line_and_can_be_retried_from_history(app_client, monkeypatch):
    monkeypatch.setattr(memory_service, "embedder", _OfflineEmbedder())
    app_client.portal.call(jobs.stop_background_worker)
    owner = f"failed-{uuid4().hex[:8]}"
    job = app_client.portal.call(lambda: _make_job(session=owner))
    cid = job["conversation_id"]
    failure = {"job_id": job["job_id"], "identity_mode": "self", "retryable": True}

    async def invalid(**kwargs):
        return {"observations": "wrong format"}

    async def run():
        result = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=invalid)
        assert result["state"] == "failed"

    with app_client.websocket_connect(f"/ws/chat?session_id={owner}") as ws:
        ws.send_json({"type": "auth", "conversation_id": cid})
        assert ws.receive_json()["type"] == "session.ready"
        app_client.portal.call(run)
        ws.send_json({"type": "unknown-probe"})
        assert ws.receive_json() == {
            "type": "memory.failed", "conversation_id": cid, "turn_id": "t1",
            "source_message_id": job["source_message_id"], "failure": failure,
        }

    history = f"/api/conversations/{cid}/messages?session_id={owner}"
    row, = app_client.get(history).json()
    assert row["memory_failure"] == failure
    retry = f"/api/memory/jobs/{job['job_id']}/retry?session_id={owner}&identity_mode="
    assert app_client.post(retry + "okabe").status_code == 403
    assert app_client.post(retry + "self").json()["state"] == "pending"
    assert "memory_failure" not in app_client.get(history).json()[0]


def test_ws_memory_recorded_is_scoped_to_the_active_conversation(app_client, monkeypatch):
    monkeypatch.setattr(memory_service, "embedder", _OfflineEmbedder())
    session_id = f"events-ws-{uuid4().hex[:8]}"
    conv = app_client.post(
        "/api/conversations", json={"session_id": session_id, "worldline": "steins_gate", "identity_mode": "self"}
    ).json()
    other = app_client.post(
        "/api/conversations", json={"session_id": session_id, "worldline": "steins_gate", "identity_mode": "okabe"}
    ).json()

    async def run_job_for(conversation_id: str, identity_mode: str):
        mid = await models.save_message(
            session_id, "user", "我喜欢猫", worldline="steins_gate", turn_id="t1", conversation_id=conversation_id
        )
        job = await jobs.enqueue_memory_job(
            session_id=session_id,
            worldline="steins_gate",
            conversation_id=conversation_id,
            identity_mode=identity_mode,
            source_message_id=mid,
            provider_id="deepseek",
            model_id="deepseek-chat",
        )
        await jobs.process_memory_job(job_id=job["job_id"], memory_completion=_create_completion)
        await asyncio.sleep(0.05)

    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json({"type": "auth", "conversation_id": conv["id"]})
        assert ws.receive_json()["type"] == "session.ready"

        # Job in another conversation/identity must NOT leak to the active socket.
        app_client.portal.call(run_job_for, other["id"], "okabe")
        # Job in active conversation delivers memory.recorded.
        app_client.portal.call(run_job_for, conv["id"], "self")
        ws.send_json({"type": "unknown-probe"})
        first = ws.receive_json()
        assert first["type"] == "memory.recorded", first
        assert first["conversation_id"] == conv["id"]
        assert ws.receive_json()["type"] == "error"


@pytest.mark.asyncio
async def test_writer_rechecks_current_conversation():
    session = SessionState("writer192")
    session.conversation_id = "now"
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait((session.current_epoch, {"type": "memory.recorded", "conversation_id": "old"}))
    queue.put_nowait(None)
    ws = AsyncMock()
    await chat_ws.writer_loop(queue, session, ws)
    ws.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_reference_order_dedup_residents_and_limit(isolated_store):
    owner = f"ref-{uuid4().hex[:8]}"
    job = await _make_job(session=owner)
    await jobs.process_memory_job(job_id=job["job_id"], memory_completion=_create_completion)
    db = await get_db("steins_gate", "memory")
    try:
        fact = await (await db.execute("SELECT fact_id FROM stable_facts WHERE session_id=?", (owner,))).fetchone()
        exp = await (await db.execute("SELECT experience_id FROM experiences WHERE session_id=?", (owner,))).fetchone()
    finally:
        await db.close()
    resident = (
        await repository.create_stable_fact(
            session_id=owner, worldline="steins_gate", identity_mode="self", display_text="常驻", semantic_json={}
        )
    )["fact_id"]
    recalled = (
        await repository.create_stable_fact(
            session_id=owner, worldline="steins_gate", identity_mode="self", display_text="查到的认知", semantic_json={}
        )
    )["fact_id"]
    supplement = fact["fact_id"]
    exp_id = exp["experience_id"]
    scope = (owner, "steins_gate", "self")

    compiled = CompiledPrompt(
        "system",
        resident_fact_ids=(resident,),
        supplement_fact_ids=(resident, supplement, supplement),
        experience_ids=(exp_id, exp_id),
    )
    actual = await events.referenced_items_for_turn(scope, compiled, (resident, supplement, recalled, recalled))
    assert [(i["kind"], i["id"], i["via"]) for i in actual] == [
        ("fact", supplement, "supplement"),
        ("experience", exp_id, "episodic"),
        ("fact", recalled, "recall"),
    ]

    many = [
        await repository.create_stable_fact(
            session_id=owner, worldline="steins_gate", identity_mode="self", display_text=f"fact{i}", semantic_json={}
        )
        for i in range(35)
    ]
    capped = await events.referenced_items_for_turn(
        scope, CompiledPrompt("system", supplement_fact_ids=tuple(f["fact_id"] for f in many)), (recalled,)
    )
    assert [i["id"] for i in capped] == [f["fact_id"] for f in many[:32]]
    assert await events.referenced_items_for_turn(scope, CompiledPrompt("system"), ()) == []
