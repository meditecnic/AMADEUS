"""Black-box protocol contract tests against contracts/protocol.v1.json.

Verifies four guarantees with zero private-attribute coupling:
1. The contract validator fails immediately on unknown frame types, missing
   required fields, invalid status/enum values (including filtered display_only),
   unexpected fields, undocumented close codes, missing/wrong HTTP media types,
   non-empty bodies on empty responses, invalid HTTP query constraints, or
   undocumented HTTP payloads.
2. Every live FastAPI HTTP and WebSocket route is accounted for in the frozen
   contract (no drift between router table and contract).
3. Every outbound /ws/chat and /ws/voice frame and close code is validated at
   the ASGI send boundary (so trailing frames emitted after a client stops
   reading cannot slip past), and every declared server_to_client frame type
   for both /ws/chat (26/26) and /ws/voice (23/23, including shared-session v2
   passthrough) is emitted live and enforced by exact set-equality assertions.
4. All 70/70 frontend-called HTTP endpoints are executed live against the real
   FastAPI app with strict media-type, header, and schema validation, enforced
   by an exact 70/70 coverage set-equality assertion plus live checks of key
   frontend-handled error branches (206/416/404, 409 data_unavailable, 422).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import json
import threading
import wave
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from pipeline_patch import patch_pipeline
from app.domain.segments import AudioErrorCode, SegmentPipeline
from app.main import app
from app.services.tts_queue import TTSServiceError
from tests.contract_validator import (
    CONTRACT_PATH,
    ContractViolationError,
    load_contract,
    validate_http_query,
    validate_http_request,
    validate_http_response,
    validate_ws_close_code,
    validate_ws_frame,
)

ORIGIN = {"origin": "http://localhost:1420"}

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_TINY_OGG = b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00contract-ogg-payload"


def _make_minimal_wav(duration_ms: int = 80, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(sample_rate * duration_ms / 1000))
    return buf.getvalue()


class _ContractValidatingASGI:
    """ASGI boundary wrapper validating EVERY outbound WS frame and close code."""

    def __init__(self, inner_app):
        self.inner_app = inner_app
        self.observed_ws: dict[str, set[str]] = {"/ws/chat": set(), "/ws/voice": set()}
        self.observed_close_codes: dict[str, set[int]] = {"/ws/chat": set(), "/ws/voice": set()}
        self.violations: list[ContractViolationError] = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket" or scope.get("path") not in self.observed_ws:
            return await self.inner_app(scope, receive, send)
        path = scope["path"]

        async def checked_send(message):
            msg_type = message.get("type")
            if msg_type == "websocket.send":
                text = message.get("text")
                if text is not None:
                    try:
                        payload = json.loads(text)
                        validate_ws_frame(path, "server_to_client", payload)
                    except ContractViolationError as exc:
                        self.violations.append(exc)
                        raise
                    except Exception as exc:
                        err = ContractViolationError(f"{path}: invalid JSON text frame: {exc}")
                        self.violations.append(err)
                        raise err from exc
                    self.observed_ws[path].add(payload["type"])
            elif msg_type == "websocket.close":
                code = message.get("code", 1000)
                try:
                    validate_ws_close_code(path, code)
                except ContractViolationError as exc:
                    self.violations.append(exc)
                    raise
                self.observed_close_codes[path].add(code)
            return await send(message)

        return await self.inner_app(scope, receive, checked_send)


@pytest.fixture
def contract_client(isolated_provider_credentials, tmp_path, monkeypatch):
    """Run the real ASGI app behind _ContractValidatingASGI (outbound WS boundary check)."""
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()

    validator = _ContractValidatingASGI(app)
    with TestClient(
        validator,
        base_url="http://localhost",
        headers={"host": "localhost", "origin": "http://localhost:1420"},
    ) as client:
        yield client, validator
    reset_initialization_cache()
    assert not validator.violations, f"Outbound ASGI WS contract violations: {validator.violations}"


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


def _ws_recv(ws, endpoint: str) -> dict[str, Any]:
    frame = ws.receive_json()
    validate_ws_frame(endpoint, "server_to_client", frame)
    return frame


def _recv_until(
    ws,
    endpoint: str,
    target_types: set[str],
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for _ in range(limit):
        frame = _ws_recv(ws, endpoint)
        frames.append(frame)
        if frame["type"] in target_types:
            return frames
    raise AssertionError(
        f"Did not receive any of {sorted(target_types)} within {limit} frames; "
        f"got {[f.get('type') for f in frames]}"
    )


def _assert_http(
    response,
    method: str,
    path_template: str,
    observed_http: set[str] | None = None,
) -> Any:
    ct = response.headers.get("content-type")
    if ct and ct.split(";", 1)[0].strip().lower() == "application/json" and response.content:
        body: Any = response.json()
    else:
        body = response.content
    validate_http_response(
        method,
        path_template,
        response.status_code,
        body,
        content_type=ct,
        headers=response.headers,
    )
    if observed_http is not None and 200 <= response.status_code < 300:
        observed_http.add(f"{method.upper()} {path_template}")
    return body


def _build_valid_asset_pack_dir(root: Path) -> Path:
    from app.services import asset_pack_installer as installer

    root.mkdir(parents=True, exist_ok=True)
    for rel in installer.REQUIRED_FILES:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".png"):
            target.write_bytes(_TINY_PNG + rel.encode("utf-8"))
        elif rel.endswith(".ogg"):
            target.write_bytes(_TINY_OGG + rel.encode("utf-8"))
        else:
            target.write_bytes(b"contract-asset")
    (root / "manifest.json").write_text(
        json.dumps({"format": 1, "name": "Contract Pack", "version": "1.0.0"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (root / "README.md").write_text("# Contract Asset Pack\n", encoding="utf-8")
    return root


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
    assert contract["websockets"]["/ws/voice"]["client_status"] == "no_desktop_client"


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

    # display_only is silently skipped by backend and must not be allowed in segment.audio_error.
    with pytest.raises(ContractViolationError, match="not in enum"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {
                "type": "segment.audio_error",
                "conversation_id": "conv-1",
                "turn_id": "turn-1",
                "generation": 1,
                "segment_id": 0,
                "reason": "display_only",
                "emotion": "neutral",
            },
        )


def test_validator_rejects_invalid_status_enum_and_close_code():
    with pytest.raises(ContractViolationError, match="not in enum"):
        validate_ws_frame(
            "/ws/chat",
            "server_to_client",
            {"type": "status", "dsk": "thinking", "state": "bogus_state"},
        )
    # 1012 is valid on both /ws/chat and /ws/voice (Uvicorn graceful shutdown).
    validate_ws_close_code("/ws/chat", 1012)
    validate_ws_close_code("/ws/voice", 1012)
    with pytest.raises(ContractViolationError, match="undocumented WebSocket close code"):
        validate_ws_close_code("/ws/chat", 4999)
    with pytest.raises(ContractViolationError, match="undocumented WebSocket close code"):
        validate_ws_close_code("/ws/voice", 1013)


def test_validator_rejects_invalid_http_response_media_type_empty_and_query():
    with pytest.raises(ContractViolationError, match="missing required field 'status'"):
        validate_http_response("GET", "/health", 200, {"ok": True}, content_type="application/json")
    with pytest.raises(ContractViolationError, match="undocumented status code"):
        validate_http_response("GET", "/health", 418, {"detail": "teapot"}, content_type="application/json")
    # Missing or wrong content_type on binary/zip/asset responses must fail.
    with pytest.raises(ContractViolationError, match="missing content-type"):
        validate_http_response("GET", "/api/data/export", 200)
    with pytest.raises(ContractViolationError, match="expected content-type 'application/zip'"):
        validate_http_response("GET", "/api/data/export", 200, b"{}", content_type="application/json")
    with pytest.raises(ContractViolationError, match="missing content-type"):
        validate_http_response("GET", "/api/asset-pack/{path}", 200, b"png")
    with pytest.raises(ContractViolationError, match="not in"):
        validate_http_response("GET", "/api/asset-pack/{path}", 200, b"<html>", content_type="text/html")
    # 206 Partial Content without Content-Range must fail.
    with pytest.raises(ContractViolationError, match="missing required response header 'content-range'"):
        validate_http_response("GET", "/api/asset-pack/{path}", 206, b"0123", content_type="audio/ogg")
    # Non-empty body on an "empty" (204) response must fail.
    with pytest.raises(ContractViolationError, match="expected empty body"):
        validate_http_response("DELETE", "/api/conversations/{conversation_id}", 204, {"unexpected": True})
    # Wrong content-type on JSON response must fail.
    with pytest.raises(ContractViolationError, match="expected content-type 'application/json'"):
        validate_http_response("GET", "/health", 200, {"status": "ok"}, content_type="text/plain")
    # Query constraint violations on usage and export must fail.
    with pytest.raises(ContractViolationError, match="conversation_id"):
        validate_http_query("GET", "/api/data/usage", {"range": "conversation"})
    with pytest.raises(ContractViolationError, match="maximum"):
        validate_http_query("GET", "/api/data/usage", {"range": "month", "tz": 841})
    with pytest.raises(ContractViolationError, match="minimum"):
        validate_http_query("GET", "/api/data/usage", {"range": "month", "tz": -841})
    with pytest.raises(ContractViolationError, match="not allowed"):
        validate_http_query("GET", "/api/data/export", {"kind": "memory", "format": "md"})
    with pytest.raises(ContractViolationError, match="forbidden"):
        validate_http_query("GET", "/api/data/export", {"kind": "memory", "format": "json", "conversation_id": "c1"})


def test_asgi_boundary_catches_illegal_frame_emitted_after_terminal_frame(
    isolated_provider_credentials, tmp_path, monkeypatch
):
    """Prove outbound ASGI validation catches extra frames sent after the client stops reading."""
    from app.db import reset_initialization_cache
    from app.routers import chat_ws

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    patch_pipeline(monkeypatch, "deepseek_service", _StubDeepSeek())
    patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())

    class _TrailingExtraFrameInjector:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] != "websocket" or scope.get("path") != "/ws/chat":
                return await self.inner(scope, receive, send)

            async def injecting_send(message):
                await send(message)
                if message.get("type") == "websocket.send" and message.get("text"):
                    parsed = json.loads(message["text"])
                    if parsed.get("type") == "status" and parsed.get("state") == "done":
                        await send({"type": "websocket.send", "text": json.dumps({"type": "review.extra"})})

            return await self.inner(scope, receive, injecting_send)

    validator = _ContractValidatingASGI(_TrailingExtraFrameInjector(app))
    try:
        with TestClient(
            validator,
            base_url="http://localhost",
            headers={"host": "localhost", "origin": "http://localhost:1420"},
        ) as client:
            with client.websocket_connect("/ws/chat?session_id=trailing-extra", headers=ORIGIN) as ws:
                _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 1, "client": "desktop", "enable_tts": True})
                assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"
                _ws_send(ws, "/ws/chat", {"type": "tts_debug", "emotion": "neutral", "content": "テストです。"})
                # Stop reading right at status(done) — never call receive_json() for review.extra.
                for _ in range(20):
                    frame = _ws_recv(ws, "/ws/chat")
                    if frame["type"] == "status" and frame["state"] == "done":
                        break
    finally:
        reset_initialization_cache()

    assert any("undocumented frame type 'review.extra'" in str(err) for err in validator.violations), (
        f"Expected ASGI boundary validator to catch trailing review.extra frame, got {validator.violations}"
    )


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
# 3. Live /ws/chat ASGI-boundary validation (100% server_to_client coverage)
# ---------------------------------------------------------------------------

def test_ws_chat_all_contract_server_frames_emitted_and_validated(contract_client, monkeypatch):
    from app.routers import chat_ws
    from app.services import provider_runtime

    client, validator = contract_client

    # --- 3A. v2 mainline turn, controls, error, switches ---
    stub_ds = _StubDeepSeek()
    stub_tts = _StubTTSManager()
    patch_pipeline(monkeypatch, "deepseek_service", stub_ds)
    patch_pipeline(monkeypatch, "tts_manager", stub_tts)

    with client.websocket_connect("/ws/chat?session_id=contract-v2", headers=ORIGIN) as ws:
        # Unauthenticated frames trigger contract-valid error / switch_error / runtime_error.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "unauth"})
        assert _ws_recv(ws, "/ws/chat")["type"] == "error"

        _ws_send(ws, "/ws/chat", {"type": "worldline.switch", "request_id": "wl-unauth", "target_worldline": "beta"})
        unauth_wl = _ws_recv(ws, "/ws/chat")
        assert unauth_wl["type"] == "worldline.switch_error"
        assert unauth_wl["code"] == "unauthenticated"

        _ws_send(ws, "/ws/chat", {"type": "session.set_runtime", "request_id": "rt-unauth", "read_only": True})
        unauth_rt = _ws_recv(ws, "/ws/chat")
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
        ready = _ws_recv(ws, "/ws/chat")
        assert ready["type"] == "session.ready"
        assert ready["conversation_mode"] == "draft"
        assert ready["worldline"] == "steins_gate"

        # Ping is accepted silently without emitting undocumented frames.
        _ws_send(ws, "/ws/chat", {"type": "ping"})

        # Runtime read-only probe + error case.
        _ws_send(ws, "/ws/chat", {"type": "session.set_runtime", "request_id": "rt-1", "read_only": True})
        assert _ws_recv(ws, "/ws/chat")["type"] == "session.runtime_updated"

        _ws_send(
            ws,
            "/ws/chat",
            {"type": "session.set_runtime", "request_id": "rt-bad", "provider_id": "nonexistent"},
        )
        rt_err = _ws_recv(ws, "/ws/chat")
        assert rt_err["type"] == "session.runtime_error"
        assert rt_err["code"] == "unknown_provider"

        # config_update emits config_applied when reasoning_effort is provided.
        _ws_send(ws, "/ws/chat", {"type": "config_update", "reasoning_effort": "high"})
        assert _ws_recv(ws, "/ws/chat")["type"] == "config_applied"

        # Full v2 chat turn -> turn.started, status(thinking), segment.ready, segment.audio, status(done), turn.completed.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "你好红莉栖"})
        turn_frames = _recv_until(ws, "/ws/chat", {"turn.completed"})
        turn_types = {f["type"] for f in turn_frames}
        assert {"turn.started", "segment.ready", "segment.audio", "turn.completed"}.issubset(turn_types)
        assert any(f["type"] == "status" and f["state"] == "thinking" for f in turn_frames)
        assert any(f["type"] == "status" and f["state"] == "done" for f in turn_frames)
        conv_id = next(f["conversation_id"] for f in turn_frames if f["type"] == "turn.started")

        # Stage 2 chat.send fields: another conversation, unknown attachments, or an unopened voice preview.
        for extra, code in (
            ({"conversation_id": "another-conversation"}, "send_conversation_not_found"),
            ({"conversation_id": conv_id, "attachment_ids": ["a1"]}, "send_invalid"),
            ({"voice_preview_id": "p1"}, "send_not_open"),
        ):
            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "看看这个", **extra})
            refused = _ws_recv(ws, "/ws/chat")
            assert refused["type"] == "error"
            assert refused["code"] == code
            assert refused["code"] in load_contract()["definitions"]["chat_send_rejection_code"]["enum"]
            assert refused["recoverable"] is True

        # A picture with no words is a valid send shape; an unknown attachment id is rejected as send_invalid.
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "", "attachment_ids": ["a1"]})
        assert _ws_recv(ws, "/ws/chat")["code"] == "send_invalid"
        with pytest.raises(ContractViolationError):
            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": ""})
        with pytest.raises(ContractViolationError):
            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "", "attachment_ids": []})

        # voice.stop emits status(state="voice_stopped").
        _ws_send(ws, "/ws/chat", {"type": "voice.stop"})
        stopped = _ws_recv(ws, "/ws/chat")
        assert stopped["type"] == "status"
        assert stopped["state"] == "voice_stopped"

        # conversation.switch error + success.
        _ws_send(ws, "/ws/chat", {"type": "conversation.switch", "request_id": "sw-404", "conversation_id": "missing-conv"})
        sw_err = _ws_recv(ws, "/ws/chat")
        assert sw_err["type"] == "conversation.switch_error"
        assert sw_err["code"] == "conversation_not_found"

        _ws_send(ws, "/ws/chat", {"type": "conversation.switch", "request_id": "sw-ok", "conversation_id": conv_id})
        sw_ok = _ws_recv(ws, "/ws/chat")
        assert sw_ok["type"] == "conversation.switched"
        assert sw_ok["conversation_id"] == conv_id

        # worldline.switch success.
        _ws_send(
            ws,
            "/ws/chat",
            {"type": "worldline.switch", "request_id": "wl-beta", "target_worldline": "beta", "conversation_mode": "draft"},
        )
        wl_ok = _ws_recv(ws, "/ws/chat")
        assert wl_ok["type"] == "worldline.switched"
        assert wl_ok["worldline"] == "beta"

    # --- 3B. Queue (turn.accepted, conversation.turn_state), segment.audio_error,
    #         and turn.translation_repaired ---
    stub_ds_q = _StubDeepSeek(gate_first_turn=True, fail_first_translation=True)
    stub_tts_err = _StubTTSManager(fail_code=AudioErrorCode.SERVICE_UNAVAILABLE)
    patch_pipeline(monkeypatch, "deepseek_service", stub_ds_q)
    patch_pipeline(monkeypatch, "tts_manager", stub_tts_err)

    try:
        with client.websocket_connect("/ws/chat?session_id=contract-queue-repair", headers=ORIGIN) as ws:
            _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft", "client": "desktop"})
            assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "第一句"})
            _recv_until(ws, "/ws/chat", {"turn.started"})
            assert stub_ds_q.started.wait(timeout=5.0)

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "第二句排队"})
            queued_frames = _recv_until(ws, "/ws/chat", {"conversation.turn_state"})
            accepted = next(f for f in queued_frames if f["type"] == "turn.accepted")
            assert accepted["queued"] is True

            _ws_send(ws, "/ws/chat", {"type": "turn.withdraw", "task_id": accepted["task_id"]})
            withdraw_state = _recv_until(ws, "/ws/chat", {"conversation.turn_state"})[-1]
            assert accepted["task_id"] not in withdraw_state["queued"]

            # Release turn 1 -> segment.ready (with translation_error), segment.audio_error,
            # turn.completed, followed by background turn.translation_repaired.
            stub_ds_q.release.set()
            done_frames = _recv_until(ws, "/ws/chat", {"turn.translation_repaired"})
            assert any(f["type"] == "segment.audio_error" and f["reason"] == "service_unavailable" for f in done_frames)
            assert any(f["type"] == "segment.ready" and f.get("translation_error") == "translation_unavailable" for f in done_frames)
            assert any(f["type"] == "turn.completed" for f in done_frames)
            repaired = next(f for f in done_frames if f["type"] == "turn.translation_repaired")
            assert repaired["content"] == "我、我才不是在担心你呢。"
    finally:
        stub_ds_q.release.set()

    # --- 3C. Live turn.heartbeat; a withdrawn queued task ends with turn.cancelled and a cancelled
    # started task ends once, with turn.history_saved after its interruption notice is stored ---
    class _FastHeartbeatPipeline(SegmentPipeline):
        def __init__(self, *args, **kwargs):
            kwargs["heartbeat_interval"] = 0.08
            super().__init__(*args, **kwargs)

    stub_ds_hb = _StubDeepSeek(gate_first_turn=True)
    patch_pipeline(monkeypatch, "SegmentPipeline", _FastHeartbeatPipeline)
    patch_pipeline(monkeypatch, "deepseek_service", stub_ds_hb)
    patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())

    try:
        with client.websocket_connect("/ws/chat?session_id=contract-hb-cancel", headers=ORIGIN) as ws:
            _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft", "client": "desktop", "enable_tts": False})
            assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "等待心跳并取消"})
            assert stub_ds_hb.started.wait(timeout=5.0)
            hb_frames = _recv_until(ws, "/ws/chat", {"turn.heartbeat"})
            assert any(f["type"] == "turn.heartbeat" for f in hb_frames)
            running = next(f["task_id"] for f in hb_frames if f["type"] == "turn.accepted")

            _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "排队后撤回"})
            queued = next(
                f for f in _recv_until(ws, "/ws/chat", {"turn.accepted"}) if f["type"] == "turn.accepted"
            )
            assert queued["queued"] is True
            _ws_send(ws, "/ws/chat", {"type": "turn.withdraw", "task_id": queued["task_id"]})
            withdrawn = _recv_until(ws, "/ws/chat", {"turn.cancelled"})
            assert withdrawn[-1]["turn_id"] == queued["task_id"]

            _ws_send(ws, "/ws/chat", {"type": "turn.cancel"})
            ended = _recv_until(ws, "/ws/chat", {"turn.history_saved"})
            assert ended[-1]["turn_id"] == running
            assert not [f for f in ended if f["type"] == "turn.cancelled"]
    finally:
        stub_ds_hb.release.set()

    patch_pipeline(monkeypatch, "SegmentPipeline", SegmentPipeline)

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
    patch_pipeline(monkeypatch, "deepseek_service", stub_ds_mem)
    monkeypatch.setattr(provider_runtime.deepseek_service, "complete_json", _stub_memory_complete_json)
    cred_resp = client.post(
        "/api/providers/deepseek/credentials",
        json={"api_key": "sk-contract-stub-0123456789012345"},
    )
    assert cred_resp.status_code == 200

    with client.websocket_connect("/ws/chat?session_id=contract-memory-events", headers=ORIGIN) as ws:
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
        assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"

        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "我今天在秋叶原喝了抹茶拿铁，我喜欢抹茶拿铁"})
        t1_frames = _recv_until(ws, "/ws/chat", {"turn.completed"})
        recorded = next((f for f in t1_frames if f["type"] == "memory.recorded"), None)
        if recorded is None:
            recorded = _recv_until(ws, "/ws/chat", {"memory.recorded"})[-1]
        assert recorded["type"] == "memory.recorded"
        assert len(recorded["changes"]) >= 1

        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "今天在秋叶原喝了抹茶拿铁还记得吗？"})
        t2_frames = _recv_until(ws, "/ws/chat", {"turn.completed"})
        assert any(f["type"] == "memory.referenced" and len(f["items"]) >= 1 for f in t2_frames), (
            f"Expected memory.referenced before turn.completed; got {[f['type'] for f in t2_frames]}"
        )

    # --- 3E. Legacy v1 frames (text_chunk, audio_chunk, translation) + interrupt-signal + tts_debug ---
    patch_pipeline(monkeypatch, "deepseek_service", _StubDeepSeek())
    patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())

    with client.websocket_connect("/ws/chat?session_id=contract-v1", headers=ORIGIN) as ws:
        _ws_send(ws, "/ws/chat", {"type": "auth", "protocol_version": 1, "client": "desktop", "enable_tts": True})
        assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"

        _ws_send(ws, "/ws/chat", {"type": "chat", "content": "测试旧协议"})
        frames = _recv_until(ws, "/ws/chat", {"status"}, limit=30)
        while not (frames[-1]["type"] == "status" and frames[-1]["state"] == "done"):
            frames.append(_ws_recv(ws, "/ws/chat"))
        types = {f["type"] for f in frames}
        assert {"status", "text_chunk", "audio_chunk", "translation"}.issubset(types)

        _ws_send(ws, "/ws/chat", {"type": "interrupt-signal"})
        int_frames = _recv_until(ws, "/ws/chat", {"status"})
        assert any(f["type"] == "text_chunk" and f.get("degraded_reason") == "interrupted" for f in int_frames)

        _ws_send(ws, "/ws/chat", {"type": "tts_debug", "emotion": "neutral", "content": "テストです。"})
        dbg_frames = []
        for _ in range(20):
            frame = _ws_recv(ws, "/ws/chat")
            dbg_frames.append(frame)
            if frame["type"] == "status" and frame["state"] == "done":
                break
        assert any(f["type"] == "audio_chunk" for f in dbg_frames)

    # Exact coverage gate measured at the ASGI outbound boundary.
    assert not validator.violations
    expected_chat = set(load_contract()["websockets"]["/ws/chat"]["server_to_client"])
    observed_chat = validator.observed_ws["/ws/chat"]
    assert observed_chat == expected_chat, (
        f"/ws/chat contract server frame coverage mismatch: "
        f"missing={sorted(expected_chat - observed_chat)}, extra={sorted(observed_chat - expected_chat)}"
    )


def test_ws_close_codes_conform_to_contract(contract_client, monkeypatch):
    from app.security import local_transport

    client, validator = contract_client

    # Disallowed origin -> 4403 on both /ws/chat and /ws/voice.
    for endpoint in ("/ws/chat?session_id=close-origin", "/ws/voice?session_id=close-origin"):
        path = endpoint.split("?", 1)[0]
        with client.websocket_connect(endpoint, headers={"origin": "https://evil.example"}) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4403
            validate_ws_close_code(path, exc_info.value.code)

    # Missing local auth token when LOCAL_API_TOKEN is enabled -> 4401 on both endpoints.
    monkeypatch.setattr(local_transport, "LOCAL_API_TOKEN", b"contract-test-token")
    for endpoint in ("/ws/chat?session_id=close-auth", "/ws/voice?session_id=close-auth"):
        path = endpoint.split("?", 1)[0]
        with client.websocket_connect(endpoint, headers=ORIGIN) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()
            assert exc_info.value.code == 4401
            validate_ws_close_code(path, exc_info.value.code)
    monkeypatch.setattr(local_transport, "LOCAL_API_TOKEN", b"")

    # Second connection on same session replaces first -> 4409.
    with client.websocket_connect("/ws/chat?session_id=close-replace", headers=ORIGIN) as ws1:
        _ws_send(ws1, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft"})
        assert _ws_recv(ws1, "/ws/chat")["type"] == "session.ready"
        with client.websocket_connect("/ws/chat?session_id=close-replace", headers=ORIGIN) as ws2:
            _ws_send(ws2, "/ws/chat", {"type": "auth", "protocol_version": 2, "conversation_mode": "draft"})
            assert _ws_recv(ws2, "/ws/chat")["type"] == "session.ready"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws1.receive_text()
            assert exc_info.value.code == 4409
            validate_ws_close_code("/ws/chat", exc_info.value.code)

    assert {4401, 4403, 4409}.issubset(validator.observed_close_codes["/ws/chat"])
    assert {4401, 4403}.issubset(validator.observed_close_codes["/ws/voice"])


# ---------------------------------------------------------------------------
# 4. Live /ws/voice ASGI-boundary validation (standalone + shared v2 session)
# ---------------------------------------------------------------------------

def test_ws_voice_all_contract_server_frames_emitted_and_validated(contract_client, monkeypatch):
    from app import models
    from app.routers import chat_ws, voice_ws
    from app.services.conversations import conversation_service
    from app.services.memory_v11 import jobs as memory_jobs

    client, validator = contract_client
    stub_ds = _StubDeepSeek()
    stub_tts = _StubTTSManager()
    patch_pipeline(monkeypatch, "deepseek_service", stub_ds)
    patch_pipeline(monkeypatch, "tts_manager", stub_tts)

    transcript_state = {"text": "红莉栖你好"}

    async def stub_transcribe(_self, pcm: bytes, sample_rate: int, channels: int):
        return (transcript_state["text"], "happy", 0.92)

    monkeypatch.setattr(type(voice_ws.speech_service), "transcribe_pcm", stub_transcribe)

    def _drain_voice_until(ws, stop_condition, *, limit: int = 80) -> tuple[list[dict[str, Any]], bool]:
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
                frames.append(payload)
                if stop_condition(payload):
                    return frames, got_binary
        raise AssertionError(f"Voice drain hit limit={limit}; got {[f['type'] for f in frames]}")

    # --- 4A. Standalone /ws/voice session (13 native voice frames) ---
    with client.websocket_connect("/ws/voice?session_id=contract-voice&worldline=steins_gate", headers=ORIGIN) as ws:
        _ws_send(ws, "/ws/voice", {"type": "ping"})
        assert _ws_recv(ws, "/ws/voice")["type"] == "pong"

        _ws_send(ws, "/ws/voice", {"type": "auth"})
        ready = _ws_recv(ws, "/ws/voice")
        assert ready["type"] == "voice.ready"
        assert ready["worldline"] == "steins_gate"

        # Invalid audio format -> voice.error(code="invalid_audio_format").
        ws.send_json({"type": "voice.start", "sample_rate": 12345, "channels": 1})
        fmt_err = _ws_recv(ws, "/ws/voice")
        assert fmt_err["type"] == "voice.error"
        assert fmt_err["code"] == "invalid_audio_format"

        # Valid voice.start + too-short commit -> voice.discarded.
        _ws_send(ws, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
        _ws_send(ws, "/ws/voice", {"type": "voice.commit"})
        discarded = _ws_recv(ws, "/ws/voice")
        assert discarded["type"] == "voice.discarded"
        assert discarded["reason"] == "too_short"

        # voice.cancel -> voice.cancelled.
        _ws_send(ws, "/ws/voice", {"type": "voice.cancel"})
        assert _ws_recv(ws, "/ws/voice")["type"] == "voice.cancelled"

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

    # --- 4B. Shared session_id with v2 /ws/chat -> forwards chat v2 frames onto /ws/voice ---
    shared_sid = "contract-voice-shared-v2"

    async def _seed_shared_episodic() -> None:
        conv = await conversation_service.create(shared_sid, "steins_gate", identity_mode="self")
        mid = await models.save_message(
            shared_sid, "user", "今天在秋叶原喝了抹茶拿铁", worldline="steins_gate", conversation_id=conv["id"], turn_id="seed-v2"
        )
        job = await memory_jobs.enqueue_memory_job(
            session_id=shared_sid,
            worldline="steins_gate",
            identity_mode="self",
            conversation_id=conv["id"],
            source_message_id=mid,
            pipeline_version="memory-v11-1",
            provider_id="deepseek",
            model_id="deepseek-chat",
        )

        async def _seed_completion(**kwargs):
            return {
                "observations": [
                    {
                        "observation_ref": "0",
                        "display_text": "今天在秋叶原喝了抹茶拿铁",
                        "semantic": {"subject": "user", "predicate": "drank", "object": {"name": "抹茶拿铁"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "episodic",
                        "confidence": 0.97,
                    }
                ],
                "operations": [
                    {"op": "CREATE", "observation_ref": "0", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"}
                ],
            }

        res = await memory_jobs.process_memory_job(job_id=job["job_id"], memory_completion=_seed_completion)
        assert res["state"] == "completed"
        return conv["id"]

    seeded_conv_id = client.portal.call(_seed_shared_episodic)

    class _FastVoiceHeartbeatPipeline(SegmentPipeline):
        def __init__(self, *args, **kwargs):
            kwargs["heartbeat_interval"] = 0.05
            super().__init__(*args, **kwargs)

    patch_pipeline(monkeypatch, "SegmentPipeline", _FastVoiceHeartbeatPipeline)

    # First authenticate v2 on /ws/chat with shared_sid, then open /ws/voice on the same session_id.
    with client.websocket_connect(f"/ws/chat?session_id={shared_sid}", headers=ORIGIN) as chat_socket:
        _ws_send(
            chat_socket,
            "/ws/chat",
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": seeded_conv_id,
                "worldline": "steins_gate",
                "default_identity_mode": "self",
                "client": "desktop",
                "enable_tts": True,
            },
        )
        assert _ws_recv(chat_socket, "/ws/chat")["type"] == "session.ready"

        with client.websocket_connect(
            f"/ws/voice?session_id={shared_sid}&worldline=steins_gate", headers=ORIGIN
        ) as voice_socket:
            _ws_send(voice_socket, "/ws/voice", {"type": "auth"})
            assert _ws_recv(voice_socket, "/ws/voice")["type"] == "voice.ready"

            # Shared utterance 1: gated stream -> turn.started, turn.heartbeat, segment.ready,
            # segment.audio, memory.referenced, turn.completed.
            stub_shared_1 = _StubDeepSeek(gate_first_turn=True)
            patch_pipeline(monkeypatch, "deepseek_service", stub_shared_1)
            patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())
            transcript_state["text"] = "今天在秋叶原喝了抹茶拿铁还记得吗？"
            try:
                _ws_send(voice_socket, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
                voice_socket.send_bytes(b"\x01\x00" * 16000)
                _ws_send(voice_socket, "/ws/voice", {"type": "voice.commit"})
                assert stub_shared_1.started.wait(timeout=5.0)
                hb_frames, _ = _drain_voice_until(voice_socket, lambda p: p["type"] == "turn.heartbeat")
                assert any(f["type"] == "turn.started" for f in hb_frames)
                stub_shared_1.release.set()
                s1_frames, _ = _drain_voice_until(voice_socket, lambda p: p["type"] == "turn.completed")
                assert {"segment.ready", "segment.audio", "memory.referenced", "turn.completed"}.issubset(
                    {f["type"] for f in s1_frames}
                )
            finally:
                stub_shared_1.release.set()

            # Shared utterance 2: TTS fails + first translation fails -> segment.audio_error + turn.translation_repaired.
            patch_pipeline(monkeypatch, "SegmentPipeline", SegmentPipeline)
            patch_pipeline(monkeypatch, "deepseek_service", _StubDeepSeek(fail_first_translation=True))
            patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager(fail_code=AudioErrorCode.SERVICE_UNAVAILABLE))
            _ws_send(voice_socket, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
            voice_socket.send_bytes(b"\x01\x00" * 16000)
            _ws_send(voice_socket, "/ws/voice", {"type": "voice.commit"})
            s2_frames, _ = _drain_voice_until(voice_socket, lambda p: p["type"] == "turn.translation_repaired")
            assert any(f["type"] == "segment.audio_error" for f in s2_frames)
            assert any(f["type"] == "turn.translation_repaired" for f in s2_frames)

            # Shared utterance 3: a gated stream reaches the turn deadline -> turn.cancelled +
            # turn.history_saved on /ws/voice. Chat's turn.cancel only reaches chat turns.
            stub_shared_cancel = _StubDeepSeek(gate_first_turn=True)
            patch_pipeline(monkeypatch, "deepseek_service", stub_shared_cancel)
            patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())
            patch_pipeline(monkeypatch, "TURN_TIMEOUT_SECONDS", 0.5)
            try:
                _ws_send(voice_socket, "/ws/voice", {"type": "voice.start", "sample_rate": 16000, "channels": 1})
                voice_socket.send_bytes(b"\x01\x00" * 16000)
                _ws_send(voice_socket, "/ws/voice", {"type": "voice.commit"})
                assert stub_shared_cancel.started.wait(timeout=5.0)
                cancel_seen: set[str] = set()
                for _ in range(40):
                    raw = voice_socket.receive()
                    if raw.get("text") is not None:
                        payload = json.loads(raw["text"])
                        validate_ws_frame("/ws/voice", "server_to_client", payload)
                        cancel_seen.add(payload["type"])
                        if {"turn.cancelled", "turn.history_saved"}.issubset(cancel_seen):
                            break
                assert {"turn.cancelled", "turn.history_saved"}.issubset(cancel_seen), (
                    f"Expected turn.cancelled + turn.history_saved on shared /ws/voice, saw {sorted(cancel_seen)}"
                )
            finally:
                stub_shared_cancel.release.set()

    # Exact coverage gate measured at the ASGI outbound boundary (23/23 frames).
    assert not validator.violations
    expected_voice = set(load_contract()["websockets"]["/ws/voice"]["server_to_client"])
    observed_voice = validator.observed_ws["/ws/voice"]
    assert observed_voice == expected_voice, (
        f"/ws/voice contract server frame coverage mismatch: "
        f"missing={sorted(expected_voice - observed_voice)}, extra={sorted(observed_voice - expected_voice)}"
    )


# ---------------------------------------------------------------------------
# 5. Live HTTP contract validation across ALL 70/70 frontend API endpoints
# ---------------------------------------------------------------------------

def _exercise_http_main(app_client, tmp_path, monkeypatch, observed_http: set[str]) -> None:
    from app import models
    from app.routers import chat_ws
    from app.services import data_startup, provider_runtime
    from app.services.memory_v11 import diaries as memory_diaries
    from app.services.memory_v11 import jobs as memory_jobs

    # 5.1 Health (2)
    r = app_client.get("/health")
    assert r.status_code == 200
    _assert_http(r, "GET", "/health", observed_http)

    r = app_client.get("/health/dependencies")
    assert r.status_code == 200
    _assert_http(r, "GET", "/health/dependencies", observed_http)

    # 5.2 Auth (3) + live 401 error branch
    r = app_client.get("/api/auth/state")
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/auth/state", observed_http)

    login_body = {"passcode": None}
    validate_http_request("POST", "/api/auth/login", login_body)
    r = app_client.post("/api/auth/login", json=login_body)
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/auth/login", observed_http)

    set_pc = {"current": None, "new": "el-psy-kongroo"}
    validate_http_request("PUT", "/api/auth/passcode", set_pc)
    r = app_client.put("/api/auth/passcode", json=set_pc)
    assert r.status_code == 200
    _assert_http(r, "PUT", "/api/auth/passcode", observed_http)

    bad_login = app_client.post("/api/auth/login", json={"passcode": "wrong-code"})
    assert bad_login.status_code == 401
    _assert_http(bad_login, "POST", "/api/auth/login")

    clear_pc = {"current": "el-psy-kongroo", "new": None}
    validate_http_request("PUT", "/api/auth/passcode", clear_pc)
    r = app_client.put("/api/auth/passcode", json=clear_pc)
    assert r.status_code == 200
    _assert_http(r, "PUT", "/api/auth/passcode", observed_http)

    # 5.3 Conversations CRUD + messages + replay + truncate + forget + delete (8)
    create_body = {"session_id": "http-contract", "worldline": "steins_gate", "identity_mode": "okabe"}
    validate_http_request("POST", "/api/conversations", create_body)
    r = app_client.post("/api/conversations", json=create_body)
    assert r.status_code == 201
    conv = _assert_http(r, "POST", "/api/conversations", observed_http)
    conv_id = conv["id"]

    r = app_client.get("/api/conversations", params={"session_id": "http-contract", "worldline": "steins_gate"})
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/conversations", observed_http)

    patch_body = {"title": "契约测试会话", "is_pinned": True}
    validate_http_request("PATCH", "/api/conversations/{conversation_id}", patch_body)
    r = app_client.patch(
        f"/api/conversations/{conv_id}",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
        json=patch_body,
    )
    assert r.status_code == 200
    _assert_http(r, "PATCH", "/api/conversations/{conversation_id}", observed_http)

    # Run 1 real v2 WS turn on conv_id with TTS enabled to archive replayable audio + messages.
    patch_pipeline(monkeypatch, "deepseek_service", _StubDeepSeek())
    patch_pipeline(monkeypatch, "tts_manager", _StubTTSManager())
    with app_client.websocket_connect("/ws/chat?session_id=http-contract", headers=ORIGIN) as ws:
        _ws_send(
            ws,
            "/ws/chat",
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "worldline": "steins_gate",
                "client": "desktop",
                "enable_tts": True,
            },
        )
        assert _ws_recv(ws, "/ws/chat")["type"] == "session.ready"
        _ws_send(ws, "/ws/chat", {"type": "chat.send", "content": "回放与截断测试"})
        _recv_until(ws, "/ws/chat", {"turn.completed"})

    r = app_client.get(
        f"/api/conversations/{conv_id}/messages",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 200
    msgs = _assert_http(r, "GET", "/api/conversations/{conversation_id}/messages", observed_http)
    assert len(msgs) >= 2
    user_msg_id = msgs[0]["id"]
    assistant_msg_id = msgs[-1]["id"]

    # Replay archived assistant voice audio.
    r = app_client.post(
        f"/api/conversations/{conv_id}/messages/{assistant_msg_id}/replay",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/conversations/{conversation_id}/messages/{message_id}/replay", observed_http)

    import base64 as _b64

    png_1px = _b64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )
    r = app_client.post(
        f"/api/conversations/{conv_id}/attachments",
        params={"session_id": "http-contract", "worldline": "steins_gate", "name": "shot.png"},
        content=png_1px,
        headers={"content-type": "image/png"},
    )
    assert r.status_code == 201, r.text
    uploaded_att = _assert_http(r, "POST", "/api/conversations/{conversation_id}/attachments", observed_http)
    att_id = uploaded_att["id"]

    r = app_client.get(
        f"/api/conversations/{conv_id}/attachments/{att_id}/thumbnail",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 200, r.text
    _assert_http(r, "GET", "/api/conversations/{conversation_id}/attachments/{attachment_id}/thumbnail", observed_http)

    r = app_client.delete(
        f"/api/conversations/{conv_id}/attachments/{att_id}",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 204, r.text
    _assert_http(r, "DELETE", "/api/conversations/{conversation_id}/attachments/{attachment_id}", observed_http)

    # Truncate from user message.
    trunc_body = {"from_message_id": user_msg_id, "expected_last_message_id": assistant_msg_id}
    validate_http_request("POST", "/api/conversations/{conversation_id}/truncate", trunc_body)
    r = app_client.post(
        f"/api/conversations/{conv_id}/truncate",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
        json=trunc_body,
    )
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/conversations/{conversation_id}/truncate", observed_http)

    forget_body = {"forget_long_term": False}
    validate_http_request("POST", "/api/conversations/{conversation_id}/forget", forget_body)
    r = app_client.post(
        f"/api/conversations/{conv_id}/forget",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
        json=forget_body,
    )
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/conversations/{conversation_id}/forget", observed_http)

    r = app_client.delete(
        f"/api/conversations/{conv_id}",
        params={"session_id": "http-contract", "worldline": "steins_gate"},
    )
    assert r.status_code == 204
    _assert_http(r, "DELETE", "/api/conversations/{conversation_id}", observed_http)

    # 5.4 Worldlines summary (1)
    r = app_client.get("/api/worldlines/summary", params={"session_id": "http-contract"})
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/worldlines/summary", observed_http)

    # 5.5 Providers + models + connect + chat-check + credentials + custom profiles (12)
    from app.routers import providers
    from app.services.public_model_catalog import current_catalog

    async def refresh_catalog(active_providers, active_endpoints):
        return current_catalog()

    monkeypatch.setattr(providers, "refresh_catalog", refresh_catalog)
    r = app_client.post("/api/providers/model-catalog/refresh")
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/providers/model-catalog/refresh", observed_http)

    async def _stub_list_models(*, api_key: str | None = None):
        return ["deepseek-flash"]

    async def _stub_chat_stream(active_history, **kwargs):
        yield {"content": "OK", "tool_calls": None}

    monkeypatch.setattr(provider_runtime.deepseek_service, "list_models", _stub_list_models)
    monkeypatch.setattr(provider_runtime.deepseek_service, "get_chat_stream", _stub_chat_stream)

    r = app_client.get("/api/providers")
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/providers", observed_http)

    settings_body = {"visible_models": ["deepseek-flash"]}
    validate_http_request("PATCH", "/api/providers/{provider_id}/settings", settings_body)
    r = app_client.patch("/api/providers/deepseek/settings", json=settings_body)
    assert r.status_code == 200
    _assert_http(r, "PATCH", "/api/providers/{provider_id}/settings", observed_http)

    cred_body = {"api_key": "sk-test-placeholder-01234567890123456789"}
    validate_http_request("POST", "/api/providers/{provider_id}/credentials", cred_body)
    r = app_client.post("/api/providers/deepseek/credentials", json=cred_body)
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/providers/{provider_id}/credentials", observed_http)

    r = app_client.get("/api/providers/deepseek/models", params={"refresh": "true"})
    assert r.status_code == 200, r.text
    _assert_http(r, "GET", "/api/providers/{provider_id}/models", observed_http)

    check_body = {"model_id": "deepseek-flash"}
    validate_http_request("POST", "/api/providers/{provider_id}/chat-check", check_body)
    r = app_client.post("/api/providers/deepseek/chat-check", json=check_body)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/providers/{provider_id}/chat-check", observed_http)

    connect_body = {
        "provider_id": "deepseek",
        "api_key": "sk-connect-placeholder-0123456789",
        "model_id": "deepseek-flash",
    }
    validate_http_request("POST", "/api/providers/connect", connect_body)
    r = app_client.post("/api/providers/connect", json=connect_body)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/providers/connect", observed_http)

    r = app_client.delete("/api/providers/deepseek/credentials")
    assert r.status_code == 200
    _assert_http(r, "DELETE", "/api/providers/{provider_id}/credentials", observed_http)

    profile_body = {
        "display_name": "Contract Local Profile",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "local-model",
    }
    validate_http_request("POST", "/api/providers/custom-profiles", profile_body)
    r = app_client.post("/api/providers/custom-profiles", json=profile_body)
    assert r.status_code == 200
    profile = _assert_http(r, "POST", "/api/providers/custom-profiles", observed_http)

    patch_profile = {"display_name": "Contract Local Profile v2"}
    validate_http_request("PATCH", "/api/providers/custom-profiles/{provider_id}", patch_profile)
    r = app_client.patch(f"/api/providers/custom-profiles/{profile['provider_id']}", json=patch_profile)
    assert r.status_code == 200
    _assert_http(r, "PATCH", "/api/providers/custom-profiles/{provider_id}", observed_http)

    opt_in = {"provider_id": profile["provider_id"], "model": "local-model", "capability": "vision", "enabled": True}
    validate_http_request("PATCH", "/api/capabilities/opt-in", opt_in)
    for refused, status, code in (
        ({**opt_in, "provider_id": "deepseek", "model": "deepseek-chat"}, 409, "opt_in_not_required"),
        ({**opt_in, "provider_id": "custom:missing"}, 404, "provider_not_found"),
    ):
        r = app_client.patch("/api/capabilities/opt-in", json=refused)
        assert r.status_code == status
        assert _assert_http(r, "PATCH", "/api/capabilities/opt-in")["detail"]["code"] == code
    r = app_client.patch("/api/capabilities/opt-in", json={**opt_in, "capability": "voice_input"})
    assert r.status_code == 422
    _assert_http(r, "PATCH", "/api/capabilities/opt-in")

    # Simulated-judge integration check for 200 opt-in contract until [623] wires a real judge.
    from app.services import capabilities

    async def ungated_vision(context):
        return capabilities.entry("ready")

    monkeypatch.setitem(capabilities.JUDGES, "vision", ungated_vision)
    r = app_client.patch("/api/capabilities/opt-in", json=opt_in)
    assert r.status_code == 200
    assert _assert_http(r, "PATCH", "/api/capabilities/opt-in", observed_http)["capabilities"]["vision"]["opt_in"] == {
        "required": True, "enabled": True}

    r = app_client.delete(f"/api/providers/custom-profiles/{profile['provider_id']}")
    assert r.status_code == 200
    _assert_http(r, "DELETE", "/api/providers/custom-profiles/{provider_id}", observed_http)

    custom_cfg = {"base_url": "http://127.0.0.1:11434/v1", "default_model": "local-model", "display_name": "Custom Local"}
    validate_http_request("PATCH", "/api/providers/custom/configuration", custom_cfg)
    r = app_client.patch("/api/providers/custom/configuration", json=custom_cfg)
    assert r.status_code == 200
    _assert_http(r, "PATCH", "/api/providers/custom/configuration", observed_http)

    # 5.6 Search settings + credentials (4)
    r = app_client.get("/api/search/settings")
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/search/settings", observed_http)

    search_patch = {"order": ["tavily", "firecrawl", "tinyfish", "exa", "gemini_native"], "enabled": True}
    validate_http_request("PATCH", "/api/search/settings", search_patch)
    r = app_client.patch("/api/search/settings", json=search_patch)
    assert r.status_code == 200
    assert r.json()["order"][0] == "tavily"
    _assert_http(r, "PATCH", "/api/search/settings", observed_http)

    for switch in ({"keyless_fallback": True}, {"deepseek_search_fallback": True}):
        r = app_client.patch("/api/search/settings", json=switch)
        assert r.status_code == 200
        _assert_http(r, "PATCH", "/api/search/settings")
    r = app_client.patch("/api/search/settings", json={"model_native_paid_fallback": True})
    assert r.status_code == 501
    assert r.json()["detail"]["code"] == "not_open"
    _assert_http(r, "PATCH", "/api/search/settings")

    search_cred = {"provider": "tavily", "api_key": "tvly-test-placeholder-0123456789012345"}
    validate_http_request("PUT", "/api/search/credential", search_cred)
    r = app_client.put("/api/search/credential", json=search_cred)
    assert r.status_code == 200
    _assert_http(r, "PUT", "/api/search/credential", observed_http)

    r = app_client.delete("/api/search/credential", params={"provider": "tavily"})
    assert r.status_code == 200
    _assert_http(r, "DELETE", "/api/search/credential", observed_http)

    r = app_client.put("/api/search/credential", json={"provider": "exa", "api_key": "exa-placeholder"})
    assert r.status_code == 200
    assert r.json()["providers"]["exa"]["configured"] is True
    _assert_http(r, "PUT", "/api/search/credential")

    r = app_client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-chat"})
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/capabilities", observed_http)

    r = app_client.get("/api/voice/input")
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/voice/input", observed_http)

    # 5.7 Data, backups, usage, export, diagnostics, asset-pack lifecycle + Range + error branches (18)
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
        _assert_http(r, "GET", path, observed_http)

    # Live error branches on usage and export matching query constraints.
    r_usage_422 = app_client.get("/api/data/usage", params={"range": "conversation"})
    assert r_usage_422.status_code == 422
    assert r_usage_422.json()["detail"]["code"] == "conversation_id_required"
    _assert_http(r_usage_422, "GET", "/api/data/usage")

    r_usage_tz = app_client.get("/api/data/usage", params={"range": "month", "tz": 841})
    assert r_usage_tz.status_code == 422
    _assert_http(r_usage_tz, "GET", "/api/data/usage")

    r_exp_422 = app_client.get("/api/data/export", params={"kind": "memory", "format": "md"})
    assert r_exp_422.status_code == 422
    assert r_exp_422.json()["detail"]["code"] == "invalid_export_scope"
    _assert_http(r_exp_422, "GET", "/api/data/export")

    # Live 409 data_unavailable on GET /api/data/asset-pack.
    monkeypatch.setattr(data_startup, "available", lambda: False)
    r_ap_409 = app_client.get("/api/data/asset-pack")
    assert r_ap_409.status_code == 409
    assert r_ap_409.json()["detail"]["code"] == "data_unavailable"
    _assert_http(r_ap_409, "GET", "/api/data/asset-pack")
    monkeypatch.setattr(data_startup, "available", lambda: True)

    # Asset pack inspect -> install -> GET /api/asset-pack/{path} (200 png/ogg/json/md, 206, 416, 404) -> delete.
    r_missing_manifest = app_client.get("/api/asset-pack/manifest.json")
    assert r_missing_manifest.status_code == 200
    assert _assert_http(r_missing_manifest, "GET", "/api/asset-pack/{path}", observed_http) == {"installed": False}

    pack_src = _build_valid_asset_pack_dir(tmp_path / "pack-src")
    inspect_body = {"source_path": str(pack_src)}
    validate_http_request("POST", "/api/data/asset-pack/inspect", inspect_body)
    r = app_client.post("/api/data/asset-pack/inspect", json=inspect_body)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/data/asset-pack/inspect", observed_http)

    install_body = {"source_path": str(pack_src)}
    validate_http_request("POST", "/api/data/asset-pack/install", install_body)
    r = app_client.post("/api/data/asset-pack/install", json=install_body)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/data/asset-pack/install", observed_http)

    # Actual MIME types: json, png, ogg, plus 206 partial, 416 range error, 404 missing.
    for rel_path, expected_mime in (
        ("manifest.json", "application/json"),
        ("assets/images/kurisu_normal1.png", "image/png"),
        ("audio/bgm/Amadeus.ogg", "audio/ogg"),
    ):
        r = app_client.get(f"/api/asset-pack/{rel_path}")
        assert r.status_code == 200, f"{rel_path}: {r.status_code}"
        assert r.headers["content-type"].split(";", 1)[0] == expected_mime
        _assert_http(r, "GET", "/api/asset-pack/{path}", observed_http)

    # Also verify text/markdown MIME type via AMADEUS_ASSET_PACK_DIR override (which serves README.md).
    monkeypatch.setenv("AMADEUS_ASSET_PACK_DIR", str(pack_src))
    r_md = app_client.get("/api/asset-pack/README.md")
    assert r_md.status_code == 200
    assert r_md.headers["content-type"].split(";", 1)[0] == "text/markdown"
    _assert_http(r_md, "GET", "/api/asset-pack/{path}", observed_http)
    monkeypatch.delenv("AMADEUS_ASSET_PACK_DIR", raising=False)

    r_206 = app_client.get("/api/asset-pack/audio/bgm/Amadeus.ogg", headers={"Range": "bytes=0-3"})
    assert r_206.status_code == 206
    assert r_206.content == b"OggS"
    _assert_http(r_206, "GET", "/api/asset-pack/{path}")

    r_416 = app_client.get("/api/asset-pack/audio/bgm/Amadeus.ogg", headers={"Range": "bytes=9999-"})
    assert r_416.status_code == 416
    _assert_http(r_416, "GET", "/api/asset-pack/{path}")

    r_404 = app_client.get("/api/asset-pack/nonexistent.png")
    assert r_404.status_code == 404
    _assert_http(r_404, "GET", "/api/asset-pack/{path}")

    r = app_client.delete("/api/data/asset-pack")
    assert r.status_code == 200, r.text
    _assert_http(r, "DELETE", "/api/data/asset-pack", observed_http)

    r = app_client.post("/api/data/backups")
    assert r.status_code == 200
    backup = _assert_http(r, "POST", "/api/data/backups", observed_http)

    r = app_client.post(f"/api/data/backups/{backup['id']}/restore")
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/data/backups/{backup_id}/restore", observed_http)

    r = app_client.post("/api/data/backups/clear-automatic")
    assert r.status_code == 200
    cleared = _assert_http(r, "POST", "/api/data/backups/clear-automatic", observed_http)
    assert {"id": backup["id"], "reason": "pending_restore"} in cleared["kept"]

    r = app_client.delete("/api/data/restore")
    assert r.status_code == 200
    _assert_http(r, "DELETE", "/api/data/restore", observed_http)

    r = app_client.delete(f"/api/data/backups/{backup['id']}")
    assert r.status_code == 200
    _assert_http(r, "DELETE", "/api/data/backups/{backup_id}", observed_http)

    # Live 400 validation for malformed backup_id and corrupt backup restore (backed by backups.py).
    r_bad_restore = app_client.post("/api/data/backups/invalid-backup-id/restore")
    assert r_bad_restore.status_code == 400, r_bad_restore.text
    bad_restore_body = _assert_http(r_bad_restore, "POST", "/api/data/backups/{backup_id}/restore")
    assert bad_restore_body["detail"]["code"] == "invalid_backup_id"

    r_bad_delete = app_client.delete("/api/data/backups/invalid-backup-id")
    assert r_bad_delete.status_code == 400, r_bad_delete.text
    bad_delete_body = _assert_http(r_bad_delete, "DELETE", "/api/data/backups/{backup_id}")
    assert bad_delete_body["detail"]["code"] == "invalid_backup_id"

    corrupt_backup_id = "20260101T000000000000Z-manual"
    corrupt_dir = tmp_path / "http-data" / "backups" / corrupt_backup_id
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    r_corrupt_restore = app_client.post(f"/api/data/backups/{corrupt_backup_id}/restore")
    assert r_corrupt_restore.status_code == 400, r_corrupt_restore.text
    corrupt_restore_body = _assert_http(
        r_corrupt_restore,
        "POST",
        "/api/data/backups/{backup_id}/restore",
    )
    assert corrupt_restore_body["detail"]["code"] == "invalid_backup"

    check_loc = {"path": "relative/invalid"}
    validate_http_request("POST", "/api/data/location/check", check_loc)
    r = app_client.post("/api/data/location/check", json=check_loc)
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/data/location/check", observed_http)

    r = app_client.post("/api/data/restore-result/ack")
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/data/restore-result/ack", observed_http)

    export_params = {"kind": "conversations", "format": "json", "worldline": "all"}
    validate_http_query("GET", "/api/data/export", export_params)
    r = app_client.get("/api/data/export", params=export_params)
    assert r.status_code == 200
    _assert_http(r, "GET", "/api/data/export", observed_http)

    r = app_client.post("/api/diagnostics/bundle")
    assert r.status_code == 200
    _assert_http(r, "POST", "/api/diagnostics/bundle", observed_http)

    # 5.8 All 21 Memory endpoints (chart, status, facts CRUD+details+presentation, experiences CRUD+details+presentation,
    #     topics CRUD, diaries list+delete, observations list+confirm+ignore, jobs retry)
    scope = {"session_id": "http-contract-mem", "worldline": "steins_gate", "identity_mode": "self"}

    async def _seed_memory_entities() -> dict[str, str]:
        from app.services.conversations import conversation_service

        c = await conversation_service.create(scope["session_id"], scope["worldline"], identity_mode=scope["identity_mode"])
        u1 = await models.save_message(scope["session_id"], "user", "我喜欢冷萃咖啡，昨天去了秋叶原", worldline=scope["worldline"], conversation_id=c["id"], turn_id="mem-t1")
        a1 = await models.save_message(scope["session_id"], "assistant", "そう、冷萃コーヒーが好きなのね。", worldline=scope["worldline"], conversation_id=c["id"], turn_id="mem-t1")

        # 1) Active fact + active experience + two low-confidence candidate observations (one to confirm, one to ignore).
        j1 = await memory_jobs.enqueue_memory_job(
            session_id=scope["session_id"],
            worldline=scope["worldline"],
            identity_mode=scope["identity_mode"],
            conversation_id=c["id"],
            source_message_id=u1,
            pipeline_version="memory-v11-1",
            provider_id="deepseek",
            model_id="deepseek-chat",
        )

        async def _seed_completion(**kwargs):
            return {
                "observations": [
                    {
                        "observation_ref": "0",
                        "display_text": "喜欢冷萃咖啡",
                        "semantic": {"subject": "user", "predicate": "likes", "object": {"name": "冷萃咖啡"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "stable_candidate",
                        "confidence": 0.97,
                    },
                    {
                        "observation_ref": "1",
                        "display_text": "昨天去了秋叶原",
                        "semantic": {"subject": "user", "predicate": "visited", "object": {"name": "秋叶原"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "episodic",
                        "confidence": 0.97,
                    },
                    {
                        "observation_ref": "2",
                        "display_text": "可能喜欢 Dr Pepper",
                        "semantic": {"subject": "user", "predicate": "likes", "object": {"name": "Dr Pepper"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "stable_candidate",
                        "confidence": 0.4,
                    },
                    {
                        "observation_ref": "3",
                        "display_text": "可能讨厌香菜",
                        "semantic": {"subject": "user", "predicate": "dislikes", "object": {"name": "香菜"}},
                        "evidence_kind": "direct_user",
                        "memory_class": "stable_candidate",
                        "confidence": 0.4,
                    },
                ],
                "operations": [
                    {"op": "CREATE", "observation_ref": "0", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                    {"op": "CREATE", "observation_ref": "1", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                    {"op": "CREATE", "observation_ref": "2", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                    {"op": "CREATE", "observation_ref": "3", "target_fact_id": None, "expected_version": None, "reason_code": "direct_durable_statement"},
                ],
            }

        res1 = await memory_jobs.process_memory_job(job_id=j1["job_id"], memory_completion=_seed_completion)
        assert res1["state"] == "completed"

        # 2) One written diary for DELETE /api/memory/diaries/{diary_id}.
        diary_id = await memory_diaries.register_diary_window(
            session_id=scope["session_id"],
            worldline=scope["worldline"],
            identity_mode=scope["identity_mode"],
            conversation_id=c["id"],
            first_message_id=u1,
            last_message_id=a1,
            due_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
        )
        assert diary_id
        ok_diary = await memory_diaries.commit_diary(
            session_id=scope["session_id"],
            worldline=scope["worldline"],
            identity_mode=scope["identity_mode"],
            diary_id=diary_id,
            body_ja="秋葉原のことを話した。",
            body_zh="聊了秋叶原的事。",
            verified_phrases=["秋葉原", "秋叶原"],
        )
        assert ok_diary

        # 3) One failed job for POST /api/memory/jobs/{job_id}/retry.
        u2 = await models.save_message(scope["session_id"], "user", "等待重试任务", worldline=scope["worldline"], conversation_id=c["id"], turn_id="mem-t2")
        j2 = await memory_jobs.enqueue_memory_job(
            session_id=scope["session_id"],
            worldline=scope["worldline"],
            identity_mode=scope["identity_mode"],
            conversation_id=c["id"],
            source_message_id=u2,
            pipeline_version="memory-v11-1",
            provider_id="deepseek",
            model_id="deepseek-chat",
        )
        claimed = await memory_jobs.claim_memory_job(job_id=j2["job_id"], lease_owner="contract-test", worldline=scope["worldline"])
        assert claimed is not None
        await memory_jobs.mark_memory_job_failed(
            job_id=claimed["job_id"],
            error_code="timeout",
            permanent=True,
            worldline=scope["worldline"],
            lease_owner="contract-test",
        )
        return {"diary_id": diary_id, "failed_job_id": j2["job_id"]}

    seeded = app_client.portal.call(_seed_memory_entities)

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
        _assert_http(r, "GET", path, observed_http)

    facts_list = app_client.get("/api/memory/facts", params=scope).json()["facts"]
    assert len(facts_list) >= 1
    fact = facts_list[0]
    fact_id = fact["fact_id"]

    r = app_client.get(f"/api/memory/facts/{fact_id}/details", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "GET", "/api/memory/facts/{fact_id}/details", observed_http)

    fact_patch = {"display_text": "喜欢手冲冷萃咖啡", "expected_version": fact["active_version"]}
    validate_http_request("PATCH", "/api/memory/facts/{fact_id}", fact_patch)
    r = app_client.patch(f"/api/memory/facts/{fact_id}", params=scope, json=fact_patch)
    assert r.status_code == 200, r.text
    updated_fact = _assert_http(r, "PATCH", "/api/memory/facts/{fact_id}", observed_http)

    # Topics CRUD (create topic first so presentation can assign it, then clean up).
    topic_body = {"display_label": "实验主题"}
    validate_http_request("POST", "/api/memory/topics", topic_body)
    r = app_client.post("/api/memory/topics", params=scope, json=topic_body)
    assert r.status_code == 200
    topic = _assert_http(r, "POST", "/api/memory/topics", observed_http)

    rename_body = {"display_label": "实验主题二"}
    validate_http_request("PATCH", "/api/memory/topics/{topic_id}", rename_body)
    r = app_client.patch(f"/api/memory/topics/{topic['topic_id']}", params=scope, json=rename_body)
    assert r.status_code == 200
    _assert_http(r, "PATCH", "/api/memory/topics/{topic_id}", observed_http)

    fact_pres = {"topic_id": topic["topic_id"], "is_pinned": True}
    validate_http_request("PATCH", "/api/memory/facts/{fact_id}/presentation", fact_pres)
    r = app_client.patch(f"/api/memory/facts/{fact_id}/presentation", params=scope, json=fact_pres)
    assert r.status_code == 200, r.text
    pres_fact = _assert_http(r, "PATCH", "/api/memory/facts/{fact_id}/presentation", observed_http)

    # Clear topic from fact before deleting fact & empty topic.
    r = app_client.delete(
        f"/api/memory/facts/{fact_id}",
        params={**scope, "expected_version": str(updated_fact["active_version"])},
    )
    assert r.status_code == 200, r.text
    _assert_http(r, "DELETE", "/api/memory/facts/{fact_id}", observed_http)

    # Experiences details -> presentation -> delete.
    exps_list = app_client.get("/api/memory/experiences", params=scope).json()["experiences"]
    assert len(exps_list) >= 1
    exp = exps_list[0]
    exp_id = exp["experience_id"]

    r = app_client.get(f"/api/memory/experiences/{exp_id}/details", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "GET", "/api/memory/experiences/{experience_id}/details", observed_http)

    exp_pres = {"is_pinned": True}
    validate_http_request("PATCH", "/api/memory/experiences/{experience_id}/presentation", exp_pres)
    r = app_client.patch(f"/api/memory/experiences/{exp_id}/presentation", params=scope, json=exp_pres)
    assert r.status_code == 200, r.text
    _assert_http(r, "PATCH", "/api/memory/experiences/{experience_id}/presentation", observed_http)

    r = app_client.delete(f"/api/memory/experiences/{exp_id}", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "DELETE", "/api/memory/experiences/{experience_id}", observed_http)

    # Delete now-empty topic (204).
    r = app_client.delete(f"/api/memory/topics/{topic['topic_id']}", params=scope)
    assert r.status_code == 204
    _assert_http(r, "DELETE", "/api/memory/topics/{topic_id}", observed_http)

    # Delete written diary (204).
    r = app_client.delete(f"/api/memory/diaries/{seeded['diary_id']}", params=scope)
    assert r.status_code == 204, r.text
    _assert_http(r, "DELETE", "/api/memory/diaries/{diary_id}", observed_http)

    # Observations confirm & ignore.
    obs_rows = app_client.get("/api/memory/observations", params=scope).json()["observations"]
    candidates = [o for o in obs_rows if o["status"] == "candidate"]
    assert len(candidates) >= 2, f"Expected >=2 candidate observations, got {obs_rows}"

    r = app_client.post(f"/api/memory/observations/{candidates[0]['observation_id']}/confirm", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/memory/observations/{observation_id}/confirm", observed_http)

    r = app_client.post(f"/api/memory/observations/{candidates[1]['observation_id']}/ignore", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/memory/observations/{observation_id}/ignore", observed_http)

    # Retry failed memory job.
    r = app_client.post(f"/api/memory/jobs/{seeded['failed_job_id']}/retry", params=scope)
    assert r.status_code == 200, r.text
    _assert_http(r, "POST", "/api/memory/jobs/{job_id}/retry", observed_http)


def test_http_all_frontend_endpoints_conform_to_contract(isolated_provider_credentials, tmp_path, monkeypatch):
    import shutil
    from app.db import reset_initialization_cache
    from app.services import data_relocation

    observed_http: set[str] = set()
    main_data_dir = tmp_path / "http-data"
    main_data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(main_data_dir))
    reset_initialization_cache()

    # 5.1–5.8: Run main 68 frontend HTTP endpoints, then close TestClient cleanly.
    with TestClient(
        app,
        base_url="http://localhost",
        headers={"host": "localhost", "origin": "http://localhost:1420"},
    ) as client_main:
        _exercise_http_main(client_main, tmp_path, monkeypatch, observed_http)
    reset_initialization_cache()

    # 5.9: Data location move + restart + delete previous (Windows-safe: use a closed-handle prev dir).
    from contextlib import closing
    import gc
    import sqlite3

    loc_file = tmp_path / "location.json"
    move_src = tmp_path / "loc-src"
    move_src.mkdir(parents=True, exist_ok=True)
    move_target = tmp_path / "loc-dst"
    prev_dir = tmp_path / "loc-prev"
    monkeypatch.setenv("AMADEUS_LOCATION_FILE", str(loc_file))
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(move_src))
    reset_initialization_cache()
    try:
        with TestClient(
            app,
            base_url="http://localhost",
            headers={"host": "localhost", "origin": "http://localhost:1420"},
        ) as client_move:
            move_body = {"path": str(move_target), "acknowledge_warnings": True}
            validate_http_request("POST", "/api/data/location/move", move_body)
            r = client_move.post("/api/data/location/move", json=move_body)
            assert r.status_code == 200, r.text
            _assert_http(r, "POST", "/api/data/location/move", observed_http)

        # Simulate real process restart onto move_target and point previous_path at a closed-handle
        # sibling data dir so Windows SQLite handles never block DELETE /api/data/location/previous.
        gc.collect()
        data_relocation.reset()
        prev_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(prev_dir / "control.sqlite3")) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS _contract_marker (id INTEGER PRIMARY KEY)")
            conn.commit()
        loc_file.write_text(
            json.dumps({"path": str(move_target), "previous_path": str(prev_dir), "moved_at": "contract-test"}),
            encoding="utf-8",
        )
        monkeypatch.setenv("AMADEUS_DATA_DIR", str(move_target))
        reset_initialization_cache()
        with TestClient(
            app,
            base_url="http://localhost",
            headers={"host": "localhost", "origin": "http://localhost:1420"},
        ) as client_after:
            r = client_after.delete("/api/data/location/previous")
            assert r.status_code == 200, r.text
            _assert_http(r, "DELETE", "/api/data/location/previous", observed_http)
            assert not prev_dir.exists()
    finally:
        data_relocation.reset()
        reset_initialization_cache()
        gc.collect()
        shutil.rmtree(prev_dir, ignore_errors=True)
        shutil.rmtree(move_target, ignore_errors=True)
        shutil.rmtree(move_src, ignore_errors=True)
        loc_file.unlink(missing_ok=True)

    # Exact 70/70 frontend HTTP endpoint coverage gate.
    expected_http = {
        key for key, spec in load_contract()["http"]["endpoints"].items() if spec.get("availability") != "planned"
    }
    assert observed_http == expected_http, (
        f"HTTP frontend endpoint live coverage mismatch: "
        f"missing={sorted(expected_http - observed_http)}, extra={sorted(observed_http - expected_http)}"
    )


_PLANNED_SAMPLES: dict[str, dict[str, Any]] = {
    "POST /api/conversations/{conversation_id}/regenerate": {"params": {"session_id": "s"}, "json": {"message_id": 2}},
    "PATCH /api/voice/input": {"json": {"deepseek_asr_fallback": True}},
    "POST /api/voice/input/model/download": {},
}


def test_planned_endpoints_answer_not_open(isolated_provider_credentials, tmp_path, monkeypatch):
    from app.db import reset_initialization_cache

    planned = {key for key, spec in load_contract()["http"]["endpoints"].items() if spec.get("availability") == "planned"}
    assert planned == set(_PLANNED_SAMPLES)
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path / "planned-data"))
    reset_initialization_cache()
    with TestClient(app, base_url="http://localhost",
                    headers={"host": "localhost", "origin": "http://localhost:1420"}) as client:
        for key in sorted(planned):
            method, template = key.split(" ", 1)
            sample = _PLANNED_SAMPLES[key]
            url = template.replace("{conversation_id}", "c1").replace("{attachment_id}", "a1")
            headers = {"content-type": sample["content_type"]} if "content_type" in sample else None
            r = client.request(method, url, params=sample.get("params"), json=sample.get("json"),
                               content=sample.get("content"), headers=headers)
            assert r.status_code == 501, (key, r.status_code, r.text)
            assert r.json() == {"detail": {"code": "not_open"}}
            _assert_http(r, method, template)
    reset_initialization_cache()


def test_contract_validator_cross_language_boundary_samples():
    """Shared boundary samples mirrored in desktop/src/dev-mock/contract.test.ts."""
    from tests.contract_validator import validate_schema

    contract = load_contract()
    definitions = contract["definitions"]

    # 1. JSON integer semantics: `1.0` decoded from raw JSON is float -> rejected for integer, accepted for number.
    float_frame = json.loads(
        '{"type":"turn.started","conversation_id":"c1","turn_id":"t1","generation":1.0}'
    )
    with pytest.raises(ContractViolationError):
        validate_ws_frame("/ws/chat", "server_to_client", float_frame, contract=contract)

    int_frame = json.loads(
        '{"type":"turn.started","conversation_id":"c1","turn_id":"t1","generation":1}'
    )
    validate_ws_frame("/ws/chat", "server_to_client", int_frame, contract=contract)

    validate_schema(json.loads("1.0"), {"type": "number", "minimum": 0}, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema(True, {"type": "integer"}, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema(False, {"type": "number"}, definitions)

    # 2. Whitespace semantics: Python str.strip() rejects U+0085 (NEL), U+001C (FS), and U+00A0 (NBSP).
    for ws_only in ("\u0085", "\u001c", "\u00a0", " \t\r\n"):
        with pytest.raises(ContractViolationError):
            validate_http_query(
                "GET",
                "/api/data/usage",
                {"range": "conversation", "conversation_id": ws_only},
                contract=contract,
            )
    validate_http_query(
        "GET",
        "/api/data/usage",
        {"range": "conversation", "conversation_id": "\u0085conv-1\u0085"},
        contract=contract,
    )

    # 3. String minLength counts Unicode code points (emoji "😀" is 1 code point, not 2 UTF-16 units).
    validate_schema("😀", {"type": "string", "minLength": 1}, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema("😀", {"type": "string", "minLength": 2}, definitions)
    validate_schema("😀😀", {"type": "string", "minLength": 2}, definitions)

    # 4. oneOf: a sheet matches exactly one kind; a sources sheet must carry untrusted=true.
    sheet = {"$ref": "#/definitions/sheet"}
    validate_schema({"id": "s1", "no": 1, "title": "t", "kind": "math", "tex": "x"}, sheet, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema({"id": "s1", "no": 1, "title": "t", "kind": "math"}, sheet, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema(
            {"id": "s2", "no": 2, "title": "t", "kind": "sources", "query": "q", "untrusted": False, "items": []},
            sheet, definitions,
        )
    validate_schema(None, {"oneOf": [{"type": "string"}, {"type": "null"}]}, definitions)
    with pytest.raises(ContractViolationError):
        validate_schema(1, {"oneOf": [{"type": "integer"}, {"type": "number"}]}, definitions)
