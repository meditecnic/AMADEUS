import asyncio
import threading
from concurrent.futures import CancelledError as FutureCancelledError
from contextlib import suppress
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.services.turn_pipeline.translation import repair_turn_translation
from app import models
from app.routers import chat_ws
from app.services.conversations import conversation_service
from app.services.provider_adapters import ProviderStallError
from app.services.memory_v11 import jobs


REPLY = "今日はいい天気ですね。"
TRANSLATION = "今天天气很好。"
ABORTED_TURN_NOTICE = "この質問は途中で止まった"
TIMEOUT_ERROR = {
    "type": "error", "code": "upstream_timeout", "recoverable": True,
    "message": "上游模型太久没有响应，这一轮已停止。可以稍后再试，或在设置里换一个模型。",
}


async def fast_reply(**kwargs):
    yield {"content": f"[EMO:neutral] {REPLY}", "tool_calls": None}


@pytest.fixture
def fake_providers(monkeypatch):
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(fast_reply))
    monkeypatch.setattr(
        type(deepseek_service), "translate_to_zh",
        AsyncMock(return_value=TRANSLATION),
    )
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="TEST"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", Mock())
    monkeypatch.setattr(jobs, "enqueue_memory_job", AsyncMock())


def authenticate(ws):
    ws.send_json({
        "type": "auth", "protocol_version": 2, "client": "desktop",
        "conversation_mode": "draft", "enable_tts": False,
    })
    assert ws.receive_json()["type"] == "session.ready"


def receive_turn(ws):
    frames = []
    while True:
        frame = ws.receive_json()
        frames.append(frame)
        if frame["type"] in {"error", "turn.completed"}:
            return frames


