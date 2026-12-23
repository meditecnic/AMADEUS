"""Black-box WebSocket chat frame, config, and streaming behavior tests."""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.services.turn_pipeline.session_state import SessionState


class _GatedDeepSeek:
    def __init__(self, *, chunks=None, gate: bool = False):
        self.chunks = chunks or [
            "[EMO:tsundere] あんたなんか、頼んでないわよ！",
            "[EMO:surprised] え、本当に？信じられない…",
        ]
        self.gate = gate
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[dict] = []

    async def get_chat_stream(self, active_history, **kwargs):
        self.calls.append({"active_history": list(active_history), **kwargs})
        if self.gate and len(self.calls) == 1:
            self.started.set()
            await asyncio.to_thread(self.release.wait, 5.0)
        for chunk in self.chunks:
            yield {"content": chunk, "tool_calls": None}

    async def translate_to_zh(self, text, api_key=None, **kwargs):
        return f"译:{text}"

    async def compress_history(self, history, api_key=None, old_summary="", **kwargs):
        return old_summary


class _ScriptedTTS:
    def __init__(self, *, fail_tts: bool = False):
        self.fail_tts = fail_tts

    async def synthesize_async(self, text: str, emotion_tag: str, sovits_url=None, **kwargs):
        return None if self.fail_tts else b"mocked_audio"


def _drain_v2(ws) -> list[dict]:
    frames = []
    for _ in range(100):
        frame = ws.receive_json()
        frames.append(frame)
        if frame.get("type") in {"turn.completed", "turn.cancelled", "error"}:
            return frames
    raise AssertionError(f"v2 turn did not terminate; got {[f.get('type') for f in frames]}")


