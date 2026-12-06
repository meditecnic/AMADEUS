"""Black-box protocol contract tests against contracts/protocol.v1.json.

Verifies three guarantees with zero private-attribute coupling:
1. The contract validator fails immediately on unknown frame types, missing
   required fields, invalid status/enum values, unexpected fields, or
   undocumented close codes / HTTP payloads.
2. Every live FastAPI HTTP and WebSocket route is accounted for in the frozen
   contract (no drift between router table and contract).
3. Live /ws/chat (v2 + legacy v1), /ws/voice, and frontend-called HTTP endpoints
   emit wire frames and JSON payloads that strictly satisfy the frozen contract,
   and every single server_to_client frame type declared in the contract for
   both /ws/chat and /ws/voice is actually emitted live by the real backend and
   verified (with an exact set-equality coverage assertion).
"""

from __future__ import annotations

import asyncio
import io
import json
import threading
import wave
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from app.domain.segments import AudioErrorCode, SegmentPipeline
from app.main import app
from app.services.tts_queue import TTSServiceError
from tests.contract_validator import (
    CONTRACT_PATH,
    ContractViolationError,
    load_contract,
    validate_http_request,
    validate_http_response,
    validate_ws_close_code,
    validate_ws_frame,
)

ORIGIN = {"origin": "http://localhost:1420"}


def _make_minimal_wav(duration_ms: int = 80, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(sample_rate * duration_ms / 1000))
    return buf.getvalue()


class _StubDeepSeek:
    """Deterministic external LLM stub (transport boundary only)."""

    def __init__(
        self,
        *,
        reply: str = "[EMO:tsundere] べ、別に心配してるわけじゃないんだからね。",
        fail_chat: bool = False,
        fail_first_translation: bool = False,
        gate_first_turn: bool = False,
    ):
        self.reply = reply
        self.fail_chat = fail_chat
        self.fail_first_translation = fail_first_translation
        self.gate_first_turn = gate_first_turn
        self.api_key = ""
        self.base_url = "https://api.deepseek.com"
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self.translation_calls = 0

    async def get_chat_stream(self, active_history, **kwargs):
        self.calls += 1
        if self.gate_first_turn and self.calls == 1:
            self.started.set()
            await asyncio.to_thread(self.release.wait, 10.0)
        if self.fail_chat:
            raise RuntimeError("stubbed llm failure")
        yield {"content": self.reply, "tool_calls": None}

    async def translate_to_zh(self, text, **kwargs):
        self.translation_calls += 1
        if self.fail_first_translation and self.translation_calls == 1:
            # ValueError is non-retryable in SegmentPipeline so segment.ready
            # emits translation_error and post-turn repair runs immediately.
            raise ValueError("stubbed non-retryable translation failure")
        return "我、我才不是在担心你呢。"

    async def compress_history(self, history, **kwargs):
        return "紅莉栖と会話した。"


class _StubTTSManager:
    """Deterministic external TTS sidecar stub (transport boundary only)."""

    def __init__(self, *, fail_code: AudioErrorCode | None = None, fail_voice_stream: bool = False):
        self.fail_code = fail_code
        self.fail_voice_stream = fail_voice_stream
        self.wav_bytes = _make_minimal_wav()
        self.sovits_url = "http://127.0.0.1:9880"
        self.callbacks: dict[str, Any] = {}
        self.sequences: dict[str, int] = {}

    async def synthesize_async(self, text: str, emotion_tag: str, sovits_url: str | None = None, **kwargs) -> bytes:
        if self.fail_code is not None:
            raise TTSServiceError(self.fail_code)
        return self.wav_bytes

    async def stream_pcm(self, text: str, emotion_tag: str, sovits_url: str | None = None):
        if self.fail_voice_stream:
            raise RuntimeError("stubbed voice tts stream failure")

        class _Fmt:
            channels = 1
            sample_rate = 16000
            sample_width = 2

        yield _Fmt(), b"\x00\x00" * 320

    def reset_sequence(self, session_key: str, callback):
        self.callbacks[session_key] = callback
        self.sequences[session_key] = 0

    def cancel_pending(self, session_key: str):
        self.callbacks.pop(session_key, None)
        self.sequences.pop(session_key, None)

    async def gather_pending(self, session_key: str):
        return None

    async def synthesize_and_queue(self, session_key: str, text: str, emotion_tag: str, sovits_url: str | None = None):
        seq = self.sequences.get(session_key, 0)
        self.sequences[session_key] = seq + 1
        cb = self.callbacks.get(session_key)
        if cb is not None:
            await cb(seq, {"audio": self.wav_bytes, "error": None, "text": text, "emotion": emotion_tag})
        return seq

    async def queue_silent(self, session_key: str, text: str, emotion_tag: str, reason: str):
        seq = self.sequences.get(session_key, 0)
        self.sequences[session_key] = seq + 1
        cb = self.callbacks.get(session_key)
        if cb is not None:
            await cb(seq, {"audio": None, "error": reason, "text": text, "emotion": emotion_tag})
        return seq


def _ws_send(ws, endpoint: str, frame: dict[str, Any]) -> None:
    validate_ws_frame(endpoint, "client_to_server", frame)
    ws.send_json(frame)