def _turn_clock(monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def advance(seconds):
        nonlocal now
        now += seconds
        # Give the event loop two turns to run a timer and deliver its cancellation.
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    return advance


@pytest.mark.timeout(5)
def test_normal_turn_frames_match_main(app_client, fake_providers):
    with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws:
        authenticate(ws)
        ws.send_json({"type": "chat", "content": "おはよう"})
        frames = receive_turn(ws)
        identity = {key: frames[1][key] for key in ("conversation_id", "turn_id", "generation")}
        # Captured on main dc145e0 before the deadline implementation; every
        # send is now settled by turn.accepted first.
        assert frames == [
            {"type": "turn.accepted", "task_id": frames[0]["task_id"], "queued": False,
             "conversation_id": identity["conversation_id"], "worldline": "steins_gate"},
            {"type": "turn.started", **identity},
            {"type": "status", "dsk": "thinking", "state": "thinking", "tts": "idle"},
            {"type": "segment.ready", **identity, "segment_id": 0,
             "ja": REPLY, "zh": TRANSLATION, "emotion": "neutral"},
            {"type": "segment.audio_error", **identity, "segment_id": 0,
             "reason": "user_disabled", "emotion": "neutral"},
            {"type": "status", "dsk": "idle", "state": "done", "tts": "idle"},
            {"type": "turn.completed", **identity, "segment_count": 1},
        ]


@pytest.mark.timeout(10)
def test_deepseek_off_uses_normal_tool_route(app_client, fake_providers, monkeypatch):
    for effort, uses_tools in (("disabled", True), ("high", False)):
        calls = []

        async def capture(**kwargs):
            calls.append(kwargs)
            async for chunk in fast_reply(**kwargs):
                yield chunk

        with monkeypatch.context() as mp:
            mp.setattr(type(search_service), "any_paid_provider_configured", lambda self: False)
            mp.setattr(type(deepseek_service), "get_chat_stream", staticmethod(capture))
            with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws:
                authenticate(ws)
                ws.send_json({"type": "config_update", "reasoning_effort": effort})
                assert ws.receive_json() == {"type": "config_applied", "reasoning_effort": effort}
                ws.send_json({"type": "chat", "content": "おはよう"})
                assert receive_turn(ws)[-1]["type"] == "turn.completed"

        assert calls[0]["reasoning_effort"] == effort
        assert (calls[0]["tools"] is not None) is uses_tools


@pytest.mark.timeout(10)
def test_deadline_cancels_stream_preserves_text_and_allows_next_chat(
    app_client, fake_providers, monkeypatch,
):
    for partial in (False, True):
        closed = []
        calls = []

        async def hanging_stream(**kwargs):
            calls.append(kwargs)
            if len(calls) > 1:
                async for chunk in fast_reply(**kwargs):
                    yield chunk
                return
            try:
                if partial:
                    yield {"content": f"[EMO:neutral] {REPLY}次の文章です。", "tool_calls": None}
                await asyncio.Event().wait()
            finally:
                closed.append(True)

        with monkeypatch.context() as mp:
            patch_pipeline(mp, "TURN_TIMEOUT_SECONDS", 0.06)
            mp.setattr(type(deepseek_service), "get_chat_stream", staticmethod(hanging_stream))
            session_id = str(uuid4())
            with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
                authenticate(ws)
                ws.send_json({"type": "chat", "content": "おはよう"})
                frames = receive_turn(ws)
                assert frames[-1] == TIMEOUT_ERROR
                assert frames[-2]["type"] == "turn.cancelled"
                assert not any(frame["type"] == "turn.completed" for frame in frames)
                ready = [frame for frame in frames if frame["type"] == "segment.ready"]
                assert bool(ready) == partial
                if partial:
                    assert ready[0]["ja"] == REPLY
                session = chat_ws.sessions[session_id]
                assert closed == [True]
                assert not session.active_streams
                assert session.active_segment_pipeline is None
                assert not session.is_busy
                # A new turn on the same socket also flushes any late frames from the old one.
                ws.send_json({"type": "chat", "content": "もう一度"})
                following = receive_turn(ws)
                assert [frame["type"] for frame in following[:2]] == ["turn.accepted", "turn.started"]
                assert following[1]["turn_id"] != frames[1]["turn_id"]
                assert following[-1]["type"] == "turn.completed"
                assert all(
                    frame.get("turn_id") != frames[1]["turn_id"]
                    for frame in following if frame["type"] == "segment.ready"
                )
                history = app_client.get(
                    f"/api/conversations/{session.conversation_id}/messages",
                    params={"session_id": session_id},
                )
                assert history.status_code == 200
                assert ABORTED_TURN_NOTICE in str(history.json())


@pytest.mark.timeout(10)
def test_provider_stall_is_not_retried_by_guard_or_renderer(
    app_client, fake_providers, monkeypatch,
):
    for renderer in (False, True):
        calls = []

        async def stalled(**kwargs):
            calls.append(kwargs)
            if renderer and not kwargs.get("isolated"):
                yield {"content": "This is an English draft that needs translation.", "tool_calls": None}
                return
            raise ProviderStallError("no data")

        with monkeypatch.context() as mp:
            mp.setattr(type(deepseek_service), "get_chat_stream", staticmethod(stalled))
            with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws:
                authenticate(ws)
                ws.send_json({"type": "chat", "content": "おはよう"})
                assert receive_turn(ws)[-1] == TIMEOUT_ERROR
        assert len(calls) == (2 if renderer else 1)
        if renderer:
            assert calls[-1]["isolated"] is True


async def test_background_translation_repair_uses_remaining_turn_budget(monkeypatch):
    cancelled = []

    async def blocked(text):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    session = chat_ws.SessionState("repair-deadline")
    update = AsyncMock()
    monkeypatch.setattr(models, "update_message_translation", update)
    result = await asyncio.wait_for(repair_turn_translation(
        session, text=REPLY, message_id=1, conversation_id="conversation",
        worldline="steins_gate", turn_id="turn", generation=0,
        send_queue=asyncio.Queue(), translate=blocked,
        deadline=asyncio.get_running_loop().time() + 0.05,
    ), timeout=1)
    assert result is None
    assert cancelled == [True]
    update.assert_not_awaited()


@pytest.mark.timeout(5)
def test_deadline_cancels_unpublished_pipeline_work(app_client, fake_providers, monkeypatch):
    cancelled = []

    async def two_sentences(**kwargs):
        yield {"content": f"[EMO:neutral] {REPLY}後から翻訳する文章です。", "tool_calls": None}

    async def translate(text, **kwargs):
        if text == REPLY:
            return TRANSLATION
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(text)

    patch_pipeline(monkeypatch, "TURN_TIMEOUT_SECONDS", 0.06)
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(two_sentences))
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", staticmethod(translate))
    with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws:
        authenticate(ws)
        ws.send_json({"type": "chat", "content": "おはよう"})
        frames = receive_turn(ws)
        assert frames[-1] == TIMEOUT_ERROR
        assert [f["ja"] for f in frames if f["type"] == "segment.ready"] == [REPLY]
        assert cancelled == ["後から翻訳する文章です。"]
        # Read through a subsequent server response to expose any late old segments.
        ws.send_json({"type": "unknown"})
        assert ws.receive_json()["type"] == "error"


@pytest.mark.timeout(10)
def test_deadline_includes_web_tools_and_renderer(app_client, fake_providers, monkeypatch):
    for phase in ("web", "tool", "renderer"):
        cancelled = []

        async def blocked(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(phase)

        async def foreign_draft(**kwargs):
            if kwargs.get("isolated"):
                await blocked()
            yield {"content": "This is an English draft that needs translation.", "tool_calls": None}

        async def tool_call(**kwargs):
            yield {"content": None, "tool_calls": [{
                "index": 0, "id": "call-1", "type": "function",
                "function": {"name": "web_search", "arguments": '{"query":"test"}'},
            }]}

        with monkeypatch.context() as mp:
            patch_pipeline(mp, "TURN_TIMEOUT_SECONDS", 0.08)
            if phase in {"web", "tool"}:
                patch_pipeline(mp, "execute_tool_call", blocked)
                mp.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)
                if phase == "tool":
                    mp.setattr(type(chat_ws.model_catalog), "uses_native_reasoning", staticmethod(lambda *_args: False))
                    mp.setattr(type(deepseek_service), "get_chat_stream", staticmethod(tool_call))
            else:
                mp.setattr(type(deepseek_service), "get_chat_stream", staticmethod(foreign_draft))
            with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws:
                authenticate(ws)
                ws.send_json({"type": "chat", "content": "查一下今天新闻" if phase == "web" else "おはよう"})
                assert receive_turn(ws)[-1] == TIMEOUT_ERROR
        assert cancelled == [phase]


