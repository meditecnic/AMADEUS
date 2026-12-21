"""Offline request captures for dispatch 182; no model or TTS calls."""

import asyncio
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
from app.services.llm_interface import TAIL_REMINDER_HEADER, build_stream_messages, is_web_evidence
from app.services.memory_v11.recall import RecallGroup, RecallResult, serialize_ranked_result
from app.services.prompt_compiler import render_tail_reminder
from app.services.turn_tool_orchestrator import (
    MEMORY_SECOND_TURN_NOTE,
    ToolBatchOutcome,
    prepare_second_round_payload,
    request_envelope_tokens,
    web_evidence_message,
)
from foreground_gates import create_selected
from app.services.turn_pipeline.session_state import SessionState

BUDGET = 32000
CURRENT = "今の質問をそのまま残して。"
SYSTEM = "PERSONA BIBLE v1\nシステム原文\nWORKING CONTEXT\n圧縮摘要"
WEB = [("web_search", "証拠の原文" + "e" * 3200)]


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


@pytest.mark.parametrize("kind", ["first", "short", "routed", "web_second", "recall", "refresh"])
async def test_processor_request_budget(isolated_store, monkeypatch, caplog, kind):
    import app.services.turn_tool_orchestrator as orchestrator

    session = await new_session()
    session.history = history(kind != "short")
    original = deepcopy(session.history)
    captures = []
    sent_envelopes = []
    suppress_auto_title(monkeypatch)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=SYSTEM))
    if kind == "routed":
        router = AsyncMock(return_value={"search_query": CURRENT.rstrip("。")})
        monkeypatch.setattr(type(deepseek_service), "complete_json", staticmethod(router))
    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: kind == "routed")
    if kind in {"web_second", "recall", "refresh"}:
        monkeypatch.setattr(type(chat_ws.model_catalog), "uses_native_reasoning", staticmethod(lambda *_args: False))
    patch_pipeline(monkeypatch, "execute_tool_call", AsyncMock(return_value=WEB[0][1]))
    monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 1000)
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    recalled = memory()
    if kind == "refresh":
        # Fill the closed-tools envelope up to the budget. A leak retry adds
        # its own system instruction and must re-budget Memory as well.
        effective = SYSTEM
        tail = {"role": "system", "content": render_tail_reminder()}
        empty_memory = {"role": "system", "content": memory(0).block + "\n" + MEMORY_SECOND_TURN_NOTE}
        base = tokens(envelope([original[-1], empty_memory, tail], effective))
        recalled = memory((BUDGET - base) // 2)
    if kind != "routed":
        monkeypatch.setattr(orchestrator, "apply_v11_tool_batch", AsyncMock(return_value=ToolBatchOutcome(
            status="ok", recall_result=recalled if kind in {"recall", "refresh"} else None,
        )))
    monkeypatch.setattr(orchestrator, "refresh_candidates_for_send", AsyncMock(return_value=recalled))

    async def capture(self, **kwargs):
        rows = kwargs["active_history"]
        # Persistence may assign the current user ID; budgeting must leave the
        # complete stored history and all previous message text untouched.
        assert len(session.history) == len(original)
        assert session.history[:-1] == original[:-1]
        captures.append(deepcopy(rows))
        sent_envelopes.append(envelope(rows, kwargs["system_prompt"]))
        if len(captures) == 1 and kind in {"web_second", "recall", "refresh"}:
            if kind == "web_second":
                session.turn_execution.web_results.extend(WEB)
            yield {"content": None, "tool_calls": [{"index": 0, "id": "budget182",
                   "type": "function", "function": {"name": "web_search", "arguments": "{}"}}]}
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
    assert all(tokens(messages) <= BUDGET for messages in sent_envelopes)
    for rows in captures:
        messages = envelope(rows)
        assert tokens(messages) <= BUDGET
        assert rows[0]["role"] == "user"
        users = [row for row in rows if row["role"] == "user" and not is_web_evidence(row)]
        assert users[-1]["content"] == original[-1]["content"]
        old_kept = [row for row in rows if row in original[:-1]]
        assert old_kept == original[len(original) - 1 - len(old_kept):-1]
        assert SYSTEM in messages[0]["content"]
        assert sum(TAIL_REMINDER_HEADER in row["content"] for row in messages) == 1
    if kind == "short":
        baseline = deepcopy(original)
        assert captures[0][:-1] == baseline
        assert envelope(captures[0]) == envelope(baseline + [captures[0][-1]])
        assert getattr(session.turn_execution, "dropped_history_messages", 0) == 0
    else:
        assert getattr(session.turn_execution, "dropped_history_messages", 0) > 0
        assert "budget=32000" in caplog.text
    if kind in {"routed", "web_second"}:
        evidence = [(CURRENT.rstrip("。"), WEB[0][1])] if kind == "routed" else WEB
        assert web_evidence_message(evidence) in captures[-1]
    if kind in {"recall", "refresh"}:
        assert {"role": "system", "content": recalled.block + "\n" + MEMORY_SECOND_TURN_NOTE} in captures[1]
    if kind == "refresh":
        assert len(captures) == 3
        assert recalled.block not in "".join(row["content"] for row in captures[-1])


def test_memory_yields_only_after_all_old_history():
    old = history()
    recalled = memory(3000)
    full = old + [{"role": "system", "content": recalled.block + "\n" + MEMORY_SECOND_TURN_NOTE}]
    assert tokens(envelope(full)) > BUDGET
    payload = prepare_second_round_payload(old, recalled, system_prompt=SYSTEM)
    assert payload.status == "ok"
    assert payload.result.records == recalled.records
    assert tokens(envelope(payload.history)) <= BUDGET
    assert old == history()
    tight = prepare_second_round_payload(old, recalled, input_budget=5000, system_prompt=SYSTEM)
    assert tight.history[0] == old[-1]
    assert len([row for row in tight.history if row["role"] != "system"]) == 1
    assert len(tight.result.records) < len(recalled.records)
    assert tokens(envelope(tight.history)) <= 5000


def test_current_content_over_budget_preserves_evidence():
    current = [{"role": "user", "content": _sized_text(33000, "あ" * 10)}]
    payload = prepare_second_round_payload(current, memory(), WEB, system_prompt=SYSTEM)
    assert payload.reason == "input_budget"
    assert payload.history[0] == current[0]
    assert web_evidence_message(WEB) in payload.history


async def test_current_content_over_budget_logs_warning(isolated_store, monkeypatch, caplog):
    session = await new_session()
    overbudget_text = _sized_text(33000, "あ" * 10)
    session.history = [{"role": "user", "content": overbudget_text}]
    suppress_auto_title(monkeypatch)
    patch_pipeline(monkeypatch, "translate_with_provider", AsyncMock(return_value="翻译"))
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=SYSTEM))
    patch_pipeline(monkeypatch, "should_force_search", lambda text: False)
    captures = []

    async def capture(self, **kwargs):
        captures.append(kwargs["active_history"])
        yield {"content": "", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", capture)
    with caplog.at_level("WARNING", logger=chat_ws.__name__):
        await processor_loop(session, session.history[0]["content"], asyncio.Queue(), 0)
    assert captures[0][0]["content"] == overbudget_text
    assert "budget=32000" in caplog.text
    assert "あ" * 10 not in caplog.text


def test_custom_message_builder_envelope_is_counted():
    def builder(rows, summary, system):
        return [{"role": "system", "content": _sized_text(6000, "人")}] + rows

    payload = prepare_second_round_payload(history(), memory(), system_prompt=SYSTEM, message_builder=builder)
    assert tokens(envelope(payload.history, builder=builder)) <= BUDGET
    assert payload.history[0]["role"] == "user"
