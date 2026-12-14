from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from app.services import foreground
from app.services.session_manager import SessionCoordinator


@pytest.mark.parametrize("kind", ["chat", "voice"])
async def test_same_worldline_replaces_connection_without_closing_itself(kind):
    coordinator = SessionCoordinator()
    old, new, third = AsyncMock(), AsyncMock(), AsyncMock()
    await coordinator.acquire_lease("same", "steins_gate", old, kind=kind)
    await coordinator.acquire_lease("same", "steins_gate", old, kind=kind)
    old.close.assert_not_awaited()
    await coordinator.acquire_lease("same", "steins_gate", new, kind=kind)
    old.close.assert_awaited_once_with(code=4409, reason="session connection replaced")
    # Releasing the already-replaced socket must leave `new` holding the lease.
    coordinator.release_lease("same", old, kind=kind)
    await coordinator.acquire_lease("same", "steins_gate", new, kind=kind)
    new.close.assert_not_awaited()
    await coordinator.acquire_lease("same", "steins_gate", third, kind=kind)
    new.close.assert_awaited_once_with(code=4409, reason="session connection replaced")
    assert old.close.await_count == 1


@pytest.mark.timeout(10)
def test_voice_connect_does_not_kick_chat(app_client):
    session_id = f"lease-kinds-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as chat:
        chat.send_json({"type": "auth", "protocol_version": 2, "enable_tts": False})
        assert chat.receive_json()["type"] == "session.ready"
        with app_client.websocket_connect(
            f"/ws/voice?session_id={session_id}&worldline=steins_gate"
        ) as voice:
            voice.send_json({"type": "auth"})
            assert voice.receive_json()["type"] == "voice.ready"
            # A request/reply on each socket proves both transports remain usable.
            chat.send_json({"type": "auth"})
            assert chat.receive_json() == {"type": "error", "message": "已完成认证，请勿重复操作"}
            voice.send_json({"type": "ping"})
            assert voice.receive_json() == {"type": "pong"}


@pytest.mark.timeout(15)
def test_second_socket_replaces_only_same_kind(app_client):
    for kind in ("chat", "voice"):
        session_id = f"replace-{kind}-{uuid4()}"
        with app_client.websocket_connect(f"/ws/{kind}?session_id={session_id}") as old:
            old.send_json({"type": "auth", "enable_tts": False})
            assert old.receive_json()["type"] == ("session.ready" if kind == "chat" else "voice.ready")
            with app_client.websocket_connect(f"/ws/{kind}?session_id={session_id}") as new:
                new.send_json({"type": "auth", "enable_tts": False})
                assert new.receive_json()["type"] == ("session.ready" if kind == "chat" else "voice.ready")
                with pytest.raises(WebSocketDisconnect) as replaced:
                    old.receive_json()
                assert replaced.value.code == 4409
                assert replaced.value.reason == "session connection replaced"


@pytest.mark.parametrize("kind", ["chat", "voice"])
async def test_worldline_replacement_keeps_other_kind_lease(kind):
    coordinator = SessionCoordinator()
    old, other, new = AsyncMock(), AsyncMock(), AsyncMock()
    other_kind = "voice" if kind == "chat" else "chat"
    await coordinator.acquire_lease("same", "steins_gate", old, kind=kind)
    await coordinator.acquire_lease("same", "steins_gate", other, kind=other_kind)
    await coordinator.acquire_lease("same", "beta", new, kind=kind)
    old.close.assert_awaited_once_with(code=4409, reason="session connection replaced")
    other.close.assert_not_awaited()
    # Confirm each kind's active lease independently via replacement behavior.
    replacement_other, replacement_kind = AsyncMock(), AsyncMock()
    await coordinator.acquire_lease("same", "steins_gate", replacement_other, kind=other_kind)
    other.close.assert_awaited_once_with(code=4409, reason="session connection replaced")
    new.close.assert_not_awaited()
    await coordinator.acquire_lease("same", "beta", replacement_kind, kind=kind)
    new.close.assert_awaited_once_with(code=4409, reason="session connection replaced")


@pytest.mark.timeout(10)
def test_worldline_switch_runtime_failure_is_correlated_and_keeps_old_lease(
    app_client, monkeypatch,
):
    session_id = f"wl-switch-fail-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as websocket:
        websocket.send_json({
            "type": "auth",
            "client": "desktop",
            "protocol_version": 2,
            "worldline": "steins_gate",
            "enable_tts": False,
        })
        assert websocket.receive_json()["type"] == "session.ready"
        real_get_db = foreground.get_db

        async def failing_get_db(worldline="steins_gate", kind="history"):
            if kind == "control":
                raise RuntimeError("private switch details")
            return await real_get_db(worldline, kind)

        with monkeypatch.context() as mp:
            mp.setattr(foreground, "get_db", failing_get_db)
            websocket.send_json({
                "type": "worldline.switch",
                "request_id": "worldline-runtime-failure",
                "target_worldline": "beta",
                "conversation_mode": "draft",
            })
            error = websocket.receive_json()
            assert error["type"] == "worldline.switch_error"
            assert error["request_id"] == "worldline-runtime-failure"
            assert error["code"] == "worldline_switch_failed"
            assert "private switch details" not in error["message"]

        # Black-box lease check: a replacement socket on steins_gate kicks this socket with 4409.
        with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as replacement:
            replacement.send_json({
                "type": "auth",
                "client": "desktop",
                "protocol_version": 2,
                "worldline": "steins_gate",
                "enable_tts": False,
            })
            assert replacement.receive_json()["type"] == "session.ready"
            with pytest.raises(WebSocketDisconnect) as replaced:
                websocket.receive_json()
            assert replaced.value.code == 4409


@pytest.mark.timeout(15)
def test_unauthenticated_worldline_switch_is_correlated_without_switching(
    app_client, isolated_provider_credentials, monkeypatch,
):
    for auth_rejected in (False, True):
        session_id = f"unauth-switch-{auth_rejected}-{uuid4()}"
        with monkeypatch.context():
            with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as websocket:
                if auth_rejected:
                    isolated_provider_credentials.delete("deepseek")
                    websocket.send_json({
                        "type": "auth",
                        "protocol_version": 2,
                        "worldline": "steins_gate",
                        "conversation_mode": "draft",
                    })
                    assert websocket.receive_json()["type"] == "error"
                websocket.send_json({
                    "type": "worldline.switch",
                    "request_id": "switch-before-auth",
                    "target_worldline": "beta",
                    "conversation_mode": "draft",
                })
                error = websocket.receive_json()
                assert error["type"] == "worldline.switch_error"
                assert error["request_id"] == "switch-before-auth"
                assert error["code"] == "unauthenticated"
        current = app_client.get("/api/worldline/current", params={"session_id": session_id}).json()
        assert current["worldline"] != "beta"