@pytest.mark.timeout(15)
def test_frame_validation_draft_provider_and_config_guards(
    app_client, isolated_provider_credentials, monkeypatch,
):
    provider = _GatedDeepSeek()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "tts_manager", _ScriptedTTS())

    # 1. Non-object JSON frames recover cleanly without dropping the socket.
    with app_client.websocket_connect(f"/ws/chat?session_id=json182-{uuid4()}") as ws:
        ws.send_json({"type": "auth", "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        for value in ([], 1, "x"):
            ws.send_json(value)
            assert ws.receive_json() == {"type": "error", "message": "数据格式无效"}
        ws.send_json({"type": "auth"})
        assert ws.receive_json() == {"type": "error", "message": "已完成认证，请勿重复操作"}

    # 2. Deprecated 'message' field rejected without disconnecting.
    with app_client.websocket_connect(f"/ws/chat?session_id=deprecated-msg-{uuid4()}") as ws:
        ws.send_json({"type": "auth", "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "chat.send", "message": "hello"})
        err = ws.receive_json()
        assert err["type"] == "error"
        assert "废弃" in err["message"] or "禁止" in err["message"]
        ws.send_json({"type": "chat.send", "content": "hello again"})
        frames = _drain_v2(ws)
        assert any(f.get("type") == "status" and f.get("dsk") == "thinking" for f in frames)

    # 3. Draft auth explicitly selects registered provider + model (does not inherit default).
    isolated_provider_credentials.set("glm", "test-glm-credential")
    with app_client.websocket_connect(f"/ws/chat?session_id=draft-provider-{uuid4()}") as ws:
        ws.send_json({
            "type": "auth",
            "client": "desktop",
            "worldline": "steins_gate",
            "conversation_mode": "draft",
            "provider_id": "glm",
            "model": "glm-5.2",
            "enable_tts": False,
        })
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"
        assert (ready["provider_id"], ready["model"]) == ("glm", "glm-5.2")

    # 4. Invalid conversation.switch preserves current conversation selection.
    sid = f"invalid-switch-{uuid4()}"
    current = app_client.post(
        "/api/conversations", json={"session_id": sid, "worldline": "steins_gate", "title": "Current"},
    ).json()
    with app_client.websocket_connect(f"/ws/chat?session_id={sid}") as ws:
        ws.send_json({
            "type": "auth",
            "client": "desktop",
            "worldline": "steins_gate",
            "conversation_id": current["id"],
            "enable_tts": False,
        })
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "conversation.switch", "request_id": "invalid-1", "conversation_id": "not-owned"})
        err = ws.receive_json()
        assert err["type"] == "conversation.switch_error"
        assert err["request_id"] == "invalid-1"
        ws.send_json({"type": "chat.send", "content": "still on current", "conversation_id": current["id"]})
        frames = _drain_v2(ws)
        started = next(f for f in frames if f["type"] == "turn.started")
        assert started["conversation_id"] == current["id"]

    # 5. config_update clamps temperature to 1.2 and ignores ws api_key overrides.
    provider.calls.clear()
    with app_client.websocket_connect(f"/ws/chat?session_id=cfg-guard-{uuid4()}") as ws:
        ws.send_json({"type": "auth", "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "config_update", "temperature": 2.5, "api_key": "injected-ws-key"})
        ws.send_json({"type": "chat.send", "content": "ping"})
        _drain_v2(ws)
        assert provider.calls[0]["temperature"] == 1.2
        assert provider.calls[0]["api_key"] == "test-provider-credential"

        ws.send_json({"type": "config_update", "api_key": ""})
        ws.send_json({"type": "chat.send", "content": "ping_again"})
        _drain_v2(ws)
        assert provider.calls[1]["api_key"] == "test-provider-credential"


def test_session_state_history_snapshot_is_defensive_copy():
    state = SessionState("snapshot-iso")
    state.append_message({"role": "user", "content": "hello", "id": 1})
    snapshot = state.history
    snapshot.append({"role": "user", "content": "malicious"})
    snapshot[0]["content"] = "mutated"
    fresh = state.history
    assert len(fresh) == 1
    assert fresh[0]["content"] == "hello"


@pytest.mark.timeout(10)
def test_system_prompt_update_clears_history_and_drops_inflight_reply(app_client, monkeypatch):
    provider = _GatedDeepSeek(gate=True)
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "tts_manager", _ScriptedTTS())
    sid = f"sys-prompt-iso-{uuid4()}"
    try:
        with app_client.websocket_connect(f"/ws/chat?session_id={sid}") as ws:
            ws.send_json({"type": "auth", "enable_tts": False})
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "chat.send", "content": "Q1"})
            assert provider.started.wait(5)
            ws.send_json({"type": "config_update", "system_prompt": "You are Kurisu, but formal."})
            # Barrier: duplicate auth runs sequentially after config_update in the reader loop.
            ws.send_json({"type": "auth"})
            while True:
                frame = ws.receive_json()
                if frame.get("type") == "error" and "认证" in frame.get("message", ""):
                    break
            provider.release.set()
            # Next turn must not receive Q1 in its history.
            ws.send_json({"type": "chat.send", "content": "Q2"})
            _drain_v2(ws)
            assert not any(m["content"] == "Q1" for m in provider.calls[-1]["active_history"])
    finally:
        provider.release.set()


@pytest.mark.timeout(10)
def test_blank_system_prompt_does_not_drop_inflight_reply(app_client, monkeypatch):
    provider = _GatedDeepSeek(gate=True)
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "tts_manager", _ScriptedTTS())
    sid = f"blank-prompt-{uuid4()}"
    try:
        with app_client.websocket_connect(f"/ws/chat?session_id={sid}") as ws:
            ws.send_json({
                "type": "auth", "client": "desktop", 
                "conversation_mode": "draft", "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "chat.send", "content": "新会话首问"})
            assert ws.receive_json()["type"] == "turn.accepted"
            started = ws.receive_json()
            assert started["type"] == "turn.started"
            cid = started["conversation_id"]
            assert provider.started.wait(5)
            ws.send_json({"type": "config_update", "system_prompt": "", "enable_tts": False})
            ws.send_json({"type": "auth"})
            while True:
                frame = ws.receive_json()
                if frame.get("type") == "error" and "认证" in frame.get("message", ""):
                    break
            provider.release.set()
            frames = _drain_v2(ws)
            assert frames[-1]["type"] == "turn.completed"
        rows = app_client.get(
            f"/api/conversations/{cid}/messages",
            params={"session_id": sid, "worldline": "steins_gate"},
        ).json()
        assert any("頼んでない" in r["content"] for r in rows if r["role"] == "assistant")
        assert not any("ending" in r for r in rows)
    finally:
        provider.release.set()


@pytest.mark.timeout(10)
def test_retired_frames_are_refused_and_start_nothing(app_client, monkeypatch):
    provider = _GatedDeepSeek()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    with app_client.websocket_connect(f"/ws/chat?session_id=retired-{uuid4()}") as ws:
        ws.send_json({"type": "auth", "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        for frame in (
            {"type": "chat", "content": "旧版の文"},
            {"type": "interrupt-signal"},
            {"type": "tts_debug", "content": "日本語の試験よ。", "emotion": "neutral"},
        ):
            ws.send_json(frame)
            assert ws.receive_json() == {"type": "error", "message": f"Unknown frame type: {frame['type']}"}
        assert not provider.calls
        ws.send_json({"type": "chat.send", "content": "hello"})
        assert _drain_v2(ws)[-1]["type"] == "turn.completed"


@pytest.mark.timeout(10)
def test_v2_voice_stop_mid_turn_keeps_segment_text_and_suppresses_audio(app_client, monkeypatch):
    provider = _GatedDeepSeek(gate=True)
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "tts_manager", _ScriptedTTS())
    try:
        with app_client.websocket_connect(f"/ws/chat?session_id=v2-vstop-{uuid4()}") as ws:
            ws.send_json({"type": "auth", "client": "desktop", "enable_tts": True})
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "chat.send", "content": "Stop voice"})
            assert provider.started.wait(5)
            ws.send_json({"type": "voice.stop"})
            while True:
                frame = ws.receive_json()
                if frame.get("type") == "status" and frame.get("state") == "voice_stopped":
                    break
            provider.release.set()
            responses = _drain_v2(ws)
            assert any(r.get("type") == "segment.ready" for r in responses)
            assert not any(r.get("type") == "segment.audio" for r in responses)
            assert any(
                r.get("type") == "segment.audio_error" and r.get("reason") == "voice_stopped"
                for r in responses
            )
    finally:
        provider.release.set()


