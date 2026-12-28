"""Offline request captures for dispatch 182; no model or TTS calls."""

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.services.turn_pipeline.processor import processor_loop
from app.db import init_db, reset_initialization_cache
from app import config
from app.routers import chat_ws
from app.services.llm_interface import TAIL_REMINDER_HEADER, build_stream_messages
from app.services.memory_v11.recall import RecallGroup, RecallResult, serialize_ranked_result
from app.services.turn_tool_orchestrator import (
    request_envelope_tokens,
    shorten_tool_results,
    trim_request_history,
    web_result_text,
)
from foreground_gates import create_selected, said
from tool_turns import searched, tool_exchange
from app.services.turn_pipeline.session_state import SessionState

BUDGET = 32000
CURRENT = "今の質問をそのまま残して。"
SYSTEM = "PERSONA BIBLE v1\nシステム原文\nWORKING CONTEXT\n圧縮摘要"
WEB = "証拠の原文" + "e" * 3200
CALLS = {
    "web": {"name": "web_search", "arguments": '{"query":"条件"}'},
    "recall": {"name": "recall_memory", "arguments": '{"needs":["好み"]}'},
    "refresh": {"name": "recall_memory", "arguments": '{"needs":["好み"]}'},
}


@pytest.fixture(autouse=True)
def budget(monkeypatch):
    """A ceiling small enough for these conversations to reach."""
    monkeypatch.setattr("app.config.REQUEST_INPUT_BUDGET", BUDGET)


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    yield tmp_path
    reset_initialization_cache()


def suppress_auto_title(monkeypatch) -> None:
    from app.services.conversations import conversation_service

    def fake_schedule(self, *args, **kwargs):
        async def _noop():
            return None

        return asyncio.get_running_loop().create_task(_noop())

    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", fake_schedule)


async def new_session() -> SessionState:

    session = SessionState(f"budget-turn-{uuid4()}")
    session.worldline = "steins_gate"
    session.identity_mode = "self"
    session.enable_tts = False
    session.api_key = "test-provider-credential"
    selected = await create_selected(
        session.session_id,
        "steins_gate",
        provider_id="deepseek",
        model_id="deepseek-v4-flash",
        identity_mode="self",
    )
    session.conversation_id = str(selected["id"])
    return session


def _sized_text(token_count: int, prefix: str = "") -> str:
    if token_count <= 0:
        return ""
    ascii_tokens = max(0, token_count - len(prefix))
    return prefix + ("a" * (ascii_tokens * 4))


def history(long=True):
    if not long:
        return [
            {
                "role": "user" if i % 2 == 0 else "assistant",
                "content": f"履歴{i}:あああ。",
            }
            for i in range(4)
        ] + [{"role": "user", "content": CURRENT}]
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"履歴{i}:" + (_sized_text(3000) if i % 2 == 0 else "確認したわ。"),
        }
        for i in range(24)
    ] + [{"role": "user", "content": CURRENT}]


def memory(size=600):
    seed = RecallResult(
        status="ok",
        groups=(RecallGroup(0, "好み", ("m1", "m2"), 2, False, 0),),
        records={},
        block="",
    )
    return serialize_ranked_result(
        previous=seed,
        kept_items=[
            {"ref": "m1", "fact_id": "f1", "version_no": 1, "display_text": _sized_text(size, "猫")},
            {"ref": "m2", "fact_id": "f2", "version_no": 1, "display_text": _sized_text(size, "茶")},
        ],
    )


def envelope(rows, system=SYSTEM, builder=None):
    return build_stream_messages(
        builder or deepseek_service.build_persona_messages,
        rows,
        "",
        system,
        isolated=False,
    )


def tokens(messages):
    return request_envelope_tokens(messages, "", "", lambda rows, *_: rows)


