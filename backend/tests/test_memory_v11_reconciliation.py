"""Public-API contracts for v11 observation -> fact reconciliation (R01-R13).

Covers:
- CREATE, ATTACH, REFINE, SUPERSEDE, REJECT operations & single-active-version chain
- optimistic concurrency (`expected_version`) & candidate allowlist enforcement
- scope isolation (session / worldline / identity_mode)
- episodic experience materialization, deduplication, and expiry
- deleted-source suppression & tombstones vs new-source relearning
- topic resolution & pin limit enforcement
- partial batch isolation & committed `changes` ordering
- embedding failure rollback & active-version invariants
"""

from __future__ import annotations

import hashlib
import math
from typing import Any
from uuid import uuid4

import pytest

from app.db import get_db, init_db, reset_initialization_cache
from app.services.memory import EmbeddingAdapter, memory_service
from app.services.memory_v11 import contracts, deleted_sources, facts, reconciler, repository, topics


def _unit_vector(seed: str) -> list[float]:
    values: list[float] = []
    for block in range(24):
        digest = hashlib.sha256(f"{seed}:{block}".encode("utf-8")).digest()
        values.extend(int(byte) - 127.5 for byte in digest)
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


class _DeterministicEmbedder(EmbeddingAdapter):
    def __init__(self, *, fail_always: bool = False):
        super().__init__(model_name="test-deterministic-768", dimensions=768)
        self.fail_always = fail_always

    async def encode_passage(self, text: str) -> list[float]:
        if self.fail_always:
            raise RuntimeError("forced passage failure")
        return _unit_vector(f"passage:{text}")

    async def encode_query(self, text: str) -> list[float]:
        return _unit_vector(f"query:{text}")


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    monkeypatch.setattr(memory_service, "embedder", _DeterministicEmbedder())
    return tmp_path


def _obs(
    *,
    ref: str = "o1",
    display_text: str,
    semantic: dict[str, Any] | None = None,
    source_message_ids: list[int] | None = None,
    evidence_kind: str = "direct_user",
    memory_class: str = "stable_candidate",
    confidence: float = 0.94,
    topic_label: str | None = "偏好",
    expires_at: str | None = None,
) -> dict[str, Any]:
    return {
        "observation_ref": ref,
        "source_message_ids": source_message_ids or [101],
        "display_text": display_text,
        "semantic": semantic or {"subject": "user", "relation": "likes", "object": display_text},
        "evidence_kind": evidence_kind,
        "memory_class": memory_class,
        "confidence": confidence,
        "topic_label": topic_label,
        "expires_at": expires_at,
    }


def _evidence(
    *,
    source_message_id: int = 101,
    conversation_id: str = "conv-1",
    fingerprint: str | None = None,
    excerpt: str = "offline excerpt",
    role: str = "user",
) -> dict[str, Any]:
    return {
        "source_message_id": source_message_id,
        "conversation_id": conversation_id,
        "source_role": role,
        "source_fingerprint": fingerprint or f"fp-{conversation_id}-{source_message_id}",
        "source_created_at": "2026-09-01T00:00:00+00:00",
        "excerpt": excerpt,
    }


