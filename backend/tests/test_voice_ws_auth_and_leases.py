import asyncio
import json

import pytest
from starlette.websockets import WebSocket, WebSocketState

from app.routers import chat_ws, voice_ws
from app.services import data_relocation, data_startup
from app.services.session_manager import SessionCoordinator


@pytest.mark.asyncio
async def test_replaced_voice_late_frame_exits_and_keeps_new_lease(monkeypatch):
    coordinator = SessionCoordinator()
    monkeypatch.setattr(voice_ws, "session_coordinator", coordinator)
    monkeypatch.setattr(chat_ws, "sessions", {})

    async def load(self):
        return None

    async def accept(socket):
        await socket.accept()
        return True

    monkeypatch.setattr(chat_ws.SessionState, "load_from_db", load)
    monkeypatch.setattr("app.security.local_transport.accept_local_websocket", accept)
    sockets, queues, tasks, sent_lists, pongs = [], [], [], [], []
    for _ in range(2):
        queue: asyncio.Queue = asyncio.Queue()
        sent: list[dict] = []
        pong_seen = asyncio.Event()

        async def send(message, sent=sent, pong_seen=pong_seen):
            sent.append(message)
            if message.get("type") == "websocket.send" and message.get("text"):
                if json.loads(message["text"]).get("type") == "pong":
                    pong_seen.set()

        socket = WebSocket({"type": "websocket", "query_string": b"session_id=late182"}, queue.get, send)
        await queue.put({"type": "websocket.connect"})
        await queue.put({"type": "websocket.receive", "text": json.dumps({"type": "ping"})})
        sockets.append(socket)
        queues.append(queue)
        sent_lists.append(sent)
        pongs.append(pong_seen)
        tasks.append(asyncio.create_task(voice_ws.websocket_voice_endpoint(socket)))
        await asyncio.wait_for(pong_seen.wait(), timeout=5.0)
    try:
        assert sockets[0].application_state == WebSocketState.DISCONNECTED
        await queues[0].put({"type": "websocket.receive", "text": json.dumps({"type": "ping"})})
        await asyncio.wait_for(tasks[0], timeout=5.0)  # Late frame on replaced socket exits cleanly.
        # Replacement connection still owns the live lease and responds to ping without closing.
        pongs[1].clear()
        await queues[1].put({"type": "websocket.receive", "text": json.dumps({"type": "ping"})})
        await asyncio.wait_for(pongs[1].wait(), timeout=5.0)
        assert not tasks[1].done()
        assert not any(msg.get("type") == "websocket.close" for msg in sent_lists[1])
    finally:
        await queues[1].put({"type": "websocket.disconnect", "code": 1000})
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def test_voice_rejects_before_loading_database(app_client, monkeypatch):
    async def unexpected_load(self):
        pytest.fail("voice loaded history before checking admission")

    monkeypatch.setattr(chat_ws.SessionState, "load_from_db", unexpected_load)
    for code in ("data_unavailable", "data_relocating", "invalid_worldline"):
        path = "/ws/voice?session_id=voice-admission"
        with monkeypatch.context() as mp:
            if code == "data_unavailable":
                mp.setattr(data_startup, "available", lambda: False)
            elif code == "data_relocating":
                app_client.portal.call(data_relocation.begin)
            else:
                path += "&worldline=unsupported"
            try:
                with app_client.websocket_connect(path) as ws:
                    error = ws.receive_json()
                    assert (error["type"], error["code"]) == ("voice.error", code)
                    assert ws.receive()["type"] == "websocket.close"
            finally:
                if code == "data_relocating":
                    app_client.portal.call(data_relocation.abort)


def test_voice_closes_on_unauthenticated_audio(app_client):
    for frame in ("voice.start", "voice.commit", b"pcm"):
        with app_client.websocket_connect("/ws/voice?session_id=voice-unauthenticated") as ws:
            if isinstance(frame, bytes):
                ws.send_bytes(frame)
            else:
                ws.send_json({"type": frame})
            error = ws.receive_json()
            assert (error["type"], error["code"]) == ("voice.error", "unauthorized")
            assert ws.receive()["type"] == "websocket.close"