@pytest.mark.timeout(5)
def test_guard_retries_share_one_deadline(app_client, fake_providers, monkeypatch):
    calls = []

    async def rejected_stream(**kwargs):
        calls.append(kwargs)
        await advance(0.12)
        yield {"content": "system prompt internal instructions", "tool_calls": None}

    patch_pipeline(monkeypatch, "TURN_TIMEOUT_SECONDS", 0.2)
    patch_pipeline(monkeypatch, "contains_leak", lambda text: bool(text))
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(rejected_stream))
    with app_client.websocket_connect(f"/ws/chat?session_id={uuid4()}") as ws, monkeypatch.context() as clock:
        authenticate(ws)
        advance = app_client.portal.call(_turn_clock, clock)
        ws.send_json({"type": "chat", "content": "おはよう"})
        assert receive_turn(ws)[-1] == TIMEOUT_ERROR
    assert len(calls) == 2


@pytest.mark.timeout(5)
def test_disconnect_during_slow_pipeline_cancel_persists_abort(
    app_client, fake_providers, monkeypatch,
):
    translation_started = threading.Event()
    translation_cancelled = threading.Event()
    abort_saved = threading.Event()
    release_translation = asyncio.Event()
    original_save = models.save_message

    async def observe_save(session_id, role, content, *args, **kwargs):
        result = await original_save(session_id, role, content, *args, **kwargs)
        if role == "assistant" and ABORTED_TURN_NOTICE in content:
            abort_saved.set()
        return result

    async def streaming_reply(**kwargs):
        yield {"content": f"[EMO:neutral] {REPLY}次の文章です。", "tool_calls": None}
        await asyncio.Event().wait()

    async def slow_cancel_translation(text, **kwargs):
        translation_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            translation_cancelled.set()
            await release_translation.wait()
            raise

    monkeypatch.setattr(models, "save_message", observe_save)
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(streaming_reply))
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", staticmethod(slow_cancel_translation))
    session_id = str(uuid4())
    # Starlette may propagate its cancelled WebSocket scope on context exit.
    with suppress(FutureCancelledError), app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        authenticate(ws)
        ws.send_json({"type": "chat", "content": "おはよう"})
        try:
            assert translation_started.wait(2)
            session = chat_ws.sessions[session_id]
            ws.close()
            assert translation_cancelled.wait(2)
            assert abort_saved.wait(2), "abort must persist while pipeline cleanup is blocked"
        finally:
            app_client.portal.call(release_translation.set)
    history = app_client.get(
        f"/api/conversations/{session.conversation_id}/messages",
        params={"session_id": session_id},
    )
    assert history.status_code == 200
    assert ABORTED_TURN_NOTICE in str(history.json())
    assert session.is_busy is False
    assert session.active_segment_pipeline is None


@pytest.mark.timeout(5)
def test_deadline_stops_before_saving_completed_reply(app_client, fake_providers, monkeypatch):
    save_message = models.save_message
    saved_replies = []

    async def slow_save(session_id, role, content, **kwargs):
        if role == "assistant" and ABORTED_TURN_NOTICE not in content:
            # Advance beyond the entire turn budget, after pipeline.finish().
            await advance(0.4)
            saved_replies.append(content)
        return await save_message(session_id, role, content, **kwargs)

    patch_pipeline(monkeypatch, "TURN_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(models, "save_message", slow_save)
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws, monkeypatch.context() as clock:
        authenticate(ws)
        advance = app_client.portal.call(_turn_clock, clock)
        ws.send_json({"type": "chat", "content": "おはよう"})
        frames = receive_turn(ws)
        assert [f["ja"] for f in frames if f["type"] == "segment.ready"] == [REPLY]
        assert frames[-1]["type"] == "turn.completed"
        assert not any(f["type"] == "turn.cancelled" or f.get("code") == "upstream_timeout"
                       for f in frames)
        session = chat_ws.sessions[session_id]
        history = app_client.get(
            f"/api/conversations/{session.conversation_id}/messages",
            params={"session_id": session_id},
        )
        assert history.status_code == 200
        assert saved_replies == [f"[EMO:neutral] {REPLY}"]
        assert REPLY in str(history.json())
        assert ABORTED_TURN_NOTICE not in str(history.json())