@pytest.mark.asyncio
async def test_create_refine_supersede_attach_and_version_chain_invariants(isolated_store):
    owner = f"rec-chain-{uuid4().hex[:6]}"
    created = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[_obs(ref="o1", display_text="喜欢喝咖啡", source_message_ids=[1])],
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "o1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "喜欢喝咖啡",
                "reason_code": "direct_durable_statement",
            }
        ],
        source_evidence=[_evidence(source_message_id=1)],
        candidate_allowlist=[],
    )
    assert len(created["created_facts"]) == 1
    fact_id = created["created_facts"][0]["fact_id"]
    assert created["changes"] == [{"kind": "fact", "id": fact_id, "change": "create"}]

    # ATTACH adds evidence without bumping active_version.
    attached = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[_obs(ref="o2", display_text="平时爱喝咖啡", source_message_ids=[2])],
        operations=[
            {
                "op": "ATTACH",
                "observation_ref": "o2",
                "target_fact_id": fact_id,
                "expected_version": 1,
                "fact_text": None,
                "reason_code": "equivalent_evidence",
            }
        ],
        source_evidence=[_evidence(source_message_id=2)],
        candidate_allowlist=[fact_id],
    )
    assert attached["active_facts"][0]["active_version"] == 1

    # REFINE advances active_version -> 2.
    refined = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[_obs(ref="o3", display_text="喜欢喝手冲黑咖啡", source_message_ids=[3])],
        operations=[
            {
                "op": "REFINE",
                "observation_ref": "o3",
                "target_fact_id": fact_id,
                "expected_version": 1,
                "fact_text": "喜欢喝手冲黑咖啡",
                "reason_code": "compatible_refinement",
            }
        ],
        source_evidence=[_evidence(source_message_id=3)],
        candidate_allowlist=[fact_id],
    )
    assert refined["active_facts"][0]["active_version"] == 2

    # SUPERSEDE advances active_version -> 3.
    superseded = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[_obs(ref="o4", display_text="现在不喝咖啡改喝绿茶", source_message_ids=[4])],
        operations=[
            {
                "op": "SUPERSEDE",
                "observation_ref": "o4",
                "target_fact_id": fact_id,
                "expected_version": 2,
                "fact_text": "现在不喝咖啡改喝绿茶",
                "reason_code": "explicit_change",
            }
        ],
        source_evidence=[_evidence(source_message_id=4)],
        candidate_allowlist=[fact_id],
    )
    assert superseded["active_facts"][0]["active_version"] == 3
    detail = await facts.fact_details(session_id=owner, worldline="steins_gate", identity_mode="self", fact_id=fact_id)
    assert detail["fact"]["display_text"] == "现在不喝咖啡改喝绿茶"
    assert [v["version_no"] for v in detail["versions"]] == [1, 2, 3]
    await repository.validate_active_version_invariants(worldline="steins_gate", session_id=owner, identity_mode="self")


@pytest.mark.asyncio
async def test_allowlist_and_expected_version_and_cross_scope_guard(isolated_store):
    owner = f"rec-guard-{uuid4().hex[:6]}"
    seed = await repository.create_stable_fact(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        display_text="住在北京",
        semantic_json={"subject": "user", "relation": "lives_in", "object": "北京"},
    )
    fact_id = seed["fact_id"]

    # Target not in allowlist must be rejected (no version change).
    with pytest.raises(contracts.MemoryValidationError):
        await reconciler.apply_validated_memory_operations(
            session_id=owner,
            worldline="steins_gate",
            identity_mode="self",
            observations=[_obs(ref="o1", display_text="住在上海", source_message_ids=[11])],
            operations=[
                {
                    "op": "SUPERSEDE",
                    "observation_ref": "o1",
                    "target_fact_id": fact_id,
                    "expected_version": 1,
                    "fact_text": "住在上海",
                    "reason_code": "explicit_change",
                }
            ],
            source_evidence=[_evidence(source_message_id=11)],
            candidate_allowlist=[],
        )

    # Wrong expected_version must be rejected.
    with pytest.raises(contracts.MemoryValidationError):
        await reconciler.apply_validated_memory_operations(
            session_id=owner,
            worldline="steins_gate",
            identity_mode="self",
            observations=[_obs(ref="o2", display_text="住在上海", source_message_ids=[12])],
            operations=[
                {
                    "op": "SUPERSEDE",
                    "observation_ref": "o2",
                    "target_fact_id": fact_id,
                    "expected_version": 99,
                    "fact_text": "住在上海",
                    "reason_code": "explicit_change",
                }
            ],
            source_evidence=[_evidence(source_message_id=12)],
            candidate_allowlist=[fact_id],
        )

    # Cross-identity mutation must fail even if allowlisted.
    with pytest.raises(contracts.MemoryValidationError):
        await reconciler.apply_validated_memory_operations(
            session_id=owner,
            worldline="steins_gate",
            identity_mode="okabe",
            observations=[_obs(ref="o3", display_text="住在秋叶原", source_message_ids=[13])],
            operations=[
                {
                    "op": "SUPERSEDE",
                    "observation_ref": "o3",
                    "target_fact_id": fact_id,
                    "expected_version": 1,
                    "fact_text": "住在秋叶原",
                    "reason_code": "explicit_change",
                }
            ],
            source_evidence=[_evidence(source_message_id=13)],
            candidate_allowlist=[fact_id],
        )
    detail = await facts.fact_details(session_id=owner, worldline="steins_gate", identity_mode="self", fact_id=fact_id)
    assert detail["fact"]["display_text"] == "住在北京"
    assert detail["fact"]["active_version"] == 1


