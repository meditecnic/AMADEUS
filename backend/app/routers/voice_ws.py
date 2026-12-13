from __future__ import annotations

import asyncio
import base64
import io
import time
import wave
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app import config
from app.db import normalize_worldline
from app.services import data_relocation, data_startup
from app.services.credentials import credential_store
from app.services.provider_runtime import provider_registry
from app.services.session_manager import session_coordinator
from app.services.soul_engine import soul_engine
from app.services.speech import speech_service

router = APIRouter()


async def _send_voice_payload(websocket: WebSocket, payload: dict) -> None:
    if payload.get("type") == "voice_audio_format":
        await websocket.send_json({"type": "audio.format", "channels": payload["channels"], "sample_rate": payload["sample_rate"], "sample_width": payload["sample_width"]})
        return
    if payload.get("type") == "voice_audio_pcm":
        await websocket.send_bytes(payload["data"])
        return
    if payload.get("type") == "text_chunk":
        await websocket.send_json({"type": "llm.text", "turn_id": payload.get("turn_id"), "content": payload.get("content", ""), "emotion": payload.get("emotion", "neutral")})
        return
    if payload.get("type") == "audio_chunk" and payload.get("data"):
        data = base64.b64decode(payload["data"])
        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                fmt = {"type": "audio.format", "channels": wav.getnchannels(), "sample_rate": wav.getframerate(), "sample_width": wav.getsampwidth()}
                pcm = wav.readframes(wav.getnframes())
            await websocket.send_json(fmt)
            await websocket.send_bytes(pcm)
        except wave.Error:
            await websocket.send_json({"type": "voice.error", "message": "TTS returned invalid WAV data"})
        return
    await websocket.send_json(payload)


class _VoiceAdmission(WebSocket):
    """Add the voice error code to the shared handshake's relocation refusal."""

    async def send_json(self, data, mode="text"):
        await super().send_json({**data, "code": "data_relocating"}, mode=mode)


async def _reject_voice(websocket: WebSocket, code: str, message: str) -> None:
    await websocket.send_json({"type": "voice.error", "code": code, "message": message})
    await websocket.close()


