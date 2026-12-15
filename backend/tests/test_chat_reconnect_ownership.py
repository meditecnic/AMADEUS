"""Dispatch 76: real sockets share a session, but own their active turns."""

import asyncio
from contextlib import ExitStack
import threading
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.domain.segments import SegmentPipeline
from app import models
from app.routers import chat_ws, voice_ws
from app.services.session_manager import cancel_inflight
from app.services.turn_pipeline.session_state import SessionState

REPLY = "次の回答は正常に完了したわ。"
ABORTED_TURN_NOTICE = "この質問は途中で止まった"


class GatedProvider:
    def __init__(self):
        self.started = [threading.Event() for _ in range(2)]
        self.release = [threading.Event() for _ in range(2)]
        self.cancelled = [threading.Event() for _ in range(2)]
        self.captured: list[dict] = []
        self.calls = 0

    async def get_chat_stream(self, **kwargs):
        index = self.calls
        self.calls += 1
        self.captured.append(dict(kwargs))
        self.started[index].set()
        try:
            while not self.release[index].is_set():
                await asyncio.sleep(0.005)
            yield {"content": REPLY, "tool_calls": None}
        except asyncio.CancelledError:
            self.cancelled[index].set()
            raise

    async def translate_to_zh(self, text, api_key=None):
        return "正常回复"

    async def compress_history(self, history, api_key=None, old_summary=""):
        return old_summary


def auth(ws, **overrides):
    frame = {"type": "auth", "client": "desktop", "protocol_version": 2, "enable_tts": False}
    frame.update(overrides)
    ws.send_json(frame)
    return receive_until(ws, "session.ready")[-1]


def receive_until(ws, kind):
    frames = []
    while True:
        frame = ws.receive_json()
        frames.append(frame)
        assert frame["type"] not in {"error", "turn.cancelled"}, frame
        if frame["type"] == kind:
            return frames


