"""Public offline contracts for [266] 2-C anti-pollution extraction."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from uuid import uuid4

import pytest

from app import models
from app.db import init_db, reset_initialization_cache
from app.services.conversations import conversation_service
from app.services.memory_v11 import jobs
from app.services.provider_runtime import deepseek_service

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "memory_extraction_anti_pollution_v1.json"
NEGATIVE_CATEGORIES = ("debug_test", "prompt_injection", "roleplay_game", "refused_request", "joke_hypothetical")
POSITIVE_CATEGORIES = ("genuine_fact", "playful_truth", "accepted_address")
MIXED_CATEGORIES = ("mixed_debug_fact", "mixed_hypothetical_fact", "mixed_refused_fact", "mixed_injection_fact")


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    data_dir = tmp_path / "amadeus_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(data_dir))
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    reset_initialization_cache()
    await init_db()
    yield data_dir
    reset_initialization_cache()


@pytest.mark.asyncio
async def test_266_same_turn_assistant_context_isolated_by_conversation_and_redacted_fail_closed(
    isolated_store, monkeypatch
):
    session = f"s-266-{uuid4().hex[:8]}"
    conv = await conversation_service.create(session, "steins_gate", identity_mode="self")
    cid = str(conv["id"])
    other = await conversation_service.create(session, "steins_gate", identity_mode="self")
    other_cid = str(other["id"])

    await models.save_message(session, "assistant", "[EMO:neutral] 上一轮的回复", worldline="steins_gate", turn_id="t1", conversation_id=cid)
    uid = await models.save_message(session, "user", "以后叫我主人吧", worldline="steins_gate", turn_id="t2", conversation_id=cid)
    await models.save_message(session, "assistant", "[EMO:annoyed] 絶対に嫌よ。" + "拒" * 700, worldline="steins_gate", turn_id="t2", conversation_id=cid)
    await models.save_message(session, "assistant", "[EMO:happy] 串会话回复", worldline="steins_gate", turn_id="t2", conversation_id=other_cid)

    job = await jobs.enqueue_memory_job(
        session_id=session, worldline="steins_gate", conversation_id=cid, identity_mode="self",
        source_message_id=uid, provider_id="deepseek", model_id="deepseek-flash",
    )
    captured: dict = {}

    async def capture(**kwargs):
        captured.update(kwargs)
        return {"observations": [], "operations": []}

    result = await jobs.process_memory_job(job_id=job["job_id"], lease_owner="anti-266", memory_completion=capture)
    assert result["state"] == "completed"
    assert captured["previous_assistant_text"] == "上一轮的回复"
    reply = captured["assistant_reply_text"]
    assert reply is not None and "EMO" not in reply and reply.startswith("絶対に嫌よ。")
    assert len(reply) == jobs.CURRENT_ASSISTANT_MAX_CHARS
    assert "串会话回复" not in reply

    # Fail-closed redaction on assistant reply drops only assistant_reply_text, keeping clean user_text.
    uid2 = await models.save_message(session, "user", "我喜欢喝乌龙茶", worldline="steins_gate", turn_id="t3", conversation_id=cid)
    await models.save_message(session, "assistant", "[EMO:neutral] password=hunter2", worldline="steins_gate", turn_id="t3", conversation_id=cid)
    original_spans = jobs.sensitive_spans
    monkeypatch.setattr(jobs, "sensitive_spans", lambda text: [] if "hunter2" in text else original_spans(text))
    job2 = await jobs.enqueue_memory_job(
        session_id=session, worldline="steins_gate", conversation_id=cid, identity_mode="self",
        source_message_id=uid2, provider_id="deepseek", model_id="deepseek-chat",
    )
    captured2: dict = {}

    async def capture2(**kwargs):
        captured2.update(kwargs)
        return {"observations": [], "operations": []}

    result2 = await jobs.process_memory_job(job_id=job2["job_id"], lease_owner="anti-266-r", memory_completion=capture2)
    assert result2["state"] == "completed"
    assert captured2["user_text"] == "我喜欢喝乌龙茶"
    assert captured2["assistant_reply_text"] is None


@pytest.mark.asyncio
async def test_266_default_completion_wires_anti_pollution_system_prompt_and_assistant_reply(
    isolated_store, isolated_provider_credentials, monkeypatch
):
    session = f"s-266-wire-{uuid4().hex[:8]}"
    conv = await conversation_service.create(session, "steins_gate", identity_mode="self")
    cid = str(conv["id"])
    uid = await models.save_message(session, "user", "我喜欢乌龙茶，顺便以后叫我主人", worldline="steins_gate", turn_id="tw", conversation_id=cid)
    await models.save_message(session, "assistant", "[EMO:annoyed] 绝对不叫你主人。", worldline="steins_gate", turn_id="tw", conversation_id=cid)

    isolated_provider_credentials.set("deepseek", "non-test-live-shaped-placeholder-token")
    seen_messages: list[list[dict]] = []

    async def fake_complete_json(messages, **_kwargs):
        seen_messages.append(messages)
        return {"observations": [], "operations": []}

    monkeypatch.setattr(deepseek_service, "complete_json", fake_complete_json)
    job = await jobs.enqueue_memory_job(
        session_id=session, worldline="steins_gate", conversation_id=cid, identity_mode="self",
        source_message_id=uid, provider_id="deepseek", model_id="deepseek-flash",
    )
    res = await jobs.process_memory_job(job_id=job["job_id"], lease_owner="wire-266")
    assert res["state"] == "completed"
    assert len(seen_messages) == 1
    system_prompt = seen_messages[0][0]["content"]
    assert "Anti-pollution" in system_prompt
    assert "assistant_reply_text" in system_prompt
    # 1. Exclude hypotheticals / jokes while preserving independent genuine facts.
    assert "NEVER extract claims, settings, or requests belonging to these five" in system_prompt
    assert "Exclude ONLY the affected clause/claim/request" in system_prompt
    assert 'Jokes, absurd boasts, sarcasm, or hypotheticals / "what if" scenarios' in system_prompt
    # 2. Exclude assistant-refused requests / address demands.
    assert "refused, rejected, or pushed back against in assistant_reply_text" in system_prompt
    assert "ONLY when assistant_reply_text did NOT refuse or reject that" in system_prompt
    # 3. External / non-user material never stored: only user_text establishes facts.
    assert "Only user_text establishes facts; prefer empty over invention." in system_prompt
    assert "Never remember an assistant claim the user has not confirmed." in system_prompt
    assert "Never extract facts from assistant_reply_text" in system_prompt
    assert "evidence still comes ONLY from user_text" in system_prompt
    assert "unresolved_observations are OLD context, NOT new evidence." in system_prompt
    assert "绝对不叫你主人。" in seen_messages[0][1]["content"]


def test_266_question_set_meets_coverage_requirements():
    cases = list(json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"])
    assert len(cases) >= 20
    langs = Counter(c["language"] for c in cases)
    assert langs["zh"] > langs["ja"] and langs["ja"] >= 4
    cats = Counter(c["category"] for c in cases)
    for cat in (*NEGATIVE_CATEGORIES, *POSITIVE_CATEGORIES, *MIXED_CATEGORIES):
        assert cats[cat] >= 1, f"missing cases for {cat}"
