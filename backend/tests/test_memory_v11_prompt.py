"""MEMORY-V11 S3a: mode-gated prompt retrieval (P01 / P02)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.db import get_db, init_db, reset_initialization_cache
from app.services.memory_v11.repository import create_stable_fact
from app.services.prompt_compiler import compile_for_session


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _session_obj(session_id: str, *, identity_mode: str = "self") -> SimpleNamespace:
    return SimpleNamespace(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode=identity_mode,
        base_system_prompt="You are Amadeus Kurisu.",
        system_prompt="You are Amadeus Kurisu.",
        memory_summary="",
        history=[],
        self_name="",
        identity_acknowledged=False,
    )


@pytest.mark.asyncio
async def test_s3a_v11_mode_injects_same_scope_active_facts_only(
    isolated_store, monkeypatch
):
    """P02: v11 mode injects only active same-scope stable facts."""
    session_id = f"prompt-v11-{uuid4()}"
    self_marker = f"SELF_ANIME_{uuid4().hex[:8]}"
    okabe_marker = f"OKABE_FRUIT_{uuid4().hex[:8]}"
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        # Display text carries the query term so relevance-aware retrieval
        # can select the same-scope card (S3b does not bulk-inject zeros).
        display_text=f"{self_marker} 喜欢动漫",
        semantic_json={"subject": "user", "relation": "likes", "object": "anime"},
    )
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="okabe",
        display_text=f"{okabe_marker} 喜欢水果",
        semantic_json={"subject": "user", "relation": "likes", "object": "fruit"},
    )

    self_prompt = await compile_for_session(
        _session_obj(session_id, identity_mode="self"),
        "动漫",
    )
    # Dispatch 55: v11 carries a resident same-scope profile every turn.
    assert self_marker in self_prompt
    assert okabe_marker not in self_prompt
    assert "【あなたについて覚えていること】" in self_prompt
    assert "自然な日本語に直して話す" in self_prompt

    okabe_prompt = await compile_for_session(
        _session_obj(session_id, identity_mode="okabe"),
        "水果",
    )
    assert okabe_marker in okabe_prompt
    assert self_marker not in okabe_prompt
    assert "【あんたについて覚えていること】" in okabe_prompt


# ---------------------------------------------------------------------------
# MEMORY-V11-S3-GAP-PROBE R1: bounded, relevance-aware stable-fact budget.
# Red until S3 replaces bulk-pull + char-slice with a bounded selection.
# Behavioral only: assert on the final compiled prompt, never on internals.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r1_irrelevant_facts_must_not_flood_prompt(isolated_store, monkeypatch):
    """P02/P03: irrelevant facts never exceed the resident cap.

    Dispatch 55: the resident profile is query-independent and capped at 32
    facts; facts left out of it may only return through the supplement,
    whose bigram admission gate rejects an unrelated message.
    """
    session_id = f"r1-noise-{uuid4()}"
    markers = []
    for i in range(40):
        marker = f"IRR_{i:02d}"
        markers.append(marker)
        await create_stable_fact(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode="self",
            display_text=f"{marker} 数学の本を読んでいる",
            semantic_json={"subject": "user", "relation": "study", "object": f"math_{i}"},
        )

    prompt = await compile_for_session(_session_obj(session_id), "zqx_nebula_9")
    injected = [marker for marker in markers if f"- {marker} " in prompt]
    assert len(injected) == 32, "resident profile is capped at 32 facts"
    assert "MEMORY CANDIDATES" not in prompt, (
        "facts outside the resident cap must not flood in through the "
        "supplement for an unrelated message"
    )


@pytest.mark.asyncio
async def test_r1_budget_selects_whole_facts_not_char_slices(
    isolated_store, monkeypatch
):
    """P03: the final injection is a bounded selection, not a char slice.

    The total display text far exceeds the core token budget, so a selection
    budget must drop whole facts; a char slice leaves truncated fragments in
    the prompt. Red while PromptCompiler._fit truncates mid-fact.
    """
    session_id = f"r1-budget-{uuid4()}"
    texts = []
    for i in range(30):
        text = f"MARK_{i:02d} " + "好" * 300
        texts.append(text)
        await create_stable_fact(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode="self",
            display_text=text,
            semantic_json={"subject": "user", "relation": "marker", "object": f"m{i}"},
        )

    prompt = await compile_for_session(_session_obj(session_id), "你好")
    injected = [t for t in texts if t in prompt]
    assert len(injected) <= 24, "injection must be bounded by an explicit count budget"
    for text in texts:
        marker = text.split()[0]
        assert marker not in prompt or text in prompt, (
            f"char-sliced fact fragment in prompt: {marker!r} present but the "
            "fact body is truncated; budget must select whole facts, not slice text"
        )


# ---------------------------------------------------------------------------
# MEMORY-V11-S3-GAP-PROBE R2: final-injection dedupe by semantic fingerprint.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r2_semantic_fingerprint_dedupe_before_injection(
    isolated_store, monkeypatch
):
    """P03: equal active semantic fingerprints must not double-occupy budget.

    Two fact_ids that canonicalize to the same fingerprint (the motivating
    likes_anime / like_anime drift) must inject at most one card. Red while
    the prompt surface injects every active row without fingerprint dedupe.
    """
    session_id = f"r2-fp-{uuid4()}"
    marker_a = f"KONO_A_{uuid4().hex[:8]}"
    marker_b = f"KONO_B_{uuid4().hex[:8]}"
    shared_semantic = {"subject": "user", "relation": "likes_anime", "object": "konosuba"}
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        display_text=f"{marker_a} 好きなアニメはこのすば",
        semantic_json=shared_semantic,
    )
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        display_text=f"{marker_b} このすばが好き",
        semantic_json=shared_semantic,
    )

    prompt = await compile_for_session(_session_obj(session_id), "このすば")
    assert not (marker_a in prompt and marker_b in prompt), (
        "same semantic fingerprint injected twice; final injection surface "
        "must dedupe by fingerprint before consuming budget"
    )

# ---------------------------------------------------------------------------
# MEMORY-V11-S3C-2: experience prompt integration (plan §10.2 / §10.3).
# ---------------------------------------------------------------------------


def _exp_fingerprint(semantic: dict) -> str:
    import hashlib

    return hashlib.sha256(
        json.dumps(
            semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


async def _seed_prompt_experience(
    *,
    session_id: str,
    identity_mode: str = "self",
    display_text: str,
    status: str = "active",
    expires_at: str | None = None,
    source_state: str = "present",
) -> str:
    semantic = {"subject": "user", "predicate": "event", "object": display_text[:24]}
    db = await get_db("steins_gate", "memory")
    try:
        observation_id = str(uuid4())
        now = "2026-08-01T00:00:00+00:00"
        await db.execute(
            """INSERT INTO memory_observations(
                   observation_id, session_id, identity_mode, display_text,
                   semantic_json, semantic_fingerprint, evidence_kind, memory_class,
                   confidence, topic_label_proposal, status, extractor_version,
                   reanalysis_count, expires_at, created_at, updated_at
               ) VALUES(?,?,?,?,?,?, 'direct_user', 'episodic', 0.9, NULL, 'attached',
                        'memory-v11-1', 0, ?, ?, ?)""",
            (
                observation_id,
                session_id,
                identity_mode,
                display_text,
                json.dumps(semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                _exp_fingerprint(semantic),
                expires_at,
                now,
                now,
            ),
        )
        await db.execute(
            """INSERT INTO memory_observation_sources(
                   observation_id, source_message_id, conversation_id, source_role,
                   source_fingerprint, source_created_at, source_state, excerpt
               ) VALUES(?,?,?, 'user', ?, ?, ?, NULL)""",
            (
                observation_id,
                int(uuid4().int % 10**9),
                "conv-p",
                f"fp-{observation_id[:8]}",
                now,
                source_state,
            ),
        )
        experience_id = str(uuid4())
        await db.execute(
            """INSERT INTO experiences(
                   experience_id, session_id, conversation_id, identity_mode,
                   observation_id, display_text, semantic_json, semantic_fingerprint,
                   confidence, status, expires_at, created_at, updated_at, deleted_at
               ) VALUES(?,?,?,?,?,?,?,?,0.9,?,?,?,?,NULL)""",
            (
                experience_id,
                session_id,
                conversation_id := "conv-p",
                identity_mode,
                observation_id,
                display_text,
                json.dumps(semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                _exp_fingerprint(semantic),
                status,
                expires_at,
                now,
                now,
            ),
        )
        await db.commit()
        return experience_id
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_experience_selection_normalizes_fullwidth_and_excludes_expired(isolated_store):
    from app.services.memory_v11 import retrieval

    query = "Ｔｅａ 周末旅行"
    texts = ("tea 周末旅行去了山里", "週末にteaを飲んだ", "今天学习数学")
    ids = [await _seed_prompt_experience(session_id="scale", display_text=text) for text in texts]
    expired_id = await _seed_prompt_experience(
        session_id="scale", display_text=texts[0], expires_at="2020-01-01T00:00:00+00:00"
    )
    rows = await retrieval.select_experience_candidates(
        session_id="scale", worldline="steins_gate", identity_mode="self", query=query,
        now="2026-11-08T00:00:00+00:00",
    )
    selected_ids = [row["experience_id"] for row in rows]
    assert ids[0] in selected_ids
    assert ids[2] not in selected_ids
    assert expired_id not in selected_ids


@pytest.mark.asyncio
async def test_r5_v11_prompt_injects_both_sections(isolated_store, monkeypatch):
    """H: v11 prompt shows stable fact + experience in separate sections."""
    session_id = f"r5-both-{uuid4()}"
    fact_marker = f"ANIME_FACT_{uuid4().hex[:8]}"
    exp_marker = f"ANIME_EXP_{uuid4().hex[:8]}"
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        display_text=f"{fact_marker} 好きなアニメはこのすば",
        semantic_json={"subject": "user", "relation": "likes", "object": "anime"},
    )
    await _seed_prompt_experience(
        session_id=session_id,
        display_text=f"{exp_marker} このすばのイベントに行った",
    )
    session = _session_obj(session_id)
    prompt = await compile_for_session(session, "このすば")
    on_her_mind = session.turn_compiled_prompt.fresh_text
    assert "【あなたについて覚えていること】" in prompt and fact_marker in prompt
    assert "自然な日本語に直して話す" in prompt
    # What this message brought to mind changes with every message, so it is not part of the front.
    assert exp_marker not in prompt and exp_marker in on_her_mind
    assert on_her_mind.startswith("【最近のやりとりと気になっていること】")
    assert "話の流れに合う時だけ自然に触れて" in on_her_mind


@pytest.mark.asyncio
async def test_r5_v11_no_legacy_episodic_leak(isolated_store, monkeypatch):
    """I: v11 never reads legacy episodic_memories."""
    session_id = f"r5-legacy-{uuid4()}"
    legacy_marker = f"LEGACY_ONLY_{uuid4().hex[:8]}"
    v11_marker = f"V11_EXP_{uuid4().hex[:8]}"
    db = await get_db("steins_gate", "memory")
    try:
        await db.execute(
            """INSERT INTO episodic_memories(
                   session_id, identity_mode, content, confidence, importance,
                   source_message_ids, created_at
               ) VALUES(?, 'self', ?, 0.9, 0.5, '[]', ?)""",
            (session_id, legacy_marker, "2026-08-01T00:00:00+00:00"),
        )
        await db.commit()
    finally:
        await db.close()
    await _seed_prompt_experience(
        session_id=session_id,
        display_text=f"{v11_marker} このすばのイベントに行った",
    )
    session = _session_obj(session_id)
    prompt = await compile_for_session(session, "このすば") + session.turn_compiled_prompt.fresh_text
    assert legacy_marker not in prompt
    assert v11_marker in prompt


@pytest.mark.asyncio
async def test_r5_experience_retrieval_failure_fail_soft(isolated_store, monkeypatch):
    """K: experience selector failure omits experiences; chat still compiles."""
    import app.services.memory_v11.retrieval as retrieval_module

    session_id = f"r5-soft-{uuid4()}"
    fact_marker = f"SOFT_FACT_{uuid4().hex[:8]}"
    exp_marker = f"SOFT_EXP_{uuid4().hex[:8]}"
    await create_stable_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        display_text=f"{fact_marker} 好きなアニメはこのすば",
        semantic_json={"subject": "user", "relation": "likes", "object": "anime"},
    )
    await _seed_prompt_experience(
        session_id=session_id,
        display_text=f"{exp_marker} このすばのイベントに行った",
    )

    async def boom(*args, **kwargs):
        raise RuntimeError("forced experience selector failure")

    monkeypatch.setattr(retrieval_module, "select_experience_candidates", boom)
    prompt = await compile_for_session(_session_obj(session_id), "このすば")
    assert fact_marker in prompt, "resident facts survive an experience failure"
    assert exp_marker not in prompt, "failed experience retrieval must omit experiences"
    assert "自然な日本語に直して話す" in prompt
    assert "【あなたについて覚えていること】" in prompt


def _with_moments(prompt: str, session: SimpleNamespace) -> str:
    """The prompt with what came to mind in front of its principles, where both can be measured as one text."""
    from app.services.prompt_compiler import persona_bible

    front, principles, rest = prompt.partition("\n\n" + persona_bible.guidance["interval"])
    return f"{front}\n\n{session.turn_compiled_prompt.fresh_text}{principles}{rest}"


def _split_prompt_around_memory(prompt: str, header: str) -> tuple[str, list[str], str]:
    """Split a compiled prompt into (before_memory, memory_lines, after_memory)."""
    prefix, sep, rest = prompt.partition(f"\n\n{header}\n")
    assert sep, f"missing memory section header {header!r}"
    memory_block, sep_after, suffix = rest.partition("\n\n")
    assert sep_after, f"missing trailing sections after {header!r}"
    return prefix, memory_block.splitlines(), suffix


def _assert_frame_and_whole_memories(
    prompt: str,
    *,
    baseline_prompt: str,
    session: SimpleNamespace,
    header: str,
    rule_lines: list[str],
    seeded: list[tuple[str, str]],
) -> None:
    """Assert persona/principles/examples stay intact and memory lines are whole seeds."""
    from app.services import prompt_compiler as pc_module

    base_prefix, _, base_suffix = _split_prompt_around_memory(baseline_prompt, header)
    prefix, mem_lines, suffix = _split_prompt_around_memory(prompt, header)
    compiled = session.turn_compiled_prompt
    assert compiled is not None and compiled.inputs is not None

    expected_persona = pc_module.persona_bible.render_prompt(
        session.worldline,
        identity_mode=session.identity_mode,
        year=compiled.inputs.local_year,
        familiarity=compiled.inputs.familiarity,
    )
    expected_principles = (
        pc_module.persona_bible.guidance["interval"]
        + "\n\n"
        + pc_module.persona_bible.guidance["search"]
    )
    expected_examples = pc_module.render_persona_examples(
        session.identity_mode,
        worldline=session.worldline,
        familiarity=compiled.inputs.familiarity,
        conversation_key=session.session_id,
        year=compiled.inputs.local_year,
    )
    assert prefix == base_prefix, "persona/identity prefix changed under budget pressure"
    assert suffix == base_suffix, "principles/examples suffix changed under budget pressure"
    assert expected_persona in prefix, "persona block truncated or missing"
    assert expected_principles in suffix, "principles block truncated or missing"
    assert expected_examples in suffix, "examples block truncated or missing"

    assert mem_lines[: len(rule_lines)] == rule_lines, (
        "surviving memory section must keep the usage contract intact"
    )
    item_lines = mem_lines[len(rule_lines) :]
    seeded_texts = {text for _, text in seeded}
    for line in item_lines:
        assert line.startswith("- "), f"unexpected non-bullet memory line: {line!r}"
        assert line[2:] in seeded_texts, (
            f"memory line is partial/truncated or unknown: {line!r}"
        )

    survivors = [marker for marker, _ in seeded if marker in prompt]
    assert 0 < len(survivors) < len(seeded)
    assert len(item_lines) == len(survivors)


@pytest.mark.asyncio
async def test_r5_final_prompt_experience_whole_item_under_global_pressure(
    isolated_store, monkeypatch
):
    """P0: global budget pressure drops whole experiences; never char-slices."""
    from app.services import prompt_compiler as pc_module

    session_id = f"r5-final-exp-{uuid4()}"
    seeded = []
    for i in range(15):
        marker = f"EXP_END_{i:02d}"
        text = f"先週秋葉原で買った本 {marker} " + "。" * 200
        seeded.append((marker, text))
        await _seed_prompt_experience(session_id=session_id, display_text=text)

    baseline = _session_obj(session_id)
    baseline_prompt = _with_moments(await compile_for_session(baseline, "秋葉原"), baseline)

    real_counter = pc_module.prompt_compiler.token_counter
    monkeypatch.setattr(
        pc_module.prompt_compiler,
        "token_counter",
        lambda text: int(real_counter(text) * 1.5),
    )
    # Persona and examples are never cut; budget scales with persona length so
    # remaining room only fits one or two whole experiences under 1.5x pressure.
    monkeypatch.setattr(pc_module.prompt_compiler, "input_budget", 8100)

    session = _session_obj(session_id)
    prompt = _with_moments(await compile_for_session(session, "秋葉原"), session)
    _assert_frame_and_whole_memories(
        prompt,
        baseline_prompt=baseline_prompt,
        session=session,
        header=pc_module.EPISODES_HEADER,
        rule_lines=pc_module.persona_bible.guidance["episodes"].splitlines(),
        seeded=seeded,
    )


@pytest.mark.asyncio
async def test_r5_final_prompt_core_facts_whole_item_under_global_pressure(
    isolated_store, monkeypatch
):
    """P0 probe: core facts must share the whole-item safety mechanism."""
    from app.services import prompt_compiler as pc_module

    session_id = f"r5-final-fact-{uuid4()}"
    seeded = []
    for i in range(12):
        marker = f"FACT_END_{i:02d}"
        text = f"好きなアニメはこのすば {marker} " + "。" * 180
        seeded.append((marker, text))
        await create_stable_fact(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode="self",
            display_text=text,
            semantic_json={"subject": "user", "relation": "likes", "object": f"a{i:02d}"},
        )

    baseline_prompt = await compile_for_session(_session_obj(session_id), "このすば")

    real_counter = pc_module.prompt_compiler.token_counter
    monkeypatch.setattr(
        pc_module.prompt_compiler,
        "token_counter",
        lambda text: int(real_counter(text) * 1.5),
    )
    # Budget scales with persona length so remaining room only fits one or two whole facts.
    monkeypatch.setattr(pc_module.prompt_compiler, "input_budget", 8100)

    session = _session_obj(session_id)
    prompt = await compile_for_session(session, "このすば")
    _assert_frame_and_whole_memories(
        prompt,
        baseline_prompt=baseline_prompt,
        session=session,
        header=pc_module.FACTS_HEADERS["self"],
        rule_lines=pc_module.resident_fact_rule(
            complete=False, tool_capable=False
        ).splitlines(),
        seeded=seeded,
    )


# ---------------------------------------------------------------------------
# MEMORY-V11-S3E-3: D38 working-context consumer authority (single injection).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3e3_working_context_consumer_authority(isolated_store, monkeypatch):
    """WORKING CONTEXT carries a temporary/non-authoritative boundary."""
    session_id = f"s3e3-wc-{uuid4()}"
    session = _session_obj(session_id)
    session.memory_summary = "比較中、候補Bの確認待ち"
    prompt = await compile_for_session(session, "こんにちは")
    assert "【これまでの流れ】" in prompt
    assert "会話をつなぐ一時的なメモ" in prompt
    assert "覚えている事実や出来事を書き換えない" in prompt
    assert prompt.count("比較中、候補Bの確認待ち") == 1
    assert "AMADEUS_WORKING_SUMMARY_D38_V1" not in prompt


@pytest.mark.asyncio
async def test_s3e3_empty_working_context_is_omitted(
    isolated_store, monkeypatch
):
    session_id = f"s3e3-wc-empty-{uuid4()}"
    session = _session_obj(session_id)
    prompt = await compile_for_session(session, "こんにちは")
    assert "【これまでの流れ】" not in prompt
    assert "会話をつなぐ一時的なメモ" not in prompt