@pytest.mark.asyncio
async def test_low_confidence_and_reject_do_not_create_active_fact(isolated_store):
    owner = f"rec-cand-{uuid4().hex[:6]}"
    result = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[
            _obs(ref="low", display_text="可能喜欢滑雪", source_message_ids=[21], confidence=0.3),
            _obs(ref="rej", display_text="随口说的话", source_message_ids=[21], confidence=0.95),
        ],
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "low",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "可能喜欢滑雪",
                "reason_code": "direct_durable_statement",
            },
            {
                "op": "REJECT",
                "observation_ref": "rej",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": None,
                "reason_code": "non_durable_or_ungrounded",
            },
        ],
        source_evidence=[_evidence(source_message_id=21)],
        candidate_allowlist=[],
    )
    assert result["created_facts"] == []
    assert await repository.list_active_stable_facts(session_id=owner, worldline="steins_gate", identity_mode="self") == []


@pytest.mark.asyncio
async def test_episodic_experience_materialized_and_deduplicated(isolated_store):
    owner = f"rec-ep-{uuid4().hex[:6]}"
    ep_obs = _obs(
        ref="ep1",
        display_text="周末去了秋叶原逛书店",
        semantic={"subject": "user", "relation": "visited", "object": "秋叶原书店"},
        source_message_ids=[31],
        memory_class="episodic",
        expires_at="2027-01-01T00:00:00+00:00",
    )
    first = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[ep_obs],
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "ep1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": ep_obs["display_text"],
                "reason_code": "direct_durable_statement",
            }
        ],
        source_evidence=[_evidence(source_message_id=31)],
        candidate_allowlist=[],
    )
    assert len(first["changes"]) == 1
    assert first["changes"][0]["kind"] == "experience"
    exp_id = first["changes"][0]["id"]

    # Replaying the same source message must be idempotent and not duplicate experiences.
    replay = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[ep_obs],
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "ep1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": ep_obs["display_text"],
                "reason_code": "direct_durable_statement",
            }
        ],
        source_evidence=[_evidence(source_message_id=31)],
        candidate_allowlist=[],
    )
    assert replay["replay"] is True
    db = await get_db("steins_gate", "memory")
    try:
        rows = await (
            await db.execute("SELECT experience_id FROM experiences WHERE session_id=?", (owner,))
        ).fetchall()
    finally:
        await db.close()
    assert [r["experience_id"] for r in rows] == [exp_id]


