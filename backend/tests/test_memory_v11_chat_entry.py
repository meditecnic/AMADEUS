"""Public black-box integration tests for the v11 chat memory entry path.

Covers:
- chat turn enqueues a v11 ingest job and persists fact via worker
- resident facts are injected into subsequent turn prompts (scope isolated)
- unavailable/broken embedding adapter falls back cleanly to lexical recall without breaking chat
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from app.services.turn_pipeline.processor import processor_loop
from app.db import init_db, reset_initialization_cache, validate_schema
from app.routers import chat_ws
from app.services import chat_sessions
from app.services.conversations import conversation_service
from app.services.memory import EmbeddingAdapter, memory_service
from app.services.memory_v11 import jobs, recall, repository
from app.services.provider_runtime import deepseek_service
from foreground_gates import create_selected
from app.services.turn_pipeline.session_state import SessionState

SG = "steins_gate"


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    yield tmp_path
    reset_initialization_cache()


def _install_fake_chat_provider(monkeypatch, capture: list[dict]):
    async def fake_stream(
        active_history=None,
        memory_summary="",
        api_key=None,
        system_prompt=None,
        tools=None,
        **kwargs,
    ):
        capture.append({"system_prompt": system_prompt or "", "history": active_history, "tools": tools})
        yield {"content": "[EMO:neutral] なるほど、覚えておくわ。", "tool_calls": None}

    async def fake_translate(text, api_key=None, model=None):
        return "原来如此，我记住了。"

    def fake_title(*args, **kwargs):
        async def _noop():
            return None

        return asyncio.get_running_loop().create_task(_noop())

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(fake_stream))
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", staticmethod(fake_translate))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", staticmethod(fake_title))


async def _run_turn(session: SessionState, user_text: str) -> list[dict]:
    session.append_message({"role": "user", "content": user_text, "id": None})
    queue: asyncio.Queue = asyncio.Queue()
    await processor_loop(session, user_text, queue, session.current_epoch)
    if session.background_tasks:
        await asyncio.wait_for(asyncio.gather(*list(session.background_tasks), return_exceptions=True), 5)
    events = []
    while not queue.empty():
        events.append(queue.get_nowait()[1])
    return events


async def _new_session(owner: str, *, identity_mode: str = "self") -> SessionState:
    session = SessionState(owner)
    session.worldline = SG
    session.identity_mode = identity_mode
    session.enable_tts = False
    session.api_key = "test-key"
    selected = await create_selected(
        owner, SG, provider_id="deepseek", model_id="deepseek-v4-flash", identity_mode=identity_mode
    )
    session.conversation_id = str(selected["id"])
    return session


@pytest.mark.asyncio
async def test_chat_turn_enqueues_v11_job_and_next_turn_receives_resident_fact(isolated_store, monkeypatch):
    owner = f"entry-{uuid4().hex[:8]}"
    capture: list[dict] = []
    _install_fake_chat_provider(monkeypatch, capture)

    class OfflineDeterministicEmbedder(EmbeddingAdapter):
        def __init__(self) -> None:
            super().__init__(model_name="test-deterministic-768", dimensions=768)

        async def encode_passage(self, text: str) -> list[float]:
            return [1.0] + [0.0] * 767

        async def encode_query(self, text: str) -> list[float]:
            return [1.0] + [0.0] * 767

    monkeypatch.setattr(memory_service, "embedder", OfflineDeterministicEmbedder())
    session = await _new_session(owner)
    chat_sessions.sessions[owner] = session
    try:
        events = await _run_turn(session, "我最喜欢喝大吉岭红茶")
        assert any(e.get("type") == "status" and e.get("state") == "done" for e in events)
        assert not any(e.get("type") == "error" for e in events)

        async def fake_extract(**_kwargs):
            return {
                "observations": [
                    {
                        "observation_ref": "o1",
                        "display_text": "用户最喜欢喝大吉岭红茶",
                        "semantic": {"subject": "user", "relation": "likes", "object": "大吉岭红茶"},
                        "evidence_kind": "direct_user",
                        "memory_class": "stable_candidate",
                        "confidence": 0.95,
                    }
                ],
                "operations": [
                    {
                        "op": "CREATE",
                        "observation_ref": "o1",
                        "target_fact_id": None,
                        "expected_version": None,
                        "fact_text": "用户最喜欢喝大吉岭红茶",
                        "reason_code": "direct_durable_statement",
                    }
                ],
            }

        processed = await jobs.process_due_jobs_once(lease_owner="entry-w", memory_completion=fake_extract)
        assert len(processed) == 1 and processed[0]["state"] == "completed"

        events2 = await _run_turn(session, "今天喝点什么好？")
        assert any(e.get("type") == "status" and e.get("state") == "done" for e in events2)
        assert "大吉岭红茶" in capture[-1]["system_prompt"]
    finally:
        chat_sessions.sessions.pop(owner, None)


@pytest.mark.asyncio
async def test_broken_embedder_keeps_chat_and_degraded_lexical_recall_alive(isolated_store, monkeypatch):
    owner = f"entry-deg-{uuid4().hex[:8]}"
    await repository.create_stable_fact(
        session_id=owner,
        worldline=SG,
        identity_mode="self",
        display_text="用户喜欢手冲咖啡",
        semantic_json={"subject": "user", "relation": "likes", "object": "手冲咖啡"},
    )

    class BrokenEmbedder(EmbeddingAdapter):
        async def encode_query(self, text: str) -> list[float]:
            raise RuntimeError("synthetic missing ONNX weights")

        async def encode_passage(self, text: str) -> list[float]:
            raise RuntimeError("synthetic missing ONNX weights")

    monkeypatch.setattr(memory_service, "embedder", BrokenEmbedder())
    assert (await validate_schema())["ok"] is True

    result = await recall.recall_stable_facts(
        scope=recall.MemoryScope(session_id=owner, worldline=SG, identity_mode="self"),
        request=recall.RecallRequest(needs=("用户喜欢咖啡",)),
    )
    assert result.status == "degraded"
    assert "手冲咖啡" in result.block

    capture: list[dict] = []
    _install_fake_chat_provider(monkeypatch, capture)
    session = await _new_session(owner)
    chat_sessions.sessions[owner] = session
    try:
        events = await _run_turn(session, "我平时喜欢喝咖啡吗？")
        assert any(e.get("type") == "status" and e.get("state") == "done" for e in events)
        assert not any(e.get("type") == "error" for e in events)
        assert len(capture) == 1
    finally:
        chat_sessions.sessions.pop(owner, None)
