from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app import config
from app.db import normalize_worldline
from app.services import data_relocation, data_startup
from app.services.model_usage import usage_scope
from app.services.session_manager import session_coordinator
from app.services.speech import SpeechUnavailable, speech_service
from app.services.voice_previews import voice_previews

router = APIRouter()


class _VoiceAdmission(WebSocket):
    """Add the voice error code to the shared handshake's relocation refusal."""

    async def send_json(self, data, mode="text"):
        await super().send_json({**data, "code": "data_relocating"}, mode=mode)


async def _reject_voice(websocket: WebSocket, code: str, message: str) -> None:
    await websocket.send_json({"type": "voice.error", "code": code, "message": message})
    await websocket.close()


@router.websocket("/ws/voice")
async def websocket_voice_endpoint(websocket: WebSocket):
    """Transcribe utterances into previews; the chat socket decides whether they are sent."""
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
    await session_coordinator.acquire_lease(session_id, worldline, websocket, kind="voice")
    buffer = bytearray()
    sample_rate = 16000
    channels = 1
    last_speech_at: float | None = None
    authenticated = False
    cancelled = 0
    utterance = 0
    preview_size = 0
    preview_pending = False
    send_lock = asyncio.Lock()
    work_queue: asyncio.Queue[tuple] = asyncio.Queue()

    async def send_frame(payload: dict) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    def schedule_commit(reason: str) -> None:
        nonlocal last_speech_at, utterance, preview_size
        utterance += 1
        preview_size = 0
        pcm = bytes(buffer)
        buffer.clear()
        last_speech_at = None
        work_queue.put_nowait(("commit", reason, pcm, sample_rate, channels, cancelled))

    async def transcribe(reason: str, pcm: bytes, rate: int, count: int, line: int) -> None:
        if line != cancelled:
            return
        minimum_bytes = int(rate * count * 2 * config.VAD_MIN_SPEECH_MS / 1000)
        if len(pcm) < minimum_bytes:
            await send_frame({"type": "voice.discarded", "reason": "too_short"})
            return
        await send_frame({"type": "stt.status", "state": "transcribing", "reason": reason})
        try:
            with usage_scope(source="asr", worldline=worldline):
                text, emotion, confidence = await speech_service.transcribe_pcm(pcm, rate, count)
        except SpeechUnavailable:
            if line != cancelled:
                return
            await send_frame({
                "type": "voice.error", "code": "stt_unavailable", "stage": "stt",
                "message": speech_service.unavailable_message(),
            })
            return
        except Exception as exc:
            if line != cancelled:
                return
            print(f"[STT Error] ({type(exc).__name__})")
            await send_frame({"type": "voice.error", "stage": "stt", "message": "Speech recognition failed", "degraded": True})
            return
        if line != cancelled or not session_coordinator.holds_lease(session_id, worldline, websocket, kind="voice"):
            return
        final = {"type": "stt.final", "content": text, "emotion": emotion, "confidence": confidence}
        if text:
            final["preview_id"] = voice_previews.issue(session_id, worldline, emotion, confidence)
        await send_frame(final)

    async def preview(line: int) -> None:
        nonlocal preview_size
        if line != utterance:
            return
        preview_size = len(buffer)
        try:
            text = await speech_service.preview_pcm(bytes(buffer), sample_rate, channels)
        except Exception:
            # A preview is optional. The whole utterance still goes through the final pass.
            return
        if text and line == utterance and session_coordinator.holds_lease(session_id, worldline, websocket, kind="voice"):
            await send_frame({"type": "stt.partial", "content": text})

    async def commit_worker() -> None:
        nonlocal preview_pending
        while True:
            item = await work_queue.get()
            try:
                if item[0] == "preview":
                    await preview(item[1])
                elif item[0] == "ping":
                    await send_frame({"type": "pong"})
                else:
                    _, reason, pcm, rate, count, line = item
                    try:
                        await transcribe(reason, pcm, rate, count, line)
                    except Exception as exc:
                        if websocket.application_state == WebSocketState.DISCONNECTED:
                            return
                        print(f"[Voice Error] ({type(exc).__name__})")
                        await send_frame({"type": "voice.error", "message": "Voice input failed"})
            except (WebSocketDisconnect, RuntimeError):
                if websocket.application_state == WebSocketState.DISCONNECTED:
                    return
                raise
            finally:
                if item[0] == "preview":
                    preview_pending = False

    async def vad_monitor():
        nonlocal preview_pending, preview_size
        while True:
            await asyncio.sleep(0.05)
            if buffer and last_speech_at is not None and (time.monotonic() - last_speech_at) * 1000 >= config.VAD_SILENCE_MS:
                schedule_commit("vad_silence")
            elif (not preview_pending and work_queue.empty()
                  and len(buffer) - preview_size >= int(sample_rate * channels * 2 * 2.5)
                  and speech_service.local_usable()):
                # Quiet words can miss VAD on short microphone packets. Only gate preview work
                # at the noise floor here, leaving the final utterance boundaries unchanged.
                if last_speech_at is None and not speech_service.pcm_has_speech(
                    bytes(buffer[preview_size:]), threshold=0.002,
                ):
                    preview_size = len(buffer)
                    continue
                preview_pending = True
                work_queue.put_nowait(("preview", utterance))

    monitor_task = asyncio.create_task(vad_monitor())
    worker_task = asyncio.create_task(commit_worker())
    try:
        while True:
            message = await websocket.receive()
            if websocket.application_state == WebSocketState.DISCONNECTED:
                break
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                if not authenticated:
                    async with send_lock:
                        await _reject_voice(websocket, "unauthorized", "Authentication required")
                    break
                chunk = message["bytes"]
                buffer.extend(chunk)
                if await speech_service.has_speech(chunk, sample_rate, config.VAD_THRESHOLD):
                    last_speech_at = time.monotonic()
                if len(buffer) >= sample_rate * channels * 2 * config.VAD_MAX_UTTERANCE_S:
                    schedule_commit("max_duration")
                continue
            data = message.get("text")
            if not data:
                continue
            try:
                frame = json.loads(data)
                if not isinstance(frame, dict):
                    raise ValueError('frame must be an object')
            except (json.JSONDecodeError, ValueError):
                await send_frame({'type': 'voice.error', 'code': 'invalid_frame', 'message': 'invalid JSON object'})
                continue
            kind = frame.get("type")
            if not authenticated and kind in ("voice.start", "voice.commit"):
                async with send_lock:
                    await _reject_voice(websocket, "unauthorized", "Authentication required")
                break
            if kind == "auth":
                authenticated = True
                await send_frame({"type": "voice.ready", "worldline": worldline, "vad_silence_ms": config.VAD_SILENCE_MS})
            elif kind == "voice.start":
                rate = frame.get('sample_rate', 16000)
                count = frame.get('channels', 1)
                if type(rate) is not int or rate not in {8000, 16000, 22050, 24000, 44100, 48000} or type(count) is not int or count not in {1, 2}:
                    await send_frame({'type': 'voice.error', 'code': 'invalid_audio_format', 'message': 'unsupported sample_rate or channels'})
                    continue
                utterance += 1
                preview_size = 0
                sample_rate, channels = rate, count
                buffer.clear()
                last_speech_at = None
            elif kind == "voice.commit":
                schedule_commit("manual_commit")
            elif kind == "voice.cancel":
                utterance += 1
                preview_size = 0
                cancelled += 1
                buffer.clear()
                last_speech_at = None
                await send_frame({"type": "voice.cancelled"})
            elif kind == "ping":
                work_queue.put_nowait(("ping",))
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        # Sending on a socket the server already closed, e.g. after its lease was replaced.
        if websocket.application_state != WebSocketState.DISCONNECTED:
            raise
    finally:
        cancelled += 1
        monitor_task.cancel()
        worker_task.cancel()
        await asyncio.gather(monitor_task, worker_task, return_exceptions=True)
        session_coordinator.release_lease(session_id, websocket, kind="voice")
