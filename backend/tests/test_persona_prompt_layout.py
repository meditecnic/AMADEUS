"""Persona request layout: history once, fenced examples, tail reminder, budgets."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from pipeline_patch import patch_pipeline
from app.services.turn_pipeline.processor import processor_loop
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.model_request import turn_tail_message
from app import config, models
from app.agent_tools import TRY_CONDITIONS_TOOL, WEB_SEARCH_TOOL
from app.db import init_db, reset_initialization_cache
from app.routers import chat_ws
from app.services import chat_sessions
from app.services import deepseek
from app.services.conversations import conversation_service
from app.services.llm_interface import TAIL_REMINDER_HEADER
from app.services.memory_v11.recall import unavailable_result
from app.services.prompt_compiler import (
    REPLY_FORMAT,
    PromptCompiler,
    PromptInputs,
    compile_for_session,
    example_pool,
    render_persona_examples,
    render_tail_reminder,
)
from app.services.provider_adapters import (
    GeminiAdapter,
    OpenAICompatibleAdapter,
    OpenAIResponsesAdapter,
)
from app.services.provider_runtime import deepseek_service
from app.services.soul_engine import soul_engine
from tool_turns import searched, tool_exchange
from foreground_gates import create_selected
from app.services.turn_pipeline.session_state import SessionState

HISTORY = [
    {"role": "user", "content": "履歴U1：昨日の実験ノートを読んだ"},
    {"role": "assistant", "content": "[EMO:neutral] 履歴A1：ええ、条件の欄も見たわ。"},
    {"role": "user", "content": "履歴U2：測定は三回やった"},
    {"role": "assistant", "content": "[EMO:intellectual] 履歴A2：三回なら傾向は見えるわね。"},
    {"role": "user", "content": "履歴U3：明日は温度を変える"},
    {"role": "assistant", "content": "[EMO:neutral] 履歴A3：変えるのは一つずつにして。"},
]
CURRENT = "当前Z9：你觉得下一步先做哪个？"
SSE = {
    "chat": 'data: {"choices":[{"delta":{"content":"[EMO:neutral] まずは温度からね。"}}]}\n\ndata: [DONE]\n\n',
    "responses": 'data: {"type":"response.output_text.delta","delta":"[EMO:neutral] まずは温度からね。"}\n\n'
                 'data: {"type":"response.completed"}\n\n',
    "gemini": 'data: {"candidates":[{"content":{"parts":[{"text":"[EMO:neutral] まずは温度からね。"}]},'
              '"finishReason":"STOP"}]}\n\n',
}
ADAPTERS = ("deepseek_service", "compatible_deepseek", "compatible_custom", "responses", "gemini")


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _transport(captured: list[dict], kind: str) -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, text=SSE[kind], headers={"content-type": "text/event-stream"})

    return httpx.MockTransport(handler)


def _provider(name: str, captured: list[dict], monkeypatch):
    if name == "deepseek_service":
        real_client = httpx.AsyncClient
        transport = _transport(captured, "chat")
        monkeypatch.setattr(
            deepseek.httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs)
        )
        return deepseek_service
    if name.startswith("compatible"):
        return OpenAICompatibleAdapter(
            provider_id="deepseek" if name == "compatible_deepseek" else "custom",
            base_url="https://compatible.example/v1",
            default_model="layout-model",
            message_builder=deepseek_service.build_persona_messages,
            credential_required=False,
            transport=_transport(captured, "chat"),
        )
    if name == "responses":
        return OpenAIResponsesAdapter(
            message_builder=deepseek_service.build_persona_messages,
            transport=_transport(captured, "responses"),
        )
    return GeminiAdapter(
        message_builder=deepseek_service.build_persona_messages,
        transport=_transport(captured, "gemini"),
    )


def _sent(payload: dict) -> list[tuple[str, str]]:
    """(role, text) pairs exactly as sent, system instructions first."""
    if "messages" in payload:
        return [(row["role"], str(row["content"])) for row in payload["messages"]]
    if "instructions" in payload:
        return [("system", payload["instructions"])] + [
            (row["role"], str(row["content"])) for row in payload["input"]
        ]
    system = "".join(part["text"] for part in payload["systemInstruction"]["parts"])
    return [("system", system)] + [
        (row["role"], "".join(part["text"] for part in row["parts"])) for row in payload["contents"]
    ]


def _session(identity_mode: str = "self", self_name: str = "ミナ") -> SessionState:
    session = SessionState(f"layout-{uuid4().hex}")
    session.identity_mode = identity_mode
    session.self_name = self_name
    session.api_key = "test-only-key"
    session.turn_now_local = datetime.fromisoformat("2026-11-17T02:40:00+09:00")
    session.memory_summary = "要約：温度条件を比較中"
    session.history = [*HISTORY, {"role": "user", "content": CURRENT}]
    return session


async def _send(session, provider, active_history=None) -> None:
    snapshot = SimpleNamespace(
        adapter=provider,
        model_id="layout-model",
        temperature=None,
        reasoning_effort=None,
        context_window=None,
        max_output_tokens=None,
    )
    await get_clean_text_stream(
        active_history=session.history if active_history is None else active_history,
        memory_summary="",
        session=session,
        provider_snapshot=snapshot,
    )


def _texts(payload: dict) -> list[str]:
    return [text for _role, text in _sent(payload)]


@pytest.mark.asyncio
async def test_history_current_message_and_tail_reminder_across_all_adapters(
    isolated_store, monkeypatch
):
    for adapter in ADAPTERS:
        with monkeypatch.context() as mp:
            captured: list[dict] = []
            session = _session()
            before = list(session.history)
            session.system_prompt = await compile_for_session(session, CURRENT)
            await _send(session, _provider(adapter, captured, mp))

            sent = _sent(captured[0])
            texts = [text for _role, text in sent]
            for row in [*HISTORY, {"content": CURRENT}]:
                assert sum(text.count(row["content"]) for text in texts) == 1, (adapter, row["content"])
            assert "RECENT DIALOGUE" not in texts[0]
            assert "CURRENT USER MESSAGE" not in texts[0]
            assert "要約：温度条件を比較中" in texts[0]

            in_place = adapter in {"deepseek_service", "compatible_deepseek"}
            reminder = render_tail_reminder(
                identity_mode="self", now_local=session.turn_now_local, familiarity="initial", before_words=in_place,
            )
            assert sum(text.count(TAIL_REMINDER_HEADER) for _role, text in sent) == 1
            assert sum(text.count(REPLY_FORMAT) for _role, text in sent) == 1
            if in_place:
                assert sent[-1] == ("user", CURRENT)
                assert sent[-2] == ("system", reminder)
                assert sent[0][1].endswith(REPLY_FORMAT)
            else:
                assert sent[-1] == ("user", f"{CURRENT}\n\n{reminder}")
                assert TAIL_REMINDER_HEADER not in sent[0][1]
            assert session.history == before


@pytest.mark.asyncio
async def test_second_round_with_tool_evidence_sends_history_once(isolated_store, monkeypatch):
    captured: list[dict] = []
    session = _session()
    session.system_prompt = await compile_for_session(session, CURRENT)
    rows = [
        *session.history,
        *tool_exchange("recall_memory", "{}", unavailable_result("no_ranked_items").block),
        *searched("温度", "WEB BODY 温度"),
    ]
    await _send(session, _provider("deepseek_service", captured, monkeypatch), rows)

    sent = _sent(captured[0])
    texts = [text for _role, text in sent]
    for row in [*HISTORY, {"content": CURRENT}]:
        assert sum(text.count(row["content"]) for text in texts) == 1, row["content"]
    assert sum(text.count("WEB BODY 温度") for text in texts) == 1
    assert sent[-1][1].startswith(TAIL_REMINDER_HEADER)


@pytest.mark.asyncio
async def test_a_question_left_unanswered_is_joined_with_the_next_one(isolated_store, monkeypatch):
    for adapter in ADAPTERS:
        with monkeypatch.context() as mp:
            captured: list[dict] = []
            session = _session()
            session.system_prompt = await compile_for_session(session, CURRENT)
            rows = [*HISTORY, {"role": "user", "content": "返事のない質問"}, {"role": "assistant", "content": ""},
                    {"role": "user", "content": CURRENT}]
            await _send(session, _provider(adapter, captured, mp), rows)
            asked = [text for role, text in _sent(captured[0]) if role == "user"]
            assert "返事のない質問" in asked[-1] and CURRENT in asked[-1], adapter
            assert len(asked) == sum(row["role"] == "user" for row in HISTORY) + 1, adapter


@pytest.mark.asyncio
async def test_looking_something_up_leaves_what_was_sent_before_as_it_was(isolated_store, monkeypatch):
    captured: list[dict] = []
    session = _session()
    session.system_prompt = await compile_for_session(session, CURRENT)
    provider = _provider("deepseek_service", captured, monkeypatch)
    for rows in (session.history, [*session.history, *searched("温度", "WEB BODY 温度")]):
        await get_clean_text_stream(
            active_history=rows, memory_summary="", session=session, tools=[WEB_SEARCH_TOOL, TRY_CONDITIONS_TOOL],
            provider_snapshot=SimpleNamespace(adapter=provider, model_id="layout-model", temperature=None,
                                              reasoning_effort=None, context_window=None, max_output_tokens=None),
        )
    first, second = map(_sent, captured)
    assert second[: len(first)] == first and len(second) > len(first)


@pytest.mark.asyncio
async def test_tail_reminder_is_never_stored(isolated_store, monkeypatch):
    owner = uuid4().hex
    conversation = await create_selected(owner, "steins_gate", identity_mode="self")
    session = _session()
    session.session_id = owner
    session.conversation_id = str(conversation["id"])
    session.enable_tts = False
    session.history = []
    captures: list[dict] = []

    class Provider:
        async def get_chat_stream(self, **kwargs):
            captures.append(kwargs)
            yield {"content": "[EMO:neutral] まずは温度からね。", "tool_calls": None}

        async def translate_to_zh(self, *args, **kwargs):
            return "先从温度开始。"

    patch_pipeline(monkeypatch, "deepseek_service", Provider())
    chat_sessions.sessions[owner] = session
    try:
        session.append_message({"role": "user", "content": CURRENT})
        await processor_loop(session, CURRENT, asyncio.Queue(), session.current_epoch)
    finally:
        chat_sessions.sessions.pop(owner, None)

    assert captures and captures[0]["active_history"][-1]["content"].startswith(TAIL_REMINDER_HEADER)
    stored = await models.get_session_messages(owner, conversation_id=session.conversation_id)
    assert [row["content"] for row in stored if row["role"] == "user"] == [CURRENT]
    assert all(TAIL_REMINDER_HEADER not in str(row["content"]) for row in stored)
    assert all(TAIL_REMINDER_HEADER not in str(row["content"]) for row in session.history)
    assert [row["role"] for row in session.history] == ["user", "assistant"]


@pytest.mark.parametrize(
    ("hour", "gap", "expected"),
    [
        (12, 23, None),
        (2, 2, None),
        (2, 3, "約3時間ぶり・深夜"),
        (5, 5, None),
        (12, 24, "前回から約1日ぶり"),
        (12, 52, "前回から約2日ぶり"),
    ],
)
def test_tail_clock_only_marks_meaningful_intervals(hour, gap, expected):
    now = datetime.fromisoformat("2026-11-17T02:40:00+09:00").replace(hour=hour)
    tail = render_tail_reminder(now_local=now, previous_user_at=now - timedelta(hours=gap))
    assert f"2026-11-17 (火) {hour:02d}:40 UTC+09:00 [秋・" in tail
    assert "【今回のネット検索：未実施】" in tail
    assert (tail.splitlines()[0].split("｜", 1)[1] if "｜" in tail else None) == expected
    assert not any(old in tail for old in ("一〜四文", "聞かれたことに答え", "短い質問", "60字以内", "不確かなら聞く"))


@pytest.mark.parametrize(
    ("worldline", "mode", "familiarity", "ids"),
    [
        ("steins_gate", "okabe", "initial", "A1 B1 B2 C1 D2 G4"),
        ("beta", "okabe", "initial", "A1 B1 B2 C1 D2 G4 E1"),
        ("steins_gate", "self", "initial", "D1 F1 G1 G3 G5 G6"),
        ("beta", "self", "familiar", "A2 B2 C1 D1 E2 F2"),
    ],
)
def test_examples_are_whole_and_filtered(worldline, mode, familiarity, ids):
    compiler = PromptCompiler()
    assert set(example_pool(worldline, mode, familiarity)) == set(ids.split())
    path = config.PROMPTS_DIR / "kurisu_fewshot.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    joined = render_persona_examples(mode, worldline=worldline, familiarity=familiarity, year=2026)
    assert joined.count("<example>") == min(6, len(ids.split()))
    for scene in data:
        included = scene["turns"][0]["content"] in joined
        if scene["id"] not in ids.split():
            assert not included
        elif len(ids.split()) <= 6:
            assert included
        if included:
            assert all(turn["content"] in joined for turn in scene["turns"])
    if mode == "self":
        assert not re.search(r"岡部|あんた|助手", joined)
    assert compiler.token_counter(joined) <= PromptCompiler.BUDGETS["examples"]


def test_beta_example_shows_the_current_year_in_both_turns():
    for index in range(20):
        kwargs = dict(worldline="beta", conversation_key=str(index))
        original = render_persona_examples("okabe", year=2026, **kwargs)
        if "十六年分" in original:
            updated = render_persona_examples("okabe", year=2027, **kwargs)
            assert "2027年" in updated and updated.count("十七年") == 2
            assert "2026年了" not in updated and "十六年" not in updated
            assert "2016年了" in render_persona_examples("okabe", year=2016, **kwargs)
            break
    else:
        pytest.fail("no conversation sampled the beta E1 example")


@pytest.mark.asyncio
async def test_prefix_is_stable_across_turn_clock_and_current_message(isolated_store):
    session = _session()
    session.conversation_id = "same-conversation"
    first = await compile_for_session(session, CURRENT)
    session.turn_now_local += timedelta(hours=2)
    session.append_message({"role": "user", "content": "別の質問をするね。"})
    second = await compile_for_session(session, "別の質問をするね。")
    assert first == second
    assert "ミナ" in first and TAIL_REMINDER_HEADER not in first
    assert "【これまでの流れ】" in first


@pytest.mark.asyncio
async def test_self_register_switches_at_six_turns_or_with_prior_history(isolated_store):
    session = _session()
    session.history = [{"role": "user", "content": f"質問{index}"} for index in range(5)]
    initial = await compile_for_session(session, "質問4")
    assert "你好，红莉栖。" in initial and "自然な友人の口調で話す。" not in initial
    session.append_message({"role": "user", "content": "質問5"})
    familiar = await compile_for_session(session, "質問5")
    assert "你好，红莉栖。" not in familiar and "自然な友人の口調で話す。" in familiar
    assert familiar.count("<example>") == 6

    session.history = []
    for worldline, mode in [("beta", "self"), ("steins_gate", "okabe")]:
        prior = await conversation_service.create(session.session_id, worldline, identity_mode=mode)
        for _ in range(6):
            await models.save_message(
                session.session_id, "user", "前の質問です。", worldline=worldline, conversation_id=prior["id"],
            )
            await models.save_message(
                session.session_id, "assistant", "前の返事です。", worldline=worldline, conversation_id=prior["id"],
            )
        compiled = await compile_for_session(session, "こんにちは")
        assert "你好，红莉栖。" in compiled and "自然な友人の口調で話す。" not in compiled

    sg_self = await conversation_service.create(session.session_id, "steins_gate", identity_mode="self")
    for turn in range(1, 6):
        await models.save_message(
            session.session_id, "user", f"前の質問{turn}です。", worldline="steins_gate", conversation_id=sg_self["id"],
        )
        await models.save_message(
            session.session_id, "assistant", f"前の返事{turn}です。", worldline="steins_gate", conversation_id=sg_self["id"],
        )
        compiled = await compile_for_session(session, "こんにちは")
        assert ("自然な友人の口調で話す。" in compiled) == (turn >= 5)
        assert ("你好，红莉栖。" in compiled) == (turn < 5)


@pytest.mark.asyncio
async def test_503_self_initial_tail_reminder_keeps_polite_register_without_touching_okabe(
    isolated_store,
):
    from app.services.prompt_compiler import SELF_INITIAL_REGISTER_REMINDER

    self_session = _session("self")
    self_session.history = [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "[EMO:neutral] こんばんは。"},
        {"role": "user", "content": "刚忙完想随便聊两句。"},
    ]
    self_prompt = await compile_for_session(self_session, "刚忙完想随便聊两句。")
    self_tail = turn_tail_message(self_session, self_session.history)["content"]
    assert "自分の判断だけで常体へ崩しません" in self_prompt
    assert (
        "語尾は「です・ます」で統一し、「〜わ」「〜だ」「〜だよ」「〜のよ」「〜しなさい」のような常体へ滑らない"
        "（「ですね」「ますよ」のような敬体の言い方は使ってよい。過剰な敬語・謙譲語は使わない）。"
    ) in self_prompt
    assert SELF_INITIAL_REGISTER_REMINDER in self_tail
    assert "相手から口調を崩すよう頼まれた場合を除き、まだ打ち解ける前の現実の利用者に対して" in self_tail
    assert "「ですね」「ますよ」のような敬体の言い方は使ってよい。" in self_tail

    okabe_session = _session("okabe")
    okabe_prompt = await compile_for_session(okabe_session, CURRENT)
    okabe_tail = turn_tail_message(okabe_session, okabe_session.history)["content"]
    assert "常体へ滑らない" not in okabe_prompt
    assert SELF_INITIAL_REGISTER_REMINDER not in okabe_tail
    assert okabe_tail == render_tail_reminder(now_local=okabe_session.turn_now_local)

    familiar_session = _session("self")
    familiar_session.history = [{"role": "user", "content": f"質問{i}"} for i in range(6)]
    await compile_for_session(familiar_session, "質問5")
    familiar_tail = turn_tail_message(familiar_session, familiar_session.history)["content"]
    assert SELF_INITIAL_REGISTER_REMINDER not in familiar_tail


@pytest.mark.asyncio
async def test_resident_register_preference_skips_initial_examples(isolated_store):
    from app.services.memory_v11.repository import create_stable_fact

    session = _session()
    await create_stable_fact(
        session_id=session.session_id,
        worldline="steins_gate",
        identity_mode="self",
        display_text="用户希望聊天不用敬语。",
        semantic_json={"subject": "user", "relation": "prefers", "object": "casual speech"},
    )
    compiled = await compile_for_session(session, CURRENT)
    assert compiled.count("<example>") == 6 and "自然な友人の口調で話す。" in compiled


@pytest.mark.asyncio
async def test_normal_request_retains_all_raw_history_and_resident_facts(isolated_store, monkeypatch):
    from app.security.prompt import system_prompt_base
    from app.services.memory import MEMORY_INGEST_WINDOW_N

    session = _session("okabe")
    assert MEMORY_INGEST_WINDOW_N == 6
    session.history = [
        {
            "role": "user" if index % 2 == 0 else "assistant",
            "content": f"発言{index:02d}：" + "温度と測定条件を記録する。" * 12,
        }
        for index in range(36)
    ] + [{"role": "user", "content": CURRENT}]
    compiler = PromptCompiler()
    facts = [
        f"測定 {index:02d}：私の実験ノートでは試料を低温で保管する。"
        for index in range(32)
    ]
    profile = compiler.select_resident_profile(
        [{"fact_id": str(index), "display_text": text} for index, text in enumerate(facts)],
        tool_capable=False,
    )
    assert compiler.BUDGETS["core"] == 1200
    assert profile.complete and len(profile.facts) == 32
    session.system_prompt = compiler.compile(
        PromptInputs(
            worldline=session.worldline,
            base_identity=system_prompt_base("okabe"),
            emotion=soul_engine.profile("steins_gate").baselines,
            episodic=[],
            web_evidence=[],
            working_summary="私たちは次の測定条件を比較している。",
            recent_history=session.history,
            current_user_message=CURRENT,
            local_year=2026,
            resident_profile=profile,
        )
    )
    captured = []
    await _send(session, _provider("deepseek_service", captured, monkeypatch))
    sent = _sent(captured[0])
    assert sent[0][1].count("<example>") == 6 and "【わたしについて】" in sent[0][1]
    assert all(text in sent[0][1] for text in facts)
    assert [row for row in sent[1:] if row[0] != "system"] == [
        (row["role"], row["content"]) for row in session.history
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("あいう", 3),
        ("漢字カナ", 4),
        ("「」。、", 4),
        ("ＡＢ", 2),
        ("abcd", 1),
        ("abcde", 2),
        ("ok。", 2),
        ("", 1),
    ],
)
def test_token_estimate_counts_cjk_per_character(text, expected):
    assert PromptCompiler().token_counter(text) == expected


def test_compile_trims_oversized_cjk_identity_and_summary_to_section_budgets():
    compiler = PromptCompiler(input_budget=40000)
    oversized_identity = "先頭印" + "龍" * 2000 + "末尾印"
    oversized_summary = "古い印" + "鳳" * 8000 + "最新印"
    prompt = compiler.compile(
        PromptInputs(
            worldline="steins_gate",
            base_identity=oversized_identity,
            emotion=soul_engine.profile("steins_gate").baselines,
            episodic=[],
            web_evidence=[],
            working_summary=oversized_summary,
            recent_history=[],
            current_user_message="確認",
            local_year=2026,
        )
    )
    # Identity keeps head and fits within BUDGETS["identity"] (1500 CJK chars).
    assert "先頭印" in prompt and "末尾印" not in prompt
    assert prompt.count("龍") <= PromptCompiler.BUDGETS["identity"]
    assert prompt.count("龍") >= PromptCompiler.BUDGETS["identity"] - 10
    # Working summary keeps tail and fits within BUDGETS["history"] (7600 CJK chars).
    assert "最新印" in prompt and "古い印" not in prompt
    assert prompt.count("鳳") <= PromptCompiler.BUDGETS["history"]
    assert prompt.count("鳳") >= PromptCompiler.BUDGETS["history"] - 10


def _long_history() -> list[dict]:
    """15 rounds of about 300 characters, ending with the current user turn."""
    rows: list[dict] = []
    for i in range(15):
        rows.append({"role": "user", "content": f"U{i}：" + ("今天记录实验条件。" * 40)[:300]})
        rows.append({"role": "assistant", "content": f"[EMO:neutral] A{i}：" + ("記録を確認するわ。" * 40)[:300]})
    rows.append({"role": "user", "content": CURRENT})
    return rows


@pytest.mark.asyncio
async def test_second_round_request_budget_keeps_history_and_current_turn(
    isolated_store, monkeypatch
):
    history = _long_history()
    for adapter in ("deepseek_service", "compatible_custom"):
        for with_web in (False, True):
            with monkeypatch.context() as mp:
                captured: list[dict] = []
                session = _session()
                session.history = list(history)
                session.system_prompt = await compile_for_session(session, CURRENT)
                rows = [*history, *tool_exchange("recall_memory", "{}", unavailable_result("no_ranked_items").block)]
                if with_web:
                    rows += searched("温度", "WEB BODY 温度")

                await _send(session, _provider(adapter, captured, mp), rows)
                sent = _sent(captured[0])
                assert sum(text.count(CURRENT) for _role, text in sent) == 1
                in_place = adapter == "deepseek_service"
                assert sum(text.count(TAIL_REMINDER_HEADER) for _role, text in sent) == 1 + in_place
                reminder = render_tail_reminder(now_local=session.turn_now_local, searched=with_web)
                assert sum(text.count("【今回のネット検索：実施") for _role, text in sent) == int(with_web)
                assert not any("WEB BODY" in text for role, text in sent if role == "system")
                if in_place:
                    asked = next(at for at, (role, text) in enumerate(sent) if role == "user" and CURRENT in text)
                    assert sent[asked - 1][1].startswith(TAIL_REMINDER_HEADER)
                    assert sent[-1] == ("system", reminder)
                    assert sent[-2][0] == "tool" and ("WEB BODY 温度" in sent[-2][1]) == with_web
                else:
                    user_text = next(text for role, text in sent if role == "user" and CURRENT in text)
                    assert user_text.startswith(CURRENT + "\n\n") and user_text.endswith(reminder)
                    assert sent[-1][0] == "tool" and TAIL_REMINDER_HEADER not in sent[-1][1]


@pytest.mark.asyncio
async def test_221_text_chat_skips_restore_emotion_while_voice_preserves_it(
    isolated_store, monkeypatch
):
    owner = f"emo-gate-{uuid4().hex}"
    await create_selected(owner, "steins_gate", identity_mode="okabe")
    baseline = soul_engine.profile("steins_gate").baselines.model_copy(deep=True)
    mock_restore = AsyncMock(return_value=baseline)
    monkeypatch.setattr(type(soul_engine), "restore_emotion", mock_restore)

    for client_type in ("mobile", "desktop"):
        text_session = SessionState(owner)
        text_session.worldline = "steins_gate"
        text_session.client_type = client_type
        prompt = await compile_for_session(text_session, "こんにちは")
        assert "【わたしについて】" in prompt
        assert mock_restore.await_count == 0

    voice_session = SessionState(owner)
    voice_session.worldline = "steins_gate"
    voice_session.client_type = "voice"
    await compile_for_session(voice_session, "こんにちは")
    assert mock_restore.await_count == 1