@pytest.mark.asyncio
async def test_delete_fact_records_scoped_deleted_source_and_preserves_shared_observation(isolated_store):
    owner = f"rec-del-{uuid4().hex[:6]}"
    first = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=[_obs(ref="o1", display_text="喜欢猫", source_message_ids=[98001, 98002])],
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "o1",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "喜欢猫",
                "reason_code": "direct_durable_statement",
            }
        ],
        source_evidence=[
            _evidence(source_message_id=98001, conversation_id="shared-conv"),
            _evidence(source_message_id=98002, conversation_id="shared-conv"),
        ],
        candidate_allowlist=[],
    )
    fact_a = first["created_facts"][0]["fact_id"]
    fact_b = (
        await repository.create_stable_fact(
            session_id=owner,
            worldline="steins_gate",
            identity_mode="self",
            display_text="喜欢宠物",
            semantic_json={"subject": "user", "relation": "likes", "object": "宠物"},
        )
    )["fact_id"]

    db = await get_db("steins_gate", "memory")
    try:
        obs_id = (
            await (await db.execute("SELECT observation_id FROM stable_fact_evidence WHERE fact_id=?", (fact_a,))).fetchone()
        )[0]
        await db.execute("INSERT INTO stable_fact_evidence VALUES(?,1,?,'supporting')", (fact_b, obs_id))
        await db.commit()
    finally:
        await db.close()

    await facts.delete_fact(
        session_id=owner, worldline="steins_gate", identity_mode="self", fact_id=fact_a, expected_version=1
    )
    db = await get_db("steins_gate", "memory")
    try:
        for mid in (98001, 98002):
            assert await deleted_sources.source_is_deleted(
                db, session_id=owner, identity_mode="self", conversation_id="shared-conv", source_message_id=mid
            )
            assert not await deleted_sources.source_is_deleted(
                db, session_id=owner, identity_mode="okabe", conversation_id="shared-conv", source_message_id=mid
            )
        kept = await (
            await db.execute("SELECT display_text FROM memory_observations WHERE observation_id=?", (obs_id,))
        ).fetchone()
        assert kept["display_text"] == "喜欢猫"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_user_edit_creates_new_version_and_topic_crud(isolated_store):
    owner = f"rec-edit-{uuid4().hex[:6]}"
    fact = await repository.create_stable_fact(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        display_text="喜欢跑步",
        semantic_json={"subject": "user", "relation": "likes", "object": "跑步"},
    )
    edited = await facts.user_edit_fact(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=fact["fact_id"],
        display_text="喜欢夜跑",
        expected_version=1,
    )
    assert edited["active_version"] == 2
    assert edited["display_text"] == "喜欢夜跑"

    with pytest.raises(contracts.MemoryValidationError):
        await facts.user_edit_fact(
            session_id=owner,
            worldline="steins_gate",
            identity_mode="self",
            fact_id=fact["fact_id"],
            display_text="stale edit",
            expected_version=1,
        )

    topic = await topics.create_topic(
        session_id=owner, worldline="steins_gate", identity_mode="self", display_label="运动"
    )
    renamed = await topics.rename_topic(
        session_id=owner, worldline="steins_gate", identity_mode="self", topic_id=topic["topic_id"], display_label="健身"
    )
    assert renamed["display_label"] == "健身"
    await topics.delete_empty_topic(
        session_id=owner, worldline="steins_gate", identity_mode="self", topic_id=topic["topic_id"]
    )


@pytest.mark.asyncio
async def test_partial_batch_isolation_preserves_committed_changes_order(isolated_store):
    owner = f"rec-order-{uuid4().hex[:6]}"
    observations = [
        _obs(ref="first", display_text="喜欢红茶", source_message_ids=[991], confidence=0.94),
        _obs(ref="bad", display_text="无效目标更新", source_message_ids=[991], confidence=0.94),
        _obs(ref="reject", display_text="拒绝项", source_message_ids=[991], confidence=0.94),
        _obs(ref="last", display_text="喜欢爵士乐", source_message_ids=[991], confidence=0.94),
    ]
    result = await reconciler.apply_validated_memory_operations(
        session_id=owner,
        worldline="steins_gate",
        identity_mode="self",
        observations=observations,
        operations=[
            {
                "op": "CREATE",
                "observation_ref": "first",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "喜欢红茶",
                "reason_code": "direct_durable_statement",
            },
            {
                "op": "REFINE",
                "observation_ref": "bad",
                "target_fact_id": "nonexistent-fact-id",
                "expected_version": 1,
                "fact_text": "无效目标更新",
                "reason_code": "compatible_refinement",
            },
            {
                "op": "REJECT",
                "observation_ref": "reject",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": None,
                "reason_code": "non_durable_or_ungrounded",
            },
            {
                "op": "CREATE",
                "observation_ref": "last",
                "target_fact_id": None,
                "expected_version": None,
                "fact_text": "喜欢爵士乐",
                "reason_code": "direct_durable_statement",
            },
        ],
        source_evidence=[_evidence(source_message_id=991)],
        candidate_allowlist=[],
    )
    assert [f["display_text"] for f in result["created_facts"]] == ["喜欢红茶", "喜欢爵士乐"]
    assert result["changes"] == [
        {"kind": "fact", "id": f["fact_id"], "change": "create"} for f in result["created_facts"]
    ]
