"""Single-message limits are checked before a chat turn starts."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.routers import chat_ws
from app.services import chat_sessions
from test_chat_ws_turn_queue import receive


def _install_stub_processor(monkeypatch):
    async def process(session, content, send_queue, epoch):
        await send_queue.put((epoch, {"type": "test.processed"}))
        await asyncio.Event().wait()

    processor = AsyncMock(side_effect=process)
    patch_pipeline(monkeypatch, "processor_loop", processor)
    return processor


def _open_ready_ws(app_client, session_id: str):
    ws = app_client.websocket_connect(f"/ws/chat?session_id={session_id}")
    return ws


@pytest.mark.timeout(15)
def test_accepts_8000_code_points(app_client, monkeypatch):
    cases = (
        "字" * 8000,
        " \t\n" + "字" * 8000 + "\n\t ",
        "🙂" * 8000,
    )
    for content in cases:
        processor = _install_stub_processor(monkeypatch)
        session_id = f"message-length-ok-{uuid4()}"
        try:
            with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
                ws.send_json({"type": "auth", "enable_tts": False})
                while True:
                    frame = ws.receive_json()
                    assert frame["type"] != "error", frame
                    if frame["type"] == "session.ready":
                        break
                session = chat_sessions.sessions[session_id]
                ws.send_json({"type": "chat.send", "content": content})
                frames = receive(ws, "test.processed")
                turn = session.turn_queue.active()
                assert turn is not None
                assert [frame["type"] for frame in frames] == ["turn.accepted", "test.processed"]
                assert turn.state.history[-1]["role"] == "user"
                assert turn.state.history[-1]["content"] == content.strip()
                processor.assert_awaited_once()
                assert processor.call_args.args[1] == content.strip()
        finally:
            chat_sessions.sessions.pop(session_id, None)


@pytest.mark.timeout(15)
def test_rejects_over_8000_without_starting_a_turn(app_client, monkeypatch):
    cases = (
        "字" * 8001,
        " 🙂" + "🙂" * 8000 + "\n",
    )
    for content in cases:
        processor = _install_stub_processor(monkeypatch)
        session_id = f"message-length-over-{uuid4()}"
        try:
            with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
                ws.send_json({"type": "auth", "enable_tts": False})
                while True:
                    frame = ws.receive_json()
                    assert frame["type"] != "error", frame
                    if frame["type"] == "session.ready":
                        break
                session = chat_sessions.sessions[session_id]
                ws.send_json({"type": "chat.send", "content": content})
                assert ws.receive_json() == {
                    "type": "error",
                    "code": "send_too_long",
                    "recoverable": True,
                    "message": "消息太长了，请分几次发（上限 8000 字）。",
                }
                assert session.turn_queue.active() is None
                assert not session.turn_queue.turns()
                processor.assert_not_called()

                # The rejected frame leaves this connection ready for a valid message.
                ws.send_json({"type": "chat.send", "content": "短消息"})
                receive(ws, "test.processed")
                processor.assert_awaited_once()
                assert session.turn_queue.active().state.history[-1]["content"] == "短消息"
        finally:
            chat_sessions.sessions.pop(session_id, None)