def _ws_recv(ws, endpoint: str, observed: set[str] | None = None) -> dict[str, Any]:
    frame = ws.receive_json()
    validate_ws_frame(endpoint, "server_to_client", frame)
    if observed is not None:
        observed.add(frame["type"])
    return frame


def _recv_until(
    ws,
    endpoint: str,
    target_types: set[str],
    *,
    observed: set[str] | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for _ in range(limit):
        frame = _ws_recv(ws, endpoint, observed)
        frames.append(frame)
        if frame["type"] in target_types:
            return frames
    raise AssertionError(
        f"Did not receive any of {sorted(target_types)} within {limit} frames; "
        f"got {[f.get('type') for f in frames]}"
    )


# ---------------------------------------------------------------------------
# 1. Contract integrity & negative/mutation tests (prove violations fail red)
# ---------------------------------------------------------------------------

def test_contract_metadata_and_owner():
    assert CONTRACT_PATH.is_file()
    contract = load_contract()
    assert contract["contract_version"] == "1.0.0"
    assert contract["status"] == "frozen"
    assert contract["owner"]["role"]
    assert contract["owner"]["authority"]
    assert contract["owner"]["change_policy"]
    assert set(contract["websockets"]) == {"/ws/chat", "/ws/voice"}


def test_validator_rejects_undocumented_ws_message_type():
    with pytest.raises(ContractViolationError, match="undocumented frame type"):
        validate_ws_frame("/ws/chat", "server_to_client", {"type": "hallucinated.event", "foo": 1})
    with pytest.raises(ContractViolationError, match="undocumented frame type"):
        validate_ws_frame("/ws/chat", "server_to_client", {"type": "pong"})
    with pytest.raises(ContractViolationError, match="undocumented frame type"):
        validate_ws_frame("/ws/voice", "server_to_client", {"type": "unknown.voice.frame"})


def test_validator_rejects_missing_required_fields_and_extra_fields():
    # Missing required emotion on session.ready must fail immediately.
    with pytest.raises(ContractViolationError, match="missing required field 'emotion'"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {
                "type": "session.ready",
                "provider_id": "deepseek",
                "model": "deepseek-chat",
                "reasoning_effort": None,
                "conversation_mode": "draft",
                "conversation_id": None,
                "worldline": "steins_gate",
                "generation": 1,
            },
        )

    # Missing required segment_count on turn.completed must fail immediately.
    with pytest.raises(ContractViolationError, match="missing required field 'segment_count'"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {
                "type": "turn.completed",
                "conversation_id": "conv-1",
                "turn_id": "turn-1",
                "generation": 1,
            },
        )

    # Extra undocumented field must fail immediately.
    with pytest.raises(ContractViolationError, match="unexpected extra field 'surprise'"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {
                "type": "error",
                "message": "oops",
                "surprise": True,
            },
        )


def test_validator_rejects_invalid_status_enum_and_close_code():
    with pytest.raises(ContractViolationError, match="not in enum"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {"type": "status", "dsk": "thinking", "state": "bogus_state"},
        )
    with pytest.raises(ContractViolationError, match="undocumented WebSocket close code"):
        validate_ws_close_code("/ws/chat", 4999)
    with pytest.raises(ContractViolationError, match="undocumented WebSocket close code"):
        validate_ws_close_code("/ws/voice", 1012)


def test_validator_rejects_invalid_http_response():
    with pytest.raises(ContractViolationError, match="missing required field 'status'"):
        validate_http_response("GET", "/health", 200, {"ok": True})
    with pytest.raises(ContractViolationError, match="undocumented status code"):
        validate_http_response("GET", "/health", 418, {"detail": "teapot"})


# ---------------------------------------------------------------------------
# 2. Live FastAPI route-table completeness against contracts/protocol.v1.json
# ---------------------------------------------------------------------------

def test_fastapi_routes_match_contract_inventory():
    contract = load_contract()
    openapi = app.openapi()
    live_http: set[str] = set()
    for path, ops in openapi["paths"].items():
        for method in ops:
            live_http.add(f"{method.upper()} {path}")

    contract_http = set(contract["http"]["endpoints"]) | set(contract["http"]["legacy_backend_endpoints"])
    assert live_http == contract_http, (
        f"HTTP route drift detected: undocumented={sorted(live_http - contract_http)}, "
        f"stale={sorted(contract_http - live_http)}"
    )

    # Verify both WebSocket endpoints exist in FastAPI router table.
    live_ws: set[str] = set()
    for route in app.routes:
        if getattr(route, "path", None) in {"/ws/chat", "/ws/voice"}:
            live_ws.add(route.path)
        sub_router = getattr(route, "original_router", None) or getattr(route, "router", None)
        if sub_router is not None:
            for sub in sub_router.routes:
                sub_path = getattr(sub, "path", "")
                if sub_path.startswith("/ws/"):
                    live_ws.add(sub_path)
    assert live_ws == set(contract["websockets"])


# ---------------------------------------------------------------------------
# 3. Live /ws/chat black-box contract validation (100% server_to_client coverage)
# ---------------------------------------------------------------------------

def test_ws_chat_all_contract_server_frames_emitted_and_validated(app_client, monkeypatch):
    from app.routers import chat_ws
    from app.services import provider_runtime

    observed: set[str] = set()

    # --- 3A. v2 mainline turn, controls, error, switches ---
    stub_ds = _StubDeepSeek()
    stub_tts = _StubTTSManager()
    monkeypatch.setattr(chat_ws, "deepseek_service", stub_ds)
    monkeypatch.setattr(chat_ws, "tts_manager", stub_tts)

    with app_client.websocket_connect("/ws/chat?session_id=contract-v2", headers=ORIGIN) as ws:
        # Unauthenticated frames trigger contract-valid error / switch_error / runtime_error.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "unauth"})
        unauth_err = _ws_recv(ws, "/ws/chat", observed)
        assert unauth_err["type"] == "error"

        _ws_send(ws, "/ws/chat", {"type": "worldline.switch", "request_id": "wl-unauth", "target_worldline": "beta"})
        unauth_wl = _ws_recv(ws, "/ws/chat", observed)
        assert unauth_wl["type"] == "worldline.switch_error"
        assert unauth_wl["code"] == "unauthenticated"

        _ws_send(ws, "/ws/chat", {"type": "session.set_runtime", "request_id": "rt-unauth", "read_only": True})
        unauth_rt = _ws_recv(ws, "/ws/chat", observed)
        assert unauth_rt["type"] == "session.runtime_error"
        assert unauth_rt["code"] == "unauthenticated"

        # Authenticate in v2 draft mode.
        _ws_send(
            ws,
            "/ws/chat",
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "draft",
                "worldline": "steins_gate",
                "client": "desktop",
                "enable_tts": True,
            },
        )
        ready = _ws_recv(ws, "/ws/chat", observed)
        assert ready["type"] == "session.ready"
        assert ready["conversation_mode"] == "draft"
        assert ready["worldline"] == "steins_gate"

        # Ping is accepted silently without emitting undocumented frames.
        _ws_send(ws, "/ws/chat", {"type": "ping"})

        # Runtime read-only probe + error case.
        _ws_send(ws, "/ws/chat", {"type": "session.set_runtime", "request_id": "rt-1", "read_only": True})
        assert _ws_recv(ws, "/ws/chat", observed)["type"] == "session.runtime_updated"

        _ws_send(
            ws,
            "/ws/chat",
            {"type": "session.set_runtime", "request_id": "rt-bad", "provider_id": "nonexistent"},
        )
        rt_err = _ws_recv(ws, "/ws/chat", observed)
        assert rt_err["type"] == "session.runtime_error"
        assert rt_err["code"] == "unknown_provider"

        # config_update emits config_applied when reasoning_effort is provided.
        _ws_send(ws, "/ws/chat", {"type": "config_update", "reasoning_effort": "high"})
        assert _ws_recv(ws, "/ws/chat", observed)["type"] == "config_applied"

        # Full v2 chat turn -> turn.started, status(thinking), segment.ready, segment.audio, status(done), turn.completed.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "你好红莉栖"})
        turn_frames = _recv_until(ws, "/ws/chat", {"turn.completed"}, observed=observed)
        turn_types = {f["type"] for f in turn_frames}
        assert {"turn.started", "segment.ready", "segment.audio", "turn.completed"}.issubset(turn_types)
        assert any(f["type"] == "status" and f["state"] == "thinking" for f in turn_frames)
        assert any(f["type"] == "status" and f["state"] == "done" for f in turn_frames)
        conv_id = next(f["conversation_id"] for f in turn_frames if f["type"] == "turn.started")

        # voice.stop emits status(state="voice_stopped").
        _ws_send(ws, "/ws/chat", {"type": "voice.stop"})
        stopped = _ws_recv(ws, "/ws/chat", observed)
        assert stopped["type"] == "status"
        assert stopped["state"] == "voice_stopped"

        # conversation.switch error + success.
        _ws_send(ws, "/ws/chat", {"type": "conversation.switch", "request_id": "sw-404", "conversation_id": "missing-conv"})
        sw_err = _ws_recv(ws, "/ws/chat", observed)
        assert sw_err["type"] == "conversation.switch_error"
        assert sw_err["code"] == "conversation_not_found"

        _ws_send(ws, "/ws/chat", {"type": "conversation.switch", "request_id": "sw-ok", "conversation_id": conv_id})
        sw_ok = _ws_recv(ws, "/ws/chat", observed)
        assert sw_ok["type"] == "conversation.switched"
        assert sw_ok["conversation_id"] == conv_id

        # worldline.switch success.
        _ws_send(
            ws,
            "/ws/chat",
            {"type": "worldline.switch", "request_id": "wl-beta", "target_worldline": "beta", "conversation_mode": "draft"},
        )
        wl_ok = _ws_recv(ws, "/ws/chat", observed)
        assert wl_ok["type"] == "worldline.switched"
        assert wl_ok["worldline"] == "beta"

    # --- 3B. Queue (turn.accepted, conversation.turn_state), segment.audio_error,
    #         and turn.translation_repaired ---
    stub_ds_q = _StubDeepSeek(gate_first_turn=True, fail_first_translation=True)
    stub_tts_err = _StubTTSManager(fail_code=AudioErrorCode.SERVICE_UNAVAILABLE)
    monkeypatch.setattr(chat_ws, "deepseek_service", stub_ds_q)
    monkeypatch.setattr(chat_ws, "tts_manager", stub_tts_err)

    try:
        with app_client.websocket_connect("/ws/chat?session_id=contract-queue-repair", headers=ORIGIN) as ws:
            _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft", "client": "desktop"})
            assert _ws_recv(ws, "/ws/chat", observed)["type"] == "session.ready"

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "第一句"})
            _recv_until(ws, "/ws/chat", {"turn.started"}, observed=observed)
            assert stub_ds_q.started.wait(timeout=5.0)

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "第二句排队"})
            queued_frames = _recv_until(ws, "/ws/chat", {"conversation.turn_state"}, observed=observed)
            accepted = next(f for f in queued_frames if f["type"] == "turn.accepted")
            assert accepted["queued"] is True

            _ws_send(ws, "/ws/chat", {"type": "turn.withdraw", "task_id": accepted["task_id"]})
            withdraw_state = _recv_until(ws, "/ws/chat", {"conversation.turn_state"}, observed=observed)[-1]
            assert accepted["task_id"] not in withdraw_state["queued"]

            # Release turn 1 -> segment.ready (with translation_error), segment.audio_error,
            # turn.completed, followed by background turn.translation_repaired.
            stub_ds_q.release.set()
            done_frames = _recv_until(ws, "/ws/chat", {"turn.translation_repaired"}, observed=observed)
            assert any(f["type"] == "segment.audio_error" and f["reason"] == "service_unavailable" for f in done_frames)
            assert any(f["type"] == "segment.ready" and f.get("translation_error") == "translation_unavailable" for f in done_frames)
            assert any(f["type"] == "turn.completed" for f in done_frames)
            repaired = next(f for f in done_frames if f["type"] == "turn.translation_repaired")
            assert repaired["content"] == "我、我才不是在担心你呢。"
    finally:
        stub_ds_q.release.set()

    # --- 3C. Live turn.heartbeat + active turn.cancel -> turn.cancelled + turn.history_saved ---
    class _FastHeartbeatPipeline(SegmentPipeline):
        def __init__(self, *args, **kwargs):
            kwargs["heartbeat_interval"] = 0.08
            super().__init__(*args, **kwargs)

    stub_ds_hb = _StubDeepSeek(gate_first_turn=True)
    monkeypatch.setattr(chat_ws, "SegmentPipeline", _FastHeartbeatPipeline)
    monkeypatch.setattr(chat_ws, "deepseek_service", stub_ds_hb)
    monkeypatch.setattr(chat_ws, "tts_manager", _StubTTSManager())

    try:
        with app_client.websocket_connect("/ws/chat?session_id=contract-hb-cancel", headers=ORIGIN) as ws:
            _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft", "client": "desktop", "enable_tts": False})
            assert _ws_recv(ws, "/ws/chat", observed)["type"] == "session.ready"

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "等待心跳并取消"})
            assert stub_ds_hb.started.wait(timeout=5.0)
            hb_frames = _recv_until(ws, "/ws/chat", {"turn.heartbeat"}, observed=observed)
            assert any(f["type"] == "turn.heartbeat" for f in hb_frames)

            # Cancel while turn is still gated in-flight (before releasing gate) ->
            # deterministically emits live turn.cancelled + turn.history_saved + status(cancelled).
            _ws_send(ws, "/ws/chat", {"type": "turn.cancel"})
            cancel_seen: set[str] = set()
            for _ in range(80):
                frame = _ws_recv(ws, "/ws/chat", observed)
                cancel_seen.add(frame["type"])
                if {"turn.cancelled", "turn.history_saved"}.issubset(cancel_seen):
                    break
            assert {"turn.cancelled", "turn.history_saved"}.issubset(cancel_seen), (
                f"Expected turn.cancelled and turn.history_saved, saw {sorted(cancel_seen)}"
            )
    finally:
        stub_ds_hb.release.set()

    # Restore default SegmentPipeline before memory event turns.
    monkeypatch.setattr(chat_ws, "SegmentPipeline", SegmentPipeline)

    # --- 3D. Live memory.recorded (via real memory_v11 background worker) + memory.referenced (turn 2) ---
    async def _stub_memory_complete_json(**kwargs):
        if "我喜欢抹茶拿铁" in json.dumps(kwargs.get("messages", []), ensure_ascii=False):
            return {
                "observations": [
                    {
                        "observation_ref": "0",
                        "display_text": "喜欢抹茶拿铁",
                        "semantic": {"subject": "user", "predicate": "likes", "object": {"name": "抹茶拿铁"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "stable_candidate",
                        "confidence": 0.97,
                    },
                    {
                        "observation_ref": "1",
                        "display_text": "今天在秋叶原喝了抹茶拿铁",
                        "semantic": {"subject": "user", "predicate": "drank", "object": {"name": "抹茶拿铁"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "episodic",
                        "confidence": 0.97,
                    },
                ],
                "operations": [
                    {"op": "CREATE", "observation_ref": "0", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                    {"op": "CREATE", "observation_ref": "1", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                ],
            }
        return {"observations": [], "operations": []}

    stub_ds_mem = _StubDeepSeek()
    monkeypatch.setattr(chat_ws, "deepseek_service", stub_ds_mem)
    monkeypatch.setattr(provider_runtime.deepseek_service, "complete_json", _stub_memory_complete_json)
    # Use public credential endpoint with a non-"test*" dummy token (complete_json is
    # stubbed locally above; memory_v11 skips keys starting with "test").
    cred_resp = app_client.post(
        "/api/providers/deepseek/credentials",
        json={"api_key": "sk-contract-stub-0123456789012345"},
    )
    assert cred_resp.status_code == 200

    with app_client.websocket_connect("/ws/chat?session_id=contract-memory-events", headers=ORIGIN) as ws:
        _ws_send(
            ws,
            "/ws/chat",
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "draft",
                "worldline": "steins_gate",
                "default_identity_mode": "self",
                "client": "desktop",
                "enable_tts": False,
            },
        )
        assert _ws_recv(ws, "/ws/chat", observed)["type"] == "session.ready"

        # Turn 1: completes, then real memory_v11 background worker emits live memory.recorded.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "我今天在秋叶原喝了抹茶拿铁，我喜欢抹茶拿铁"})
        t1_frames = _recv_until(ws, "/ws/chat", {"turn.completed"}, observed=observed)
        recorded = next((f for f in t1_frames if f["type"] == "memory.recorded"), None)
        if recorded is None:
            recorded = _recv_until(ws, "/ws/chat", {"memory.recorded"}, observed=observed)[-1]
        assert recorded["type"] == "memory.recorded"
        assert len(recorded["changes"]) >= 1

        # Turn 2: query matching the just-recorded episodic experience -> real prompt_compiler emits memory.referenced.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "今天在秋叶原喝了抹茶拿铁还记得吗？"})
        t2_frames = _recv_until(ws, "/ws/chat", {"turn.completed"}, observed=observed)
        assert any(f["type"] == "memory.referenced" and len(f["items"]) >= 1 for f in t2_frames), (
            f"Expected memory.referenced before turn.completed; got {[f['type'] for f in t2_frames]}"
        )

    # --- 3E. Legacy v1 frames (text_chunk, audio_chunk, translation) + interrupt-signal + tts_debug ---
    monkeypatch.setattr(chat_ws, "deepseek_service", _StubDeepSeek())
    monkeypatch.setattr(chat_ws, "tts_manager", _StubTTSManager())

    with app_client.websocket_connect("/ws/chat?session_id=contract-v1", headers=ORIGIN) as ws:
        _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 1, "client": "desktop", "enable_tts": True})
        assert _ws_recv(ws, "/ws/chat", observed)["type"] == "session.ready"

        _ws_send(ws, "/ws/chat", {"type": "chat", "content": "测试旧协议"})
        frames = _recv_until(ws, "/ws/chat", {"status"}, observed=observed, limit=30)
        while not (frames[-1]["type"] == "status" and frames[-1]["state"] == "done"):
            frames.append(_ws_recv(ws, "/ws/chat", observed))
        types = {f["type"] for f in frames}
        assert {"status", "text_chunk", "audio_chunk", "translation"}.issubset(types)

        _ws_send(ws, "/ws/chat", {"type": "interrupt-signal"})
        int_frames = _recv_until(ws, "/ws/chat", {"status"}, observed=observed)
        assert any(f["type"] == "text_chunk" and f.get("degraded_reason") == "interrupted" for f in int_frames)

        _ws_send(ws, "/ws/chat", {"type": "tts_debug", "emotion": "neutral", "content": "テストです。"})
        dbg_frames = []
        for _ in range(20):
            frame = _ws_recv(ws, "/ws/chat", observed)
            dbg_frames.append(frame)
            if frame["type"] == "status" and frame["state"] == "done":
                break
        assert any(f["type"] == "audio_chunk" for f in dbg_frames)

    # Exact coverage gate: every /ws/chat server_to_client frame in contracts/protocol.v1.json
    # MUST be emitted live and validated above (zero silent gaps if contract adds a frame).
    expected_chat = set(load_contract()["websockets"]["/ws/chat"]["server_to_client"])
    assert observed == expected_chat, (
        f"/ws/chat contract server frame coverage mismatch: "
        f"missing={sorted(expected_chat - observed)}, extra={sorted(observed - expected_chat)}"
    )


def test_ws_close_codes_conform_to_contract(app_client, monkeypatch):
    from app.security import local_transport

    # Disallowed origin -> 4403 on both /ws/chat and /ws/voice.
    for endpoint in ("/ws/chat?session_id=close-origin", "/ws/voice?session_id=close-origin"):
        path = endpoint.split("?", 1)[0]
        with app_client.websocket_connect(endpoint, headers={"origin": "https://evil.example"}) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4403
            validate_ws_close_code(path, exc_info.value.code)

    # Missing local auth token when LOCAL_API_TOKEN is enabled -> 4401 on both endpoints.
    monkeypatch.setattr(local_transport, "LOCAL_API_TOKEN", b"contract-test-token")
    for endpoint in ("/ws/chat?session_id=close-auth", "/ws/voice?session_id=close-auth"):
        path = endpoint.split("?", 1)[0]
        with app_client.websocket_connect(endpoint, headers=ORIGIN) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4401
            validate_ws_close_code(path, exc_info.value.code)
    monkeypatch.setattr(local_transport, "LOCAL_API_TOKEN", b"")

    # Second connection on same session replaces first -> 4409.
    with app_client.websocket_connect("/ws/chat?session_id=close-replace", headers=ORIGIN) as ws1:
        _ws_send(ws1, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft"})
        assert _ws_recv(ws1, "/ws/chat")["type"] == "session.ready"
        with app_client.websocket_connect("/ws/chat?session_id=close-replace", headers=ORIGIN) as ws2:
            _ws_send(ws2, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft"})
            assert _ws_recv(ws2, "/ws/chat")["type"] == "session.ready"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws1.receive_text()
            assert exc_info.value.code == 4409
            validate_ws_close_code("/ws/chat", exc_info.value.code)


# ---------------------------------------------------------------------------
# 4. Live /ws/voice bidirectional contract validation (100% server_to_client coverage)
# ---------------------------------------------------------------------------

def test_ws_voice_all_contract_server_frames_emitted_and_validated(app_client, monkeypatch):
    from app.routers import chat_ws, voice_ws

    observed: set[str] = set()
    stub_ds = _StubDeepSeek()
    stub_tts = _StubTTSManager()
    monkeypatch.setattr(chat_ws, "deepseek_service", stub_ds)
    monkeypatch.setattr(chat_ws, "tts_manager", stub_tts)

    async def stub_transcribe(pcm: bytes, sample_rate: int, channels: int):
        return ("红莉栖你好", "happy", 0.92)

    monkeypatch.setattr(voice_ws.speech_service, "transcribe_pcm", stub_transcribe)

    def _drain_voice_until(ws, stop_condition, *, limit: int = 30) -> tuple[list[dict[str, Any]], bool]:
        frames: list[dict[str, Any]] = []
        got_binary = False
        for _ in range(limit):
            raw = ws.receive()
            if raw.get("bytes") is not None:
                got_binary = True
                continue
            if raw.get("text") is not None:
                payload = json.loads(raw["text"])
                validate_ws_frame("/ws/voice", "server_to_client", payload)
                observed.add(payload["type"])
                frames.append(payload)
                if stop_condition(payload):
                    return frames, got_binary
        raise AssertionError(f"Voice drain hit limit={limit}; got {[f['type'] for f in frames]}")

    with app_client.websocket_connect("/ws/voice?session_id=contract-voice&worldline=steins_gate", headers=ORIGIN) as ws:
        _ws_send(ws, "/ws/voice", {"type": "ping"})
        assert _ws_recv(ws, "/ws/voice", observed)["type"] == "pong"

        _ws_send(ws, "/ws/voice", {"type": "auth"})
        ready = _ws_recv(ws, "/ws/voice", observed)
        assert ready["type"] == "voice.ready"
        assert ready["worldline"] == "steins_gate"

        # Invalid audio format -> voice.error(code="invalid_audio_format").
        ws.send_json({"type": "voice.start", "sample_rate": 12345, "channels": 1})
        fmt_err = _ws_recv(ws, "/ws/voice", observed)
        assert fmt_err["type"] == "voice.error"
        assert fmt_err["code"] == "invalid_audio_format"

        # Valid voice.start + too-short commit -> voice.discarded.
        _ws_send(ws, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
        _ws_send(ws, "/ws/voice", {"type": "voice.commit"})
        discarded = _ws_recv(ws, "/ws/voice", observed)
        assert discarded["type"] == "voice.discarded"
        assert discarded["reason"] == "too_short"

        # voice.cancel -> voice.cancelled.
        _ws_send(ws, "/ws/voice", {"type": "voice.cancel"})
        assert _ws_recv(ws, "/ws/voice", observed)["type"] == "voice.cancelled"

        # Utterance 1: full success -> stt.status, stt.final, status, llm.text, audio.format + binary PCM, translation, status(done).
        _ws_send(ws, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
        ws.send_bytes(b"\x01\x00" * 16000)
        _ws_send(ws, "/ws/voice", {"type": "voice.commit"})
        u1_frames, seen_binary = _drain_voice_until(
            ws, lambda p: p["type"] == "status" and p.get("state") == "done"
        )
        assert {"stt.status", "stt.final", "llm.text", "audio.format", "translation", "status"}.issubset(
            {f["type"] for f in u1_frames}
        )
        assert seen_binary is True

        # Utterance 2: TTS stream raises -> live voice.audio_degraded.
        stub_tts.fail_voice_stream = True
        _ws_send(ws, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
        ws.send_bytes(b"\x01\x00" * 16000)
        _ws_send(ws, "/ws/voice", {"type": "voice.commit"})
        u2_frames, _ = _drain_voice_until(
            ws, lambda p: p["type"] == "status" and p.get("state") == "done"
        )
        assert any(f["type"] == "voice.audio_degraded" and f["reason"] == "service_error" for f in u2_frames)
        stub_tts.fail_voice_stream = False

        # Utterance 3: LLM raises -> live pass-through error frame.
        stub_ds.fail_chat = True
        _ws_send(ws, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
        ws.send_bytes(b"\x01\x00" * 16000)
        _ws_send(ws, "/ws/voice", {"type": "voice.commit"})
        u3_frames, _ = _drain_voice_until(ws, lambda p: p["type"] == "error")
        assert any(f["type"] == "error" and f.get("code") == "turn_failed" for f in u3_frames)

    # Exact coverage gate: every /ws/voice server_to_client frame in contracts/protocol.v1.json
    # MUST be emitted live and validated above.
    expected_voice = set(load_contract()["websockets"]["/ws/voice"]["server_to_client"])
    assert observed == expected_voice, (
        f"/ws/voice contract server frame coverage mismatch: "
        f"missing={sorted(expected_voice - observed)}, extra={sorted(observed - expected_voice)}"
    )


# ---------------------------------------------------------------------------
# 5. Live HTTP contract validation across all frontend-called API groups
# ---------------------------------------------------------------------------

def test_http_frontend_endpoints_conform_to_contract(app_client):
    # Health
    r = app_client.get("/health")
    assert r.status_code == 200
    validate_http_response("GET", "/health", r.status_code, r.json())

    r = app_client.get("/health/dependencies")
    assert r.status_code == 200
    validate_http_response("GET", "/health/dependencies", r.status_code, r.json())

    # Auth
    r = app_client.get("/api/auth/state")
    assert r.status_code == 200
    validate_http_response("GET", "/api/auth/state", r.status_code, r.json())

    login_body = {"passcode": None}
    validate_http_request("POST", "/api/auth/login", login_body)
    r = app_client.post("/api/auth/login", json=login_body)
    assert r.status_code == 200
    validate_http_response("POST", "/api/auth/login", r.status_code, r.json())

    set_pc = {"current": None, "new": "el-psy-kongroo"}
    validate_http_request("PUT", "/api/auth/passcode", set_pc)
    r = app_client.put("/api/auth/passcode", json=set_pc)
    assert r.status_code == 200
    validate_http_response("PUT", "/api/auth/passcode", r.status_code, r.json())

    clear_pc = {"current": "el-psy-kongroo", "new": None}
    validate_http_request("PUT", "/api/auth/passcode", clear_pc)
    r = app_client.put("/api/auth/passcode", json=clear_pc)
    assert r.status_code == 200
    validate_http_response("PUT", "/api/auth/passcode", r.status_code, r.json())

    # Conversations CRUD + messages + forget
    create_body = {"session_id": "http-contract", "worldline": "steins_gate", "identity_mode": "okabe"}
    validate_http_request("POST", "/api/conversations", create_body)
    r = app_client.post("/api/conversations", json=create_body)
    assert r.status_code == 201
    conv = r.json()
    validate_http_response("POST", "/api/conversations", r.status_code, conv)
    conv_id = conv["id"]

    r = app_client.get("/api/conversations", params={"session_id": "http-contract", "worldline": "steins_gate"})
    assert r.status_code == 200
    validate_http_response("GET", "/api/conversations", r.status_code, r.json())

    patch_body = {"title": "契约测试会话", "is_pinned": True}
    validate_http_request("PATCH", "/api/conversations/{conversation_id}", patch_body)
    r = app_client.patch(
        f"/api/conversations/{conv_id}",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
        json=patch_body,
    )
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/conversations/{conversation_id}", r.status_code, r.json())

    r = app_client.get(
        f"/api/conversations/{conv_id}/messages",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 200
    validate_http_response("GET", "/api/conversations/{conversation_id}/messages", r.status_code, r.json())

    forget_body = {"forget_long_term": False}
    validate_http_request("POST", "/api/conversations/{conversation_id}/forget", forget_body)
    r = app_client.post(
        f"/api/conversations/{conv_id}/forget",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
        json=forget_body,
    )
    assert r.status_code == 200
    validate_http_response("POST", "/api/conversations/{conversation_id}/forget", r.status_code, r.json())

    r = app_client.delete(
        f"/api/conversations/{conv_id}",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 204
    validate_http_response("DELETE", "/api/conversations/{conversation_id}", r.status_code)

    # Worldlines summary
    r = app_client.get("/api/worldlines/summary", params={"session_id": "http-contract"})
    assert r.status_code == 200
    validate_http_response("GET", "/api/worldlines/summary", r.status_code, r.json())

    # Providers + settings + credentials + custom profiles
    r = app_client.get("/api/providers")
    assert r.status_code == 200
    validate_http_response("GET", "/api/providers", r.status_code, r.json())

    settings_body = {"visible_models": ["deepseek-chat"]}
    validate_http_request("PATCH", "/api/providers/{provider_id}/settings", settings_body)
    r = app_client.patch("/api/providers/deepseek/settings", json=settings_body)
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/providers/{provider_id}/settings", r.status_code, r.json())

    cred_body = {"api_key": "sk-test-placeholder-01234567890123456789"}
    validate_http_request("POST", "/api/providers/{provider_id}/credentials", cred_body)
    r = app_client.post("/api/providers/deepseek/credentials", json=cred_body)
    assert r.status_code == 200
    validate_http_response("POST", "/api/providers/{provider_id}/credentials", r.status_code, r.json())

    r = app_client.delete("/api/providers/deepseek/credentials")
    assert r.status_code == 200
    validate_http_response("DELETE", "/api/providers/{provider_id}/credentials", r.status_code, r.json())

    profile_body = {
        "display_name": "Contract Local Profile",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "local-model",
    }
    validate_http_request("POST", "/api/providers/custom-profiles", profile_body)
    r = app_client.post("/api/providers/custom-profiles", json=profile_body)
    assert r.status_code == 200
    profile = r.json()
    validate_http_response("POST", "/api/providers/custom-profiles", r.status_code, profile)

    patch_profile = {"display_name": "Contract Local Profile v2"}
    validate_http_request("PATCH", "/api/providers/custom-profiles/{provider_id}", patch_profile)
    r = app_client.patch(f"/api/providers/custom-profiles/{profile['provider_id']}", json=patch_profile)
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/providers/custom-profiles/{provider_id}", r.status_code, r.json())

    r = app_client.delete(f"/api/providers/custom-profiles/{profile['provider_id']}")
    assert r.status_code == 200
    validate_http_response("DELETE", "/api/providers/custom-profiles/{provider_id}", r.status_code, r.json())

    custom_cfg = {"base_url": "http://127.0.0.1:11434/v1", "default_model": "local-model", "display_name": "Custom Local"}
    validate_http_request("PATCH", "/api/providers/custom/configuration", custom_cfg)
    r = app_client.patch("/api/providers/custom/configuration", json=custom_cfg)
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/providers/custom/configuration", r.status_code, r.json())

    # Search settings + credentials
    r = app_client.get("/api/search/settings")
    assert r.status_code == 200
    validate_http_response("GET", "/api/search/settings", r.status_code, r.json())

    search_patch = {"active_provider": "tavily"}
    validate_http_request("PATCH", "/api/search/settings", search_patch)
    r = app_client.patch("/api/search/settings", json=search_patch)
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/search/settings", r.status_code, r.json())

    search_cred = {"provider": "tavily", "api_key": "tvly-test-placeholder-0123456789012345"}
    validate_http_request("PUT", "/api/search/credential", search_cred)
    r = app_client.put("/api/search/credential", json=search_cred)
    assert r.status_code == 200
    validate_http_response("PUT", "/api/search/credential", r.status_code, r.json())

    r = app_client.delete("/api/search/credential", params={"provider": "tavily"})
    assert r.status_code == 200
    validate_http_response("DELETE", "/api/search/credential", r.status_code, r.json())

    # Data, backups, usage, location, disk, export, asset-pack, diagnostics
    for path in (
        "/api/data/status",
        "/api/data/backups",
        "/api/data/disk",
        "/api/data/location",
        "/api/data/usage",
        "/api/data/asset-pack",
    ):
        r = app_client.get(path)
        assert r.status_code == 200
        validate_http_response("GET", path, r.status_code, r.json())

    r = app_client.post("/api/data/backups")
    assert r.status_code == 200
    backup = r.json()
    validate_http_response("POST", "/api/data/backups", r.status_code, backup)

    r = app_client.post(f"/api/data/backups/{backup['id']}/restore")
    assert r.status_code == 200
    validate_http_response("POST", "/api/data/backups/{backup_id}/restore", r.status_code, r.json())

    r = app_client.delete("/api/data/restore")
    assert r.status_code == 200
    validate_http_response("DELETE", "/api/data/restore", r.status_code, r.json())

    r = app_client.delete(f"/api/data/backups/{backup['id']}")
    assert r.status_code == 200
    validate_http_response("DELETE", "/api/data/backups/{backup_id}", r.status_code, r.json())

    check_loc = {"path": "relative/invalid"}
    validate_http_request("POST", "/api/data/location/check", check_loc)
    r = app_client.post("/api/data/location/check", json=check_loc)
    assert r.status_code == 200
    validate_http_response("POST", "/api/data/location/check", r.status_code, r.json())

    r = app_client.post("/api/data/restore-result/ack")
    assert r.status_code == 200
    validate_http_response("POST", "/api/data/restore-result/ack", r.status_code, r.json())

    r = app_client.get("/api/data/export", params={"kind": "conversations", "format": "json", "worldline": "all"})
    assert r.status_code == 200
    validate_http_response("GET", "/api/data/export", r.status_code, content_type=r.headers.get("content-type"))

    r = app_client.post("/api/diagnostics/bundle")
    assert r.status_code == 200
    validate_http_response("POST", "/api/diagnostics/bundle", r.status_code, r.json())

    r = app_client.get("/api/asset-pack/manifest.json")
    assert r.status_code == 200
    assert r.json() == {"installed": False}

    # Memory endpoints (chart, status, facts, experiences, topics CRUD, diaries, observations)
    scope = {"session_id": "http-contract", "worldline": "steins_gate", "identity_mode": "okabe"}
    for path in (
        "/api/memory/chart",
        "/api/memory/status",
        "/api/memory/facts",
        "/api/memory/experiences",
        "/api/memory/topics",
        "/api/memory/diaries",
        "/api/memory/observations",
    ):
        r = app_client.get(path, params=scope)
        assert r.status_code == 200
        validate_http_response("GET", path, r.status_code, r.json())

    topic_body = {"display_label": "实验主题"}
    validate_http_request("POST", "/api/memory/topics", topic_body)
    r = app_client.post("/api/memory/topics", params=scope, json=topic_body)
    assert r.status_code == 200
    topic = r.json()
    validate_http_response("POST", "/api/memory/topics", r.status_code, topic)

    rename_body = {"display_label": "实验主题二"}
    validate_http_request("PATCH", "/api/memory/topics/{topic_id}", rename_body)
    r = app_client.patch(f"/api/memory/topics/{topic['topic_id']}", params=scope, json=rename_body)
    assert r.status_code == 200
    validate_http_response("PATCH", "/api/memory/topics/{topic_id}", r.status_code, r.json())

    r = app_client.delete(f"/api/memory/topics/{topic['topic_id']}", params=scope)
    assert r.status_code == 204
    validate_http_response("DELETE", "/api/memory/topics/{topic_id}", r.status_code)