@pytest.mark.parametrize("kind", ["first", "short", "web", "recall", "refresh"])
async def test_processor_request_budget(isolated_store, monkeypatch, caplog, kind):
    import app.services.turn_tool_orchestrator as orchestrator

    session = await new_session()
    session.history = history(kind != "short")
    original = deepcopy(session.history)
    captures = []
    sent_envelopes = []
    definitions = []
    suppress_auto_title(monkeypatch)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=SYSTEM))
    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)
    patch_pipeline(monkeypatch, "execute_tool_call", AsyncMock(return_value=WEB))
    monkeypatch.setattr(config, "HISTORY_COMPRESS_TOKENS", 10**6)
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    # On its own the refreshed recall fills the whole budget, so part of it has to give way.
    recalled = memory(BUDGET // 2 if kind == "refresh" else 600)
    monkeypatch.setattr(orchestrator, "execute_recall", AsyncMock(return_value=recalled))
    monkeypatch.setattr(orchestrator, "recheck_recall", AsyncMock(return_value=recalled))

    async def capture(self, **kwargs):
        rows = kwargs["active_history"]
        # Persistence may assign the current user ID; budgeting must leave the
        # complete stored history and all previous message text untouched.
        assert len(session.history) == len(original)
        assert session.history[:-1] == original[:-1]
        captures.append(deepcopy(rows))
        sent_envelopes.append(envelope(rows, kwargs["system_prompt"]))
        definitions.append({"content": json.dumps(kwargs["tools"], ensure_ascii=False)} if kwargs["tools"] else {})
        if len(captures) == 1 and kind in CALLS:
            yield {"content": None, "tool_calls": [
                {"index": 0, "id": "budget182", "type": "function", "function": CALLS[kind]}]}
            return
        if kind == "refresh" and len(captures) == 2:
            yield {"content": "私はAIアシスタントです。", "tool_calls": None}
        else:
            yield {"content": "条件を確認するわ。", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", capture)
    patch_pipeline(monkeypatch, "translate_with_provider", AsyncMock(return_value="翻译"))
    with caplog.at_level("INFO", logger=chat_ws.__name__):
        await processor_loop(session, CURRENT, asyncio.Queue(), 0)
    assert captures
    assert len(session.history) == len(original) + 1
    assert session.history[:-2] == original[:-1]
    assert any(definitions)
    assert all(tokens([*messages, tools]) <= BUDGET for messages, tools in zip(sent_envelopes, definitions, strict=True))
    for rows in captures:
        messages = envelope(rows)
        assert tokens(messages) <= BUDGET
        assert next(row for row in rows if row["role"] != "system")["role"] == "user"
        users = [row for row in rows if row["role"] == "user"]
        assert users[-1]["content"].endswith(original[-1]["content"])
        old_kept = [row for row in rows if row in original[:-1]]
        assert old_kept == original[len(original) - 1 - len(old_kept):-1]
        assert SYSTEM in messages[0]["content"]
        looked_up = any(row["role"] == "tool" for row in rows)
        assert sum(TAIL_REMINDER_HEADER in (row["content"] or "") for row in messages) == 1 + looked_up
    if kind == "short":
        # Word for word as it was; the running message only got its number.
        baseline = [*original[:-1], {**original[-1], "id": 1}]
        *before, notes, asked = captures[0]
        assert before == baseline[:-1] and notes["role"] == "system"
        assert {**asked, "content": said(asked["content"])} == baseline[-1]
        assert getattr(session.turn_execution, "dropped_history_messages", 0) == 0
    else:
        assert getattr(session.turn_execution, "dropped_history_messages", 0) > 0
        assert "budget=32000" in caplog.text
    results = [row["content"] for row in captures[-1] if row["role"] == "tool"]
    if kind == "web":
        assert results == [web_result_text("条件", WEB)]
    if kind == "recall":
        assert results == [recalled.block]
    if kind == "refresh":
        assert len(captures) == 3
        assert len(results) == 1 and len(results[0]) < len(recalled.block)


def test_results_yield_only_after_all_old_history_and_the_oldest_first():
    old, current = history()[:-1], history()[-1:]
    turn = [*current, *tool_exchange("recall_memory", "{}", memory(3000).block, "a"), *searched("条件", WEB)]

    def trimmed(budget):
        kept, dropped = trim_request_history(
            old, turn, SYSTEM, "", deepseek_service.build_persona_messages, budget,
        )
        return shorten_tool_results(kept, tokens(envelope(kept)) - budget), dropped

    roomy, dropped = trimmed(BUDGET)
    assert 0 < dropped < len(old) and roomy[-len(turn):] == turn
    tight, dropped = trimmed(5000)
    assert dropped == len(old) and tokens(envelope(tight)) <= 5000
    assert len(tight[2]["content"]) < len(turn[2]["content"])
    assert [tight[0], tight[-1]] == [turn[0], turn[-1]]


def test_a_result_shorter_than_the_cut_note_is_left_alone():
    turn = [{"role": "user", "content": CURRENT}, *tool_exchange("try_conditions", "{}", "ok")]
    assert shorten_tool_results(turn, 5000) == turn


def test_what_goes_back_to_the_provider_counts_toward_the_budget():
    bare = tool_exchange("web_search", "{}", "result")
    carried = [{**bare[0], "reasoning_content": _sized_text(2000)}, bare[1]]
    assert tokens(carried) - tokens(bare) >= 2000


async def test_current_content_over_budget_logs_warning(isolated_store, monkeypatch, caplog):
    session = await new_session()
    overbudget_text = _sized_text(33000, "あ" * 10)
    session.history = [{"role": "user", "content": overbudget_text}]
    suppress_auto_title(monkeypatch)
    patch_pipeline(monkeypatch, "translate_with_provider", AsyncMock(return_value="翻译"))
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=SYSTEM))
    captures = []

    async def capture(self, **kwargs):
        captures.append(kwargs["active_history"])
        yield {"content": "", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", capture)
    with caplog.at_level("WARNING", logger=chat_ws.__name__):
        await processor_loop(session, session.history[0]["content"], asyncio.Queue(), 0)
    assert captures[0][-1]["content"].endswith(overbudget_text)
    assert "budget=32000" in caplog.text
    assert "あ" * 10 not in caplog.text


def test_custom_message_builder_envelope_is_counted():
    def builder(rows, summary, system):
        return [{"role": "system", "content": _sized_text(6000, "人")}] + rows

    rows = history()
    kept, _ = trim_request_history(rows[:-1], rows[-1:], SYSTEM, "", builder, BUDGET)
    assert tokens(envelope(kept, builder=builder)) <= BUDGET
    assert kept[0]["role"] == "user"