@pytest.mark.timeout(10)
def test_v2_emits_first_segment_before_model_stream_finishes(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    from app.db import init_db, reset_initialization_cache
    from app.main import app
    from app.services.chat_sessions import close_chat_sessions, sessions
    from app.services.conversations import conversation_service
    from app.services.memory import memory_service
    from app.services.provider_adapters import close_model_http_clients
    from app.services.search import search_service
    from app.services.tts_queue import tts_manager

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()

    async def _run() -> None:
        await init_db()
        release_second = asyncio.Event()
        second_yielded = asyncio.Event()

        class _TwoStageProvider:
            async def get_chat_stream(self, *args, **kwargs):
                yield {"content": "[EMO:neutral] 一文目。", "tool_calls": None}
                # Gate has no timeout fallback: it is released ONLY after segment.ready(0)
                # is observed on the wire (or during finally teardown after failure).
                await release_second.wait()
                second_yielded.set()
                yield {"content": "二文目。", "tool_calls": None}

            async def translate_to_zh(self, text, api_key=None, **kwargs):
                return f"译:{text}"

            async def compress_history(self, history, api_key=None, old_summary="", **kwargs):
                return ""

        patch_pipeline(monkeypatch, "deepseek_service", _TwoStageProvider())
        patch_pipeline(monkeypatch, "tts_manager", _ScriptedTTS())

        session_id = f"v2-inc-{uuid4()}"
        ws_scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": "/ws/chat",
            "raw_path": b"/ws/chat",
            "query_string": f"session_id={session_id}".encode("utf-8"),
            "root_path": "",
            "headers": [
                (b"host", b"localhost"),
                (b"origin", b"http://localhost:1420"),
            ],
            "client": ("127.0.0.1", 50165),
            "server": ("localhost", 80),
            "subprotocols": [],
        }
        inbound: asyncio.Queue[dict] = asyncio.Queue()
        outbound: asyncio.Queue[dict] = asyncio.Queue()

        async def receive() -> dict:
            return await inbound.get()

        async def send(message: dict) -> None:
            if message.get("type") == "websocket.send" and message.get("text"):
                await outbound.put(json.loads(message["text"]))

        async def send_frame(payload: dict) -> None:
            await inbound.put({"type": "websocket.receive", "text": json.dumps(payload)})

        async def recv_until_deadline(deadline: float) -> dict:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            return await asyncio.wait_for(outbound.get(), timeout=remaining)

        await inbound.put({"type": "websocket.connect"})
        ws_task = asyncio.create_task(app(ws_scope, receive, send))
        try:
            await send_frame({"type": "auth", "client": "desktop", "enable_tts": False})
            ready = await recv_until_deadline(asyncio.get_running_loop().time() + 3.0)
            assert ready["type"] == "session.ready"

            await send_frame({"type": "chat.send", "content": "Stream"})
            before_release: list[dict] = []
            first_deadline = asyncio.get_running_loop().time() + 2.5
            while True:
                try:
                    frame = await recv_until_deadline(first_deadline)
                except asyncio.TimeoutError:
                    pytest.fail(
                        "first segment.ready was not emitted before model stream finished; "
                        f"frames seen={[f.get('type') for f in before_release]}"
                    )
                before_release.append(frame)
                if frame.get("type") == "segment.ready":
                    break

            assert before_release[-1]["segment_id"] == 0
            assert not second_yielded.is_set()
            assert not any(f.get("type") == "turn.completed" for f in before_release)

            # Release the second half of the stream only after observing segment 0.
            release_second.set()
            after_release: list[dict] = []
            finish_deadline = asyncio.get_running_loop().time() + 3.0
            while True:
                try:
                    frame = await recv_until_deadline(finish_deadline)
                except asyncio.TimeoutError:
                    pytest.fail(
                        "turn did not complete after releasing second stream chunk; "
                        f"frames seen={[f.get('type') for f in after_release]}"
                    )
                after_release.append(frame)
                if frame.get("type") in {"turn.completed", "turn.cancelled", "error"}:
                    break

            assert after_release[-1]["type"] == "turn.completed"
            assert second_yielded.is_set()
            assert [f["segment_id"] for f in after_release if f.get("type") == "segment.ready"] == [1]
        finally:
            release_second.set()
            await inbound.put({"type": "websocket.disconnect", "code": 1000})
            try:
                await asyncio.wait_for(ws_task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                ws_task.cancel()
                await asyncio.gather(ws_task, return_exceptions=True)
            try:
                await close_chat_sessions()
                await conversation_service.close()
                await memory_service.close()
                await tts_manager.close_client()
                await search_service.close()
                await close_model_http_clients()
            finally:
                sessions.pop(session_id, None)

    try:
        asyncio.run(_run())
    finally:
        reset_initialization_cache()