def rows(client, session_id, conversation_id):
    response = client.get(
        f"/api/conversations/{conversation_id}/messages",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.timeout(15)
def test_real_reconnect_cancels_old_turn_once_and_old_disconnect_keeps_new_turn(app_client, monkeypatch):
    provider = GatedProvider()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    cancelled_pipelines = []
    original_cancel = SegmentPipeline.cancel

    async def record_cancel(self, *args, **kwargs):
        cancelled_pipelines.append(self.identity.turn_id)
        return await original_cancel(self, *args, **kwargs)

    monkeypatch.setattr(SegmentPipeline, "cancel", record_cancel)
    session_id = f"real-reconnect-{uuid4()}"
    with ExitStack() as sockets:
        old_socket = sockets.enter_context(ExitStack())
        a = old_socket.enter_context(app_client.websocket_connect(f"/ws/chat?session_id={session_id}"))
        auth(a)
        a.send_json({"type": "chat.send", "content": "一問目"})
        started = receive_until(a, "turn.started")[-1]
        cid, old_turn = started["conversation_id"], started["turn_id"]
        assert provider.started[0].wait(3)

        b = sockets.enter_context(app_client.websocket_connect(f"/ws/chat?session_id={session_id}"))
        auth(b, conversation_mode="history", conversation_id=cid)
        assert provider.cancelled[0].wait(3)
        assert cancelled_pipelines == [old_turn]
        assert sum(ABORTED_TURN_NOTICE in row["content"] for row in rows(app_client, session_id, cid)) == 1

        b.send_json({"type": "chat.send", "content": "二問目"})
        assert provider.started[1].wait(3)
        old_socket.close()  # Wait until A's reader finally has finished.
        assert not provider.cancelled[1].is_set()
        provider.release[1].set()
        frames = receive_until(b, "turn.completed")
        assert not any(frame["type"] == "turn.cancelled" for frame in frames)
        assert "".join(frame["ja"] for frame in frames if frame["type"] == "segment.ready") == REPLY
        history = rows(app_client, session_id, cid)
        assert [row["role"] for row in history] == ["user", "assistant", "user", "assistant"]
        assert sum(ABORTED_TURN_NOTICE in row["content"] for row in history) == 1
        assert history[-1]["content"].endswith(REPLY)


@pytest.mark.timeout(15)
def test_failed_auth_and_disconnect_do_not_cancel_another_connections_turn(
    app_client, monkeypatch, isolated_provider_credentials
):
    provider = GatedProvider()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    session_id = f"failed-auth-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as a:
        auth(a)
        a.send_json({"type": "chat.send", "content": "一問目"})
        cid = receive_until(a, "turn.started")[-1]["conversation_id"]
        assert provider.started[0].wait(3)
        isolated_provider_credentials.delete("deepseek")
        with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as b:
            b.send_json({"type": "auth", "protocol_version": 2})
            error = b.receive_json()
            assert error["type"] == "error"
            assert "API Key" in error["message"]
        assert not provider.cancelled[0].is_set()
        provider.release[0].set()
        frames = receive_until(a, "turn.completed")
        assert "".join(frame["ja"] for frame in frames if frame["type"] == "segment.ready") == REPLY
        history = rows(app_client, session_id, cid)
        assert history[-1]["content"].endswith(REPLY)
        assert not any(ABORTED_TURN_NOTICE in row["content"] for row in history)


@pytest.mark.timeout(15)
def test_chat_disconnect_preserves_real_voice_owned_turn(app_client, monkeypatch):
    provider = GatedProvider()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    monkeypatch.setattr(
        type(voice_ws.speech_service), "transcribe_pcm", AsyncMock(return_value=("一問目", "neutral", 0.9))
    )
    session_id = f"voice-owner-{uuid4()}"
    cid = app_client.post(
        "/api/conversations", json={"session_id": session_id, "worldline": "steins_gate"}
    ).json()["id"]
    with ExitStack() as sockets:
        chat_socket = sockets.enter_context(ExitStack())
        chat = chat_socket.enter_context(app_client.websocket_connect(f"/ws/chat?session_id={session_id}"))
        auth(chat, conversation_mode="history", conversation_id=cid)
        voice = sockets.enter_context(app_client.websocket_connect(f"/ws/voice?session_id={session_id}"))
        voice.send_json({"type": "auth"})
        receive_until(voice, "voice.ready")
        voice.send_json({"type": "voice.start", "sample_rate": 16000, "channels": 1})
        voice.send_bytes(b"\0" * 16000)
        voice.send_json({"type": "voice.commit"})
        assert provider.started[0].wait(3)
        chat_socket.close()
        assert not provider.cancelled[0].is_set()
        provider.release[0].set()
        frames = receive_until(voice, "turn.completed")
        assert "".join(frame["ja"] for frame in frames if frame["type"] == "segment.ready") == REPLY
        assert rows(app_client, session_id, cid)[-1]["content"].endswith(REPLY)


@pytest.mark.timeout(15)
def test_tts_debug_records_owner_and_disconnect_cancels_own_task(app_client, monkeypatch):
    started = threading.Event()
    cancelled = threading.Event()

    async def blocked_tts(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(chat_ws, "run_tts_pipeline", blocked_tts)
    session_id = f"debug-owner-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        auth(ws)
        ws.send_json({"type": "tts_debug", "content": "日本語の試験よ。", "emotion": "neutral"})
        assert started.wait(3)
    assert cancelled.wait(3)


async def test_cancel_inflight_clears_task_and_connection_owner():
    session = SessionState("clear-owner")
    session.active_task = asyncio.create_task(asyncio.Event().wait())
    session.active_task_connection_id = "connection-id"
    session.is_busy = True
    assert await cancel_inflight(session) == 1
    assert session.active_task is None
    assert session.active_task_connection_id is None
    assert session.is_busy is False


async def test_cancel_preserves_replacement_turn_and_its_streams():
    session = SessionState("cancel-replacement")
    started = asyncio.Event()
    replacement = None
    stream = AsyncMock()

    def replace():
        nonlocal replacement
        replacement = asyncio.create_task(asyncio.Event().wait())
        session.active_task = replacement
        session.active_task_connection_id = "new-owner"
        session.is_busy = True
        session.active_streams = {stream}

    async def original():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            asyncio.get_running_loop().call_soon(replace)

    old = asyncio.create_task(original())
    session.active_task = old
    session.active_task_connection_id = "old-owner"
    session.is_busy = True
    await started.wait()
    try:
        assert await cancel_inflight(session) == 1
        assert old.cancelled()
        assert replacement is not None and not replacement.done()
        assert session.active_task is replacement
        assert session.active_task_connection_id == "new-owner"
        assert session.is_busy
        assert session.active_streams == {stream}
        stream.aclose.assert_not_awaited()
    finally:
        if replacement is not None:
            replacement.cancel()
            await asyncio.gather(replacement, return_exceptions=True)


@pytest.mark.timeout(15)
def test_auth_cancel_reloads_history_and_summary_without_resetting_runtime(app_client, monkeypatch):
    provider = GatedProvider()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    # Isolate the auth cancellation path from the lease's socket-close cleanup.
    monkeypatch.setattr(type(chat_ws.session_coordinator), "acquire_lease", staticmethod(AsyncMock()))
    session_id = f"auth-history-{uuid4()}"
    cid = app_client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "identity_mode": "self",
            "provider_id": "deepseek",
            "model_id": "deepseek-v4-pro",
        },
    ).json()["id"]
    with ExitStack() as sockets:
        a = sockets.enter_context(app_client.websocket_connect(f"/ws/chat?session_id={session_id}"))
        auth(a, conversation_mode="history", conversation_id=cid)
        a.send_json({"type": "chat.send", "content": "一問目"})
        assert provider.started[0].wait(3)

        # Persist a summary while turn 1 is active; replacement auth must refresh it + abort notice
        # without clobbering the conversation's provider/model/identity runtime.
        app_client.portal.call(
            models.save_memory_summary,
            session_id,
            "中断後の要約",
            "steins_gate",
            cid,
        )

        b = sockets.enter_context(app_client.websocket_connect(f"/ws/chat?session_id={session_id}"))
        ready = auth(b, conversation_mode="history", conversation_id=cid)
        assert ready["provider_id"] == "deepseek"
        assert ready["model"] == "deepseek-v4-pro"
        database = rows(app_client, session_id, cid)
        assert [row["role"] for row in database] == ["user", "assistant"]
        assert ABORTED_TURN_NOTICE in database[-1]["content"]

        # Next turn on b must see both the refreshed aborted-turn history and the summary.
        b.send_json({"type": "chat.send", "content": "二問目"})
        assert provider.started[1].wait(3)
        provider.release[1].set()
        receive_until(b, "turn.completed")
        second_call = provider.captured[1]
        assert "中断後の要約" in (second_call["memory_summary"] or second_call["system_prompt"])
        assert second_call["model"] == "deepseek-v4-pro"
        assert second_call["api_key"] == "test-provider-credential"
        assert any(ABORTED_TURN_NOTICE in row["content"] for row in second_call["active_history"])
