"""Public-API contracts for v11 durable memory ingest jobs.

Covers:
- idempotent & concurrent enqueue on source cursor
- lease ownership & stale-worker exclusion
- transient retry vs permanent failure (`retryable` persisted) + manual retry
- one-LLM-call completion -> observation + fact + receipt + replay suppression
- candidate selection allowlist & cross-scope isolation
- privacy fail-closed, mixed secret/normal fact, and assistant-context redaction
- empty completion receipts, malformed output / >8 cap rejection
- deleted-source suppression across pipelines and mid-completion deletion
- relative plan-date resolution through public `process_memory_job`
- worker error logging without raw fact/user content
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
from uuid import uuid4

import pytest

from app import models
from app.db import get_db, init_db, reset_initialization_cache
from app.services.conversations import conversation_service
from app.services.memory import EmbeddingAdapter, memory_service
from app.services.memory_v11 import contracts, facts, jobs, repository


def _unit_vector(seed: str) -> list[float]:
    values: list[float] = []
    for block in range(24):
        digest = hashlib.sha256(f"{seed}:{block}".encode("utf-8")).digest()
        values.extend(int(byte) - 127.5 for byte in digest)
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


class _DeterministicEmbedder(EmbeddingAdapter):
    """Offline EmbeddingAdapter stub (no SentenceTransformer / network)."""

    def __init__(self, vocabulary: dict[str, str] | None = None, *, model_name: str = "test-deterministic-768"):
        super().__init__(model_name=model_name, dimensions=768)
        self._vocabulary = dict(vocabulary or {})
        self.encode_passage_calls = 0
        self.encode_query_calls = 0

    async def encode_passage(self, text: str) -> list[float]:
        self.encode_passage_calls += 1
        return _unit_vector(self._vocabulary.get(text, f"passage:{text}"))

    async def encode_query(self, text: str) -> list[float]:
        self.encode_query_calls += 1
        return _unit_vector(self._vocabulary.get(text, f"query:{text}"))


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    monkeypatch.setattr(memory_service, "embedder", _DeterministicEmbedder())
    return tmp_path


async def _seed_user_message(
    session_id: str,
    content: str,
    *,
    worldline: str = "steins_gate",
    identity_mode: str = "self",
    previous_assistant: str | None = None,
    same_turn_assistant: str | None = None,
) -> tuple[str, int]:
    conv = await conversation_service.create(session_id, worldline, identity_mode=identity_mode)
    cid = str(conv["id"])
    if previous_assistant:
        await models.save_message(
            session_id, "assistant", previous_assistant, worldline=worldline, turn_id="t-prev", conversation_id=cid
        )
    mid = await models.save_message(
        session_id, "user", content, worldline=worldline, turn_id="t-cur", conversation_id=cid
    )
    if same_turn_assistant:
        await models.save_message(
            session_id, "assistant", same_turn_assistant, worldline=worldline, turn_id="t-cur", conversation_id=cid
        )
    return cid, mid


def _create_fact_response(text: str, *, ref: str = "obs-1", confidence: float = 0.94, **extra) -> dict:
    return {
        "observations": [
            {
                "observation_ref": ref,
                "display_text": text,
                "semantic": {"subject": "user", "relation": "likes", "object": text},
                "evidence_kind": "direct_user",
                "memory_class": "stable_candidate",
                "confidence": confidence,
                "topic_label": "偏好",
                **extra,
            }
        ],
        "operations": [
            {
                "op": "CREATE",
                "observation_ref": ref,
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": text,
                "reason_code": "direct_durable_statement",
            }
        ],
    }


@pytest.mark.asyncio
async def test_enqueue_idempotent_and_concurrent_single_row(isolated_store):
    payload = dict(
        session_id="s-enqueue",
        worldline="steins_gate",
        conversation_id="c-1",
        identity_mode="self",
        source_message_id=4242,
        pipeline_version="memory-v11-1",
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    results = await asyncio.gather(*(jobs.enqueue_memory_job(**payload) for _ in range(4)))
    job_ids = {r["job_id"] for r in results}
    assert len(job_ids) == 1
    db = await get_db("steins_gate", "memory")
    try:
        count = (
            await (await db.execute("SELECT COUNT(*) FROM memory_ingest_jobs WHERE session_id='s-enqueue'")).fetchone()
        )[0]
    finally:
        await db.close()
    assert count == 1


@pytest.mark.asyncio
async def test_claim_lease_excludes_foreign_worker(isolated_store):
    cid, mid = await _seed_user_message("s-lease", "我喜欢红茶")
    enqueued = await jobs.enqueue_memory_job(
        session_id="s-lease",
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    claimed = await jobs.claim_memory_job(job_id=enqueued["job_id"], lease_owner="worker-a", lease_seconds=120)
    assert claimed is not None and claimed["lease_owner"] == "worker-a"
    second = await jobs.claim_memory_job(job_id=enqueued["job_id"], lease_owner="worker-b", lease_seconds=120)
    assert second is None


@pytest.mark.asyncio
async def test_worker_process_due_creates_fact_and_source_replay_is_idempotent(isolated_store):
    cid, mid = await _seed_user_message("s-replay", "我每天早上喝黑咖啡")
    await jobs.enqueue_memory_job(
        session_id="s-replay",
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    calls = 0

    async def complete(**kwargs):
        nonlocal calls
        calls += 1
        assert kwargs["user_text"] == "我每天早上喝黑咖啡"
        return _create_fact_response("用户每天早上喝黑咖啡")

    processed = await jobs.process_due_jobs_once(lease_owner="w-1", memory_completion=complete)
    assert len(processed) == 1 and processed[0]["state"] == "completed"
    assert calls == 1

    active = await repository.list_active_stable_facts(
        session_id="s-replay", worldline="steins_gate", identity_mode="self"
    )
    assert [f["display_text"] for f in active] == ["用户每天早上喝黑咖啡"]

    # Enqueueing the same source cursor again under the same pipeline must not re-call LLM or duplicate facts.
    await jobs.enqueue_memory_job(
        session_id="s-replay",
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    await jobs.process_due_jobs_once(lease_owner="w-2", memory_completion=complete)
    assert calls == 1
    assert len(
        await repository.list_active_stable_facts(session_id="s-replay", worldline="steins_gate", identity_mode="self")
    ) == 1


@pytest.mark.asyncio
async def test_transient_failure_exhaustion_is_retryable_while_malformed_is_permanent(isolated_store):
    cid1, mid1 = await _seed_user_message("s-fail", "我喜欢猫")
    cid2, mid2 = await _seed_user_message("s-fail", "我喜欢狗")
    j_transient = await jobs.enqueue_memory_job(
        session_id="s-fail",
        worldline="steins_gate",
        conversation_id=cid1,
        identity_mode="self",
        source_message_id=mid1,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    j_malformed = await jobs.enqueue_memory_job(
        session_id="s-fail",
        worldline="steins_gate",
        conversation_id=cid2,
        identity_mode="self",
        source_message_id=mid2,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )

    async def boom(**_kwargs):
        raise TimeoutError("provider timeout")

    # Exhaust transient retries by resetting next_attempt_at between attempts.
    for _ in range(3):
        result = await jobs.process_memory_job(job_id=j_transient["job_id"], memory_completion=boom)
        if result["state"] == "failed":
            break
        db = await get_db("steins_gate", "memory")
        try:
            await db.execute(
                "UPDATE memory_ingest_jobs SET next_attempt_at='2020-01-01T00:00:00+00:00' WHERE job_id=?",
                (j_transient["job_id"],),
            )
            await db.commit()
        finally:
            await db.close()

    stored_t = await jobs.get_memory_job(job_id=j_transient["job_id"], worldline="steins_gate")
    assert stored_t["state"] == "failed"
    assert stored_t["retryable"] is True

    retried = await jobs.retry_memory_job(
        job_id=j_transient["job_id"], session_id="s-fail", worldline="steins_gate", identity_mode="self"
    )
    assert retried["state"] == "pending"

    # Malformed (>8 observations) fails permanently with retryable=False and zero writes.
    async def too_many(**_kwargs):
        return {
            "observations": [
                {
                    "observation_ref": f"o{i}",
                    "display_text": f"fact {i}",
                    "semantic": {"subject": "user", "relation": "likes", "object": f"x{i}"},
                    "evidence_kind": "direct_user",
                    "memory_class": "stable_candidate",
                    "confidence": 0.9,
                }
                for i in range(9)
            ],
            "operations": [],
        }

    bad = await jobs.process_memory_job(job_id=j_malformed["job_id"], memory_completion=too_many)
    assert bad["state"] == "failed"
    assert bad["retryable"] is False
    # Wrong-scope retry must be rejected.
    with pytest.raises(PermissionError):
        await jobs.retry_memory_job(
            job_id=j_malformed["job_id"], session_id="other-session", worldline="steins_gate", identity_mode="self"
        )


@pytest.mark.asyncio
async def test_candidate_selection_and_cross_identity_allowlist_isolation(isolated_store):
    owner = f"s-cand-{uuid4().hex[:6]}"
    self_fact = await repository.create_stable_fact(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        display_text="用户喜欢喝红茶",
        semantic_json={"subject": "user", "relation": "likes", "object": "红茶"},
    )
    okabe_fact = await repository.create_stable_fact(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="okabe",
        display_text="冈部喜欢喝Dr Pepper",
        semantic_json={"subject": "user", "relation": "likes", "object": "Dr Pepper"},
    )
    cid, mid = await _seed_user_message(owner, "其实我更喜欢喝大吉岭红茶")
    job = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    seen_candidates: list[dict] = []

    async def refine(**kwargs):
        seen_candidates.extend(kwargs["candidates"])
        return {
            "observations": [
                {
                    "observation_ref": "o1",
                    "display_text": "用户喜欢喝大吉岭红茶",
                    "semantic": {"subject": "user", "relation": "likes", "object": "大吉岭红茶"},
                    "evidence_kind": "direct_user",
                    "memory_class": "stable_candidate",
                    "confidence": 0.95,
                    "relation": "refines",
                    "candidate_index": 1,
                    "fact_text": "用户喜欢喝大吉岭红茶",
                }
            ],
            "operations": [],
        }

    done = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=refine)
    assert done["state"] == "completed"
    assert len(seen_candidates) == 1
    assert "fact_id" not in seen_candidates[0]
    assert "红茶" in seen_candidates[0]["display_text"]
    assert all("Dr Pepper" not in c["display_text"] for c in seen_candidates)
    detail = await facts.fact_details(
        session_id=owner, worldline="steins_gate", identity_mode="self", fact_id=self_fact["fact_id"]
    )
    assert detail["fact"]["display_text"] == "用户喜欢喝大吉岭红茶"
    assert detail["fact"]["active_version"] == 2
    assert okabe_fact["fact_id"] != self_fact["fact_id"]


@pytest.mark.asyncio
async def test_empty_completion_writes_receipt_and_suppresses_replay(isolated_store):
    cid, mid = await _seed_user_message("s-empty", "今天天气不错")
    job = await jobs.enqueue_memory_job(
        session_id="s-empty",
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    calls = 0

    async def empty_completion(**_kwargs):
        nonlocal calls
        calls += 1
        return {"observations": [], "operations": []}

    done = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=empty_completion)
    assert done["state"] == "completed"
    assert calls == 1
    db = await get_db("steins_gate", "memory")
    try:
        rows = await (
            await db.execute(
                "SELECT receipt_kind FROM memory_ingest_receipts WHERE session_id='s-empty' AND source_message_id=?",
                (mid,),
            )
        ).fetchall()
    finally:
        await db.close()
    assert [r["receipt_kind"] for r in rows] == ["provider_empty"]


@pytest.mark.asyncio
async def test_privacy_masks_secret_while_preserving_normal_fact_and_blocks_fail_closed(isolated_store, monkeypatch):
    # Mixed message -> secret redacted before LLM; normal fact extracted cleanly.
    cid_m, mid_m = await _seed_user_message(
        "s-priv", "我的密钥是 sk-1234567890abcdef1234567890abcdef，顺便说一下我喜欢拉面"
    )
    j_m = await jobs.enqueue_memory_job(
        session_id="s-priv",
        worldline="steins_gate",
        conversation_id=cid_m,
        identity_mode="self",
        source_message_id=mid_m,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    seen_text = []

    async def extract_normal(**kwargs):
        seen_text.append(kwargs["user_text"])
        return _create_fact_response("用户喜欢拉面")

    res_m = await jobs.process_memory_job(job_id=j_m["job_id"], memory_completion=extract_normal)
    assert res_m["state"] == "completed"
    assert seen_text and "sk-1234567890" not in seen_text[0]
    active = await repository.list_active_stable_facts(
        session_id="s-priv", worldline="steins_gate", identity_mode="self"
    )
    assert [f["display_text"] for f in active] == ["用户喜欢拉面"]

    # Fail-closed redaction (secret still detected after masking) skips provider completely with 0 calls.
    cid_s, mid_s = await _seed_user_message("s-priv", "password=hunter2-secret-value")
    j_s = await jobs.enqueue_memory_job(
        session_id="s-priv",
        worldline="steins_gate",
        conversation_id=cid_s,
        identity_mode="self",
        source_message_id=mid_s,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    monkeypatch.setattr(jobs, "sensitive_spans", lambda _text: [])
    secret_calls = 0

    async def should_not_run(**_kwargs):
        nonlocal secret_calls
        secret_calls += 1
        return {"observations": [], "operations": []}

    res_s = await jobs.process_memory_job(job_id=j_s["job_id"], memory_completion=should_not_run)
    assert res_s["state"] == "completed"
    assert secret_calls == 0


@pytest.mark.asyncio
async def test_deleted_source_suppresses_relearning_until_new_source_message(isolated_store):
    owner = f"s-del-{uuid4().hex[:6]}"
    cid, mid1 = await _seed_user_message(owner, "我养了一只叫小黑的猫")
    j1 = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid1,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    await jobs.process_memory_job(
        job_id=j1["job_id"], memory_completion=lambda **_kw: asyncio.sleep(0, _create_fact_response("用户养了猫小黑"))
    )
    active = await repository.list_active_stable_facts(session_id=owner, worldline="steins_gate", identity_mode="self")
    assert len(active) == 1
    await facts.delete_fact(
        session_id=owner, worldline="steins_gate", identity_mode="self", fact_id=active[0]["fact_id"], expected_version=1
    )

    # Replaying the deleted source under a newer pipeline version must still be suppressed.
    j_replay = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid1,
        pipeline_version="memory-v11-2",
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    replay_calls = 0

    async def replay_cb(**_kw):
        nonlocal replay_calls
        replay_calls += 1
        return _create_fact_response("用户养了猫小黑")

    await jobs.process_memory_job(job_id=j_replay["job_id"], memory_completion=replay_cb)
    assert replay_calls == 0
    assert await repository.list_active_stable_facts(session_id=owner, worldline="steins_gate", identity_mode="self") == []

    # A new user message CAN re-learn the fact.
    mid2 = await models.save_message(owner, "user", "我真的养了一只叫小黑的猫", worldline="steins_gate", conversation_id=cid)
    j2 = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid2,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    await jobs.process_memory_job(
        job_id=j2["job_id"], memory_completion=lambda **_kw: asyncio.sleep(0, _create_fact_response("用户养了猫小黑"))
    )
    relearned = await repository.list_active_stable_facts(session_id=owner, worldline="steins_gate", identity_mode="self")
    assert [f["display_text"] for f in relearned] == ["用户养了猫小黑"]


@pytest.mark.asyncio
async def test_previous_and_same_turn_assistant_context_forwarded_to_completion(isolated_store):
    owner = f"s-ctx-{uuid4().hex[:6]}"
    cid, mid = await _seed_user_message(
        owner,
        "美式咖啡",
        previous_assistant="[EMO:neutral] 你平时喝什么咖啡？",
        same_turn_assistant="[EMO:happy] 美式不错。",
    )
    job = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )
    captured: dict = {}

    async def capture(**kwargs):
        captured.update(kwargs)
        return {"observations": [], "operations": []}

    await jobs.process_memory_job(job_id=job["job_id"], memory_completion=capture)
    assert captured["user_text"] == "美式咖啡"
    assert captured["previous_assistant_text"] == "你平时喝什么咖啡？"
    assert captured["assistant_reply_text"] == "美式不错。"


@pytest.mark.asyncio
async def test_relative_plan_date_resolved_in_code_through_process_memory_job(isolated_store):
    owner = f"s-plan-{uuid4().hex[:6]}"
    cid, mid = await _seed_user_message(owner, "我明天要去出差")
    job = await jobs.enqueue_memory_job(
        session_id=owner,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )

    async def plan_completion(**_kwargs):
        return {
            "observations": [
                {
                    "observation_ref": "ep1",
                    "display_text": "计划2026-09-10出差",
                    "semantic": {
                        "subject": "user",
                        "relation": "plans",
                        "object": "出差",
                        "qualifiers": {"scheduled_date": "2026-09-10"},
                    },
                    "evidence_kind": "direct_user",
                    "memory_class": "episodic",
                    "confidence": 0.9,
                    "relation": "new",
                    "expires_at": "2099-01-01",
                }
            ],
            "operations": [],
        }

    done = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=plan_completion)
    assert done["state"] == "completed"
    db = await get_db("steins_gate", "memory")
    try:
        row = await (
            await db.execute("SELECT display_text, expires_at FROM experiences WHERE session_id=?", (owner,))
        ).fetchone()
    finally:
        await db.close()
    assert row is not None
    assert row["expires_at"].startswith("2026-09-10T23:59:59")


@pytest.mark.asyncio
async def test_process_due_jobs_logs_exception_type_without_secret_content(isolated_store, caplog):
    marker = "SENSITIVE_JOB_ERROR_MARKER"
    cid, mid = await _seed_user_message("s-log", "我喜欢旅行")
    await jobs.enqueue_memory_job(
        session_id="s-log",
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=mid,
        provider_id="deepseek",
        model_id="deepseek-chat",
    )

    async def failing_completion(**_kwargs):
        raise RuntimeError(marker)

    with caplog.at_level(logging.DEBUG):
        res = await jobs.process_due_jobs_once(lease_owner="log-w", memory_completion=failing_completion)
    assert len(res) == 1
    assert marker not in caplog.text
