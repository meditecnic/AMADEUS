"""Client errors keep their wire contract without exposing internal exceptions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from starlette.datastructures import Headers

from pipeline_patch import patch_pipeline
from app.services.provider_runtime import deepseek_service
from app.services.provider_runtime import provider_registry
from app.services.turn_pipeline.processor import processor_loop
from app.services.turn_pipeline.processor import process_queued_turn
from app import models
from app.db import init_db
from app.routers import chat_ws
from app.services.conversations import conversation_service
from app.services.provider_adapters import ProviderRequestError
from app.services.search import SearchEvidenceError
from app.services.speech import speech_service
from foreground_gates import create_selected
from app.services.turn_pipeline.session_state import SessionState

SECRET = "secret-marker-123 https://internal.invalid/private?payload=hidden"


def _frames(queue):
    return [queue.get_nowait()[1] for _ in range(queue.qsize())]


def _assert_logged(capsys, prefix, error_type="RuntimeError", *, include_text=False):
    output = capsys.readouterr().out
    assert prefix in output
    assert error_type in output
    if include_text:
        assert SECRET in output
    else:
        assert "secret-marker-123" not in output


@pytest.mark.parametrize("error", [RuntimeError(SECRET), ValueError(SECRET)])
async def test_turn_failed_hides_exception_and_preserves_contract(monkeypatch, capsys, error):
    session = SessionState("error-leak-turn")
    session.conversation_id = "conversation"
    monkeypatch.setattr(type(conversation_service), "require_owned", AsyncMock(return_value={}))
    # Earlier tests can leave a bound instance method that shadows class patches.
    # setitem installs the fault at the lookup site and restores the exact prior state.
    monkeypatch.setitem(vars(provider_registry), "snapshot", Mock(side_effect=error))
    queue = asyncio.Queue()
    await processor_loop(session, "hello", queue, 0, 0)
    assert _frames(queue) == [{
        "type": "error", "code": "turn_failed", "recoverable": True, "message": "Server error",
    }]
    assert session.is_busy is False
    _assert_logged(capsys, "[Processor Error] Session error-leak-turn:", type(error).__name__)


async def test_turn_setup_failure_releases_busy_and_discards_only_current_user(monkeypatch):
    session = SessionState("turn-setup-failure")
    previous = {"role": "user", "content": "same text", "id": 42}
    session.append_message(previous)
    session.append_message({"role": "user", "content": "same text", "id": None})
    monkeypatch.setitem(vars(conversation_service), "get_selected", AsyncMock(side_effect=OSError("injected")))
    queue = asyncio.Queue()

    await processor_loop(session, "same text", queue, 0, session.history_epoch)

    assert _frames(queue) == [{
        "type": "error", "code": "turn_failed", "recoverable": True, "message": "Server error",
    }]
    assert session.history == [previous]
    assert session.is_busy is False


async def test_turn_creates_and_selects_conversation_when_history_is_empty(monkeypatch):
    await init_db()
    session = SessionState(f"empty-history-{uuid4()}")
    existing = await create_selected(session.session_id, session.worldline)
    await conversation_service.delete(existing["id"], session.session_id, session.worldline)
    assert await conversation_service.get_selected(session.session_id, session.worldline) is None
    monkeypatch.setitem(vars(provider_registry), "snapshot", Mock(side_effect=KeyError))
    queue = asyncio.Queue()

    await process_queued_turn(session, "hello", queue, 0, session.history_epoch)

    assert _frames(queue)[0]["code"] == "model_unavailable"
    selected = await conversation_service.get_selected(session.session_id, session.worldline)
    assert selected is not None and selected["id"] == session.conversation_id
    assert session.history == []
    assert session.is_busy is False


async def test_turn_cancelled_during_compile_discards_the_unsaved_user(monkeypatch):
    await init_db()
    session = SessionState(f"cancel-before-save-{uuid4()}")
    selected = await create_selected(session.session_id, session.worldline)
    session.conversation_id = selected["id"]

    async def cancel_during_compile(state, user_msg, *, provider):
        assert state.history[-1] == {"role": "user", "content": user_msg, "id": None}
        raise asyncio.CancelledError

    patch_pipeline(monkeypatch, "compile_for_session", cancel_during_compile)
    with pytest.raises(asyncio.CancelledError):
        await process_queued_turn(session, "hello", asyncio.Queue(), 0, session.history_epoch)

    assert session.history == []
    assert await models.get_recent_messages(session.session_id, conversation_id=session.conversation_id) == []
    assert session.is_busy is False


@pytest.mark.parametrize("status", [401, 403, 500])
async def test_turn_failed_preserves_safe_provider_status(monkeypatch, status):
    session = SessionState("provider-error")
    session.conversation_id = "conversation"
    monkeypatch.setattr(type(conversation_service), "require_owned", AsyncMock(return_value={}))
    error = ProviderRequestError("deepseek", status)
    monkeypatch.setitem(vars(provider_registry), "snapshot", Mock(side_effect=error))
    queue = asyncio.Queue()
    await processor_loop(session, "hello", queue, 0, 0)
    assert _frames(queue) == [{
        "type": "error", "code": "turn_failed", "recoverable": True,
        "message": f"Server error: deepseek request failed with status {status}",
    }]


async def test_search_error_keeps_fixed_domain_message(monkeypatch):
    session = SessionState("search-error")
    session.conversation_id = "conversation"
    monkeypatch.setattr(type(conversation_service), "require_owned", AsyncMock(return_value={}))
    error = SearchEvidenceError("unavailable")
    monkeypatch.setitem(vars(provider_registry), "snapshot", Mock(side_effect=error))
    queue = asyncio.Queue()
    await processor_loop(session, "hello", queue, 0, 0)
    assert _frames(queue) == [{
        "type": "error", "code": "web_search_unavailable", "recoverable": True,
        "message": str(error),
    }]


async def test_debug_tts_hides_exception(monkeypatch, capsys):
    session = SessionState("debug-error")
    monkeypatch.setattr(
        type(chat_ws.tts_manager), "reset_sequence", Mock(side_effect=RuntimeError(SECRET)),
    )
    queue = asyncio.Queue()
    await chat_ws.run_tts_pipeline(session, "こんにちは。", "neutral", queue, 0)
    assert _frames(queue)[-1] == {"type": "error", "message": "TTS debug error"}
    assert session.is_busy is False
    _assert_logged(capsys, "[TTS Debug Error]")


def test_streaming_tts_hides_exception_and_continues(app_client, monkeypatch, capsys):
    async def broken_stream(self, *args, **kwargs):
        raise RuntimeError(SECRET)
        yield  # pragma: no cover

    async def scripted_reply(self, *args, **kwargs):
        yield {"content": "[EMO:neutral] こんにちは。", "tool_calls": None}

    monkeypatch.setattr(type(speech_service), "transcribe_pcm", AsyncMock(return_value=("おはよう", "neutral", 0.9)))
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", scripted_reply)
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", AsyncMock(return_value="你好。"))
    monkeypatch.setattr(type(chat_ws.tts_manager), "stream_pcm", broken_stream)

    with app_client.websocket_connect(f"/ws/voice?session_id=stream-error-{uuid4()}") as ws:
        ws.send_json({"type": "auth"})
        assert ws.receive_json()["type"] == "voice.ready"
        ws.send_json({"type": "voice.start", "sample_rate": 16000, "channels": 1})
        ws.send_bytes((10000).to_bytes(2, "little", signed=True) * 4000)
        ws.send_json({"type": "voice.commit"})
        frames = []
        while True:
            frame = ws.receive_json()
            frames.append(frame)
            if frame.get("type") == "status" and frame.get("state") == "done":
                break
        assert any(f.get("type") == "llm.text" and "こんにちは。" in f.get("content", "") for f in frames), frames
        assert any(
            f.get("type") == "voice.audio_degraded" and f.get("reason") == "service_error"
            for f in frames
        ), frames
        assert all(SECRET not in str(f) for f in frames)
    _assert_logged(capsys, "[Voice TTS Error]", include_text=False)


async def test_malformed_frame_hides_exception_and_reader_survives(monkeypatch, capsys):
    queued = []
    queue_type = asyncio.Queue

    class RecordingQueue(queue_type):
        def put_nowait(self, item):
            if item is not None:
                queued.append(item[1])
            super().put_nowait(item)

    websocket = SimpleNamespace(
        query_params={"session_id": f"invalid-frame-{uuid4()}"},
        headers=Headers({"origin": "http://localhost:1420"}), accept=AsyncMock(), scope={"subprotocols": []},
        receive_json=AsyncMock(side_effect=[
            RuntimeError(SECRET),
            {"type": "worldline.switch", "target_worldline": "beta", "request_id": "switch-after-malformed-frame"},
            WebSocketDisconnect(),
        ]),
    )
    monkeypatch.setattr(chat_ws.asyncio, "Queue", RecordingQueue)
    await chat_ws.websocket_chat_endpoint(websocket)
    chat_ws.sessions.pop(websocket.query_params["session_id"])
    assert queued[0] == {"type": "error", "message": "数据格式无效"}
    assert len(queued) == 2
    assert queued[1] == {
        "type": "worldline.switch_error",
        "request_id": "switch-after-malformed-frame",
        "code": "unauthenticated",
        "message": "未认证。请打开设置并配置您的 API Key。",
    }
    _assert_logged(capsys, f"[Invalid Frame] Session {websocket.query_params['session_id']}:", include_text=False)


async def test_reader_boundary_hides_exception(monkeypatch, capsys):
    queued = []
    queue_type = asyncio.Queue

    class RecordingQueue(queue_type):
        def put_nowait(self, item):
            if item is not None:
                queued.append(item[1])
            super().put_nowait(item)

    bad_frame = Mock(spec=dict)
    bad_frame.get.side_effect = RuntimeError(SECRET)
    websocket = SimpleNamespace(
        query_params={"session_id": f"reader-error-{uuid4()}"},
        headers=Headers({"origin": "http://localhost:1420"}), accept=AsyncMock(), scope={"subprotocols": []},
        receive_json=AsyncMock(return_value=bad_frame),
    )
    monkeypatch.setattr(chat_ws.asyncio, "Queue", RecordingQueue)
    await chat_ws.websocket_chat_endpoint(websocket)
    chat_ws.sessions.pop(websocket.query_params["session_id"])
    assert queued == [{"type": "error", "message": "Server error"}]
    _assert_logged(capsys, "[Reader Exception]")


def test_stt_hides_exception_and_keeps_connection(app_client, monkeypatch, capsys):
    monkeypatch.setattr(type(speech_service), "transcribe_pcm", AsyncMock(side_effect=RuntimeError(SECRET)))
    with app_client.websocket_connect(f"/ws/voice?session_id=stt-error-{uuid4()}") as ws:
        ws.send_json({"type": "auth"})
        assert ws.receive_json()["type"] == "voice.ready"
        ws.send_bytes((10000).to_bytes(2, "little", signed=True) * 4000)
        ws.send_json({"type": "voice.commit"})
        assert ws.receive_json()["type"] == "stt.status"
        assert ws.receive_json() == {
            "type": "voice.error", "stage": "stt", "message": "Speech recognition failed", "degraded": True,
        }
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
    _assert_logged(capsys, "[STT Error]", include_text=False)


def test_turn_logs_exclude_credentials_and_user_content(
    app_client, isolated_provider_credentials, monkeypatch, capsys, caplog,
):
    from app.security import local_transport

    key = "sk-test-216-private-provider-value"
    token = "216-private-local-token"
    message = "216-private-user-message こんにちは"
    isolated_provider_credentials.set("deepseek", key)
    monkeypatch.setattr(local_transport, "LOCAL_API_TOKEN", token.encode("utf-8"))

    async def scripted_reply(self, *args, **kwargs):
        yield {"content": "[EMO:tsundere] あんたなんか、頼んでないわよ！", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", scripted_reply)
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", AsyncMock(return_value="才没求你呢。"))
    monkeypatch.setattr(type(chat_ws.tts_manager), "synthesize_async", AsyncMock(return_value=b"mock-audio"))

    with app_client.websocket_connect(
        f"/ws/chat?session_id=log-privacy-{uuid4()}",
        subprotocols=[local_transport.LOCAL_WS_PROTOCOL, f"amadeus.token.{token}"],
    ) as ws:
        ws.send_json({"type": "auth", "protocol_version": 2, "client": "desktop", "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "chat.send", "content": message})
        events = []
        while True:
            event = ws.receive_json()
            events.append(event["type"])
            if event["type"] in {"turn.completed", "error"}:
                break
        assert "turn.completed" in events and "segment.ready" in events
    captured = capsys.readouterr()
    logs = captured.out + captured.err + caplog.text
    assert "[DEBUG]" in logs
    for private in (key, token, message, "Authorization"):
        assert private not in logs