@router.websocket("/ws/voice")
async def websocket_voice_endpoint(websocket: WebSocket):
    from app.security.local_transport import accept_local_websocket

    handshake = _VoiceAdmission(websocket.scope, websocket.receive, websocket.send)
    if not await accept_local_websocket(handshake):
        return
    if not data_startup.available():
        await _reject_voice(websocket, "data_unavailable", "Data is unavailable")
        return
    if data_relocation.relocating():
        await _reject_voice(websocket, "data_relocating", "Data is being moved")
        return
    session_id = websocket.query_params.get("session_id", "default")
    try:
        worldline = normalize_worldline(websocket.query_params.get("worldline", "steins_gate"))
    except ValueError:
        await _reject_voice(websocket, "invalid_worldline", "Unsupported worldline")
        return
    from app.routers.chat_ws import SessionState, sessions, sessions_creation_lock
    from app.services.turn_pipeline.processor import process_queued_turn
    from app.services.conversation_admission import session_admission
    async with sessions_creation_lock:
        session = sessions.setdefault(session_id, SessionState(session_id))
    async with session.foreground(worldline):
        session.worldline = worldline
        session.client_type = "voice"
        await session.load_from_db()
    await session_coordinator.acquire_lease(session_id, worldline, websocket, kind="voice")
    buffer = bytearray()
    sample_rate = 16000
    channels = 1
    last_speech_at: float | None = None
    authenticated = False
    connection_id = str(uuid4())
    send_queue: asyncio.Queue = asyncio.Queue()

    async def writer():
        while True:
            item = await send_queue.get()
            if item is None:
                return
            epoch, payload = item
            if epoch == session.current_epoch:
                await _send_voice_payload(websocket, payload)

    async def commit(reason: str):
        nonlocal buffer, last_speech_at
        pcm = bytes(buffer)
        buffer.clear()
        last_speech_at = None
        minimum_bytes = int(sample_rate * channels * 2 * config.VAD_MIN_SPEECH_MS / 1000)
        if len(pcm) < minimum_bytes:
            await websocket.send_json({"type": "voice.discarded", "reason": "too_short"})
            return
        await websocket.send_json({"type": "stt.status", "state": "transcribing", "reason": reason})
        transcription_history_epoch = session.history_epoch
        try:
            text, emotion, confidence = await speech_service.transcribe_pcm(pcm, sample_rate, channels)
        except Exception as exc:
            print(f"[STT Error] ({type(exc).__name__})")
            await websocket.send_json({"type": "voice.error", "stage": "stt", "message": "Speech recognition failed", "degraded": True})
            return
        if session.erasure_pending or session.history_epoch != transcription_history_epoch:
            await websocket.send_json({'type':'voice.discarded', 'reason':'context_changed'})
            return
        await soul_engine.apply_speech_emotion(
            session_id,
            worldline,
            emotion,
            confidence,
            identity_mode=getattr(session, "identity_mode", "okabe"),
        )
        await websocket.send_json({"type": "stt.final", "content": text, "emotion": emotion, "confidence": confidence})
        async with session_admission(session):
            if (text and not session.is_busy and not session.erasure_pending
                    and not session.turn_queue.turns(session.worldline)):
                session.is_busy = True
                session.active_task = asyncio.create_task(
                    process_queued_turn(session, text, send_queue, session.current_epoch, session.history_epoch)
                )
                session.active_task_connection_id = connection_id

    async def vad_monitor():
        nonlocal last_speech_at
        while True:
            await asyncio.sleep(0.05)
            if buffer and last_speech_at is not None and (time.monotonic() - last_speech_at) * 1000 >= config.VAD_SILENCE_MS:
                await commit("vad_silence")

    writer_task = asyncio.create_task(writer())
    monitor_task = asyncio.create_task(vad_monitor())
    try:
        while True:
            message = await websocket.receive()
            if websocket.application_state == WebSocketState.DISCONNECTED:
                break
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                if not authenticated:
                    await _reject_voice(websocket, "unauthorized", "Authentication required")
                    break
                chunk = message["bytes"]
                buffer.extend(chunk)
                if await speech_service.has_speech(chunk, sample_rate, config.VAD_THRESHOLD):
                    last_speech_at = time.monotonic()
                if len(buffer) >= sample_rate * channels * 2 * config.VAD_MAX_UTTERANCE_S:
                    await commit("max_duration")
                continue
            data = message.get("text")
            if not data:
                continue
            import json
            try:
                frame = json.loads(data)
                if not isinstance(frame, dict):
                    raise ValueError('frame must be an object')
            except (json.JSONDecodeError, ValueError):
                await websocket.send_json({'type': 'voice.error', 'code': 'invalid_frame', 'message': 'invalid JSON object'})
                continue
            kind = frame.get("type")
            if not authenticated and kind in ("voice.start", "voice.commit"):
                await _reject_voice(websocket, "unauthorized", "Authentication required")
                break
            if kind == "auth":
                api_key = credential_store.get(session.provider_id)
                provider_snapshot = provider_registry.snapshot(
                    session.provider_id,
                    session.model,
                )
                if provider_snapshot.credential_required and not api_key:
                    await websocket.send_json({"type": "voice.error", "message": "API key required"})
                    continue
                session._set_provider_credentials(session.provider_id, api_key or "")
                authenticated = True
                await websocket.send_json({"type": "voice.ready", "worldline": worldline, "vad_silence_ms": config.VAD_SILENCE_MS})
            elif kind == "voice.start":
                rate = frame.get('sample_rate', 16000)
                count = frame.get('channels', 1)
                if type(rate) is not int or rate not in {8000, 16000, 22050, 24000, 44100, 48000} or type(count) is not int or count not in {1, 2}:
                    await websocket.send_json({'type': 'voice.error', 'code': 'invalid_audio_format', 'message': 'unsupported sample_rate or channels'})
                    continue
                sample_rate, channels = rate, count
                buffer.clear()
                last_speech_at = None
            elif kind == "voice.commit":
                await commit("manual_commit")
            elif kind == "voice.cancel":
                buffer.clear()
                last_speech_at = None
                await websocket.send_json({"type": "voice.cancelled"})
            elif kind == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        writer_task.cancel()
        monitor_task.cancel()
        await asyncio.gather(writer_task, monitor_task, return_exceptions=True)
        await session_coordinator.release_lease(session_id, worldline, websocket, kind="voice")
