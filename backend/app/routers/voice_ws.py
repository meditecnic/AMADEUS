from __future__ import annotations

import asyncio
import base64
import io
import time
import wave
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app import config, models
from app.db import normalize_identity_mode, normalize_worldline
from app.services import data_relocation, data_startup
from app.services.conversation_admission import conversation_admission
from app.services.conversation_slots import keep_turn_emotion, load_turn_state, registry
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.credentials import credential_store
from app.services.provider_runtime import provider_registry
from app.services.session_manager import session_coordinator
from app.services.turn_pipeline.history_compression import schedule_history_compression
from app.services.turn_pipeline.session_state import (
    ChatSession,
    SessionState,
    render_system_prompt,
    turn_state,
)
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


class VoiceForeground:
    """The voice connection's own foreground; it never changes the chat foreground."""

    def __init__(self, session_id: str, worldline: str):
        self.session_id = session_id
        self.worldline = worldline
        self.generation = 1
        self.conversation_id: str | None = None
        self.identity_mode = "okabe"
        self.provider_id = "deepseek"
        self.model = config.DEEPSEEK_MODEL

    async def load(self) -> None:
        selected = await conversation_service.read_selected(self.session_id, self.worldline)
        if selected is None or registry.sealed(self.worldline, self.session_id, str(selected["id"])):
            return
        self.conversation_id = str(selected["id"])
        self.identity_mode = normalize_identity_mode(selected.get("identity_mode"))
        self.provider_id = str(selected.get("provider_id") or self.provider_id)
        self.model = str(selected.get("model_id") or self.model)

    async def content_epoch(self) -> int | None:
        if self.conversation_id is None:
            return None
        return await models.get_conversation_content_epoch(self.session_id, self.worldline, self.conversation_id)

    async def create_draft(self) -> str:
        """Create the voice draft's conversation without selecting it for chat."""
        from app.routers.chat_ws import sessions

        chat = sessions.get(self.session_id)
        created = await conversation_service.create(
            self.session_id, self.worldline, provider_id=self.provider_id, model_id=self.model,
            identity_mode=getattr(chat, "default_identity_mode", None) or self.identity_mode,
        )
        return str(created["id"])

    async def turn_state(self, conversation_id: str, chat: ChatSession | None) -> SessionState:
        """A private turn state; called with the conversation's admission held."""
        record = await conversation_service.require_owned(conversation_id, self.session_id, self.worldline)
        state = turn_state(chat, self.session_id)
        state.background_tasks = set()
        state.client_type = "voice"
        state.worldline = self.worldline
        state.conversation_id = conversation_id
        state.conversation_mode = "history"
        state.identity_mode = normalize_identity_mode(record.get("identity_mode"))
        state.provider_id = str(record.get("provider_id") or self.provider_id)
        state.model = str(record.get("model_id") or self.model)
        state.api_key = credential_store.get(state.provider_id) or ""
        if chat is not None:
            state.reasoning_effort = chat.reasoning_effort
            state.system_prompt = render_system_prompt(
                chat.base_system_prompt, self.worldline, chat.client_type, state.identity_mode,
            )
        state.current_epoch = state.revision = self.generation
        await load_turn_state(state, self.worldline, conversation_id)
        return state


class _TurnFrames:
    """One voice turn's way into the writer: each frame keeps the conversation and content mark of its dispatch."""

    def __init__(self, queue: asyncio.Queue, conversation_id: str, erasures: int):
        self.queue = queue
        self.mark = (conversation_id, erasures)

    async def put(self, item):
        return await self.queue.put((*item, *self.mark))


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
    from app.routers.chat_ws import sessions
    from app.services.turn_pipeline.processor import process_queued_turn
    voice = VoiceForeground(session_id, worldline)
    try:
        await voice.load()
    except Exception as exc:
        print(f"[Voice Error] ({type(exc).__name__})")
        await websocket.send_json({"type": "voice.error", "message": "Voice is temporarily unavailable"})
        await websocket.close()
        return
    await session_coordinator.acquire_lease(session_id, worldline, websocket, kind="voice")
    buffer = bytearray()
    sample_rate = 16000
    channels = 1
    last_speech_at: float | None = None
    authenticated = False
    connection_id = str(uuid4())
    send_queue: asyncio.Queue = asyncio.Queue()
    recognition = asyncio.Lock()
    turns: set[asyncio.Task] = set()

    async def writer():
        while True:
            item = await send_queue.get()
            if item is None:
                return
            epoch, payload, *mark = item
            if epoch != voice.generation:
                continue
            if mark and registry.erasures(worldline, session_id, mark[0]) != mark[1]:
                continue
            await _send_voice_payload(websocket, payload)

    async def commit(reason: str):
        async with recognition:
            try:
                await transcribe_and_dispatch(reason)
            except Exception as exc:
                if websocket.application_state == WebSocketState.DISCONNECTED:
                    raise
                print(f"[Voice Error] ({type(exc).__name__})")
                await websocket.send_json({"type": "voice.error", "message": "Voice turn failed"})

    async def transcribe_and_dispatch(reason: str):
        nonlocal buffer, last_speech_at
        pcm = bytes(buffer)
        buffer.clear()
        last_speech_at = None
        minimum_bytes = int(sample_rate * channels * 2 * config.VAD_MIN_SPEECH_MS / 1000)
        if len(pcm) < minimum_bytes:
            await websocket.send_json({"type": "voice.discarded", "reason": "too_short"})
            return
        await websocket.send_json({"type": "stt.status", "state": "transcribing", "reason": reason})
        start_generation, start_conversation = voice.generation, voice.conversation_id
        try:
            start_epoch = await voice.content_epoch()
        except ConversationNotFound:
            await websocket.send_json({"type": "voice.discarded", "reason": "context_changed"})
            return
        try:
            text, emotion, confidence = await speech_service.transcribe_pcm(pcm, sample_rate, channels)
        except Exception as exc:
            print(f"[STT Error] ({type(exc).__name__})")
            await websocket.send_json({"type": "voice.error", "stage": "stt", "message": "Speech recognition failed", "degraded": True})
            return
        if not session_coordinator.holds_lease(session_id, worldline, websocket, kind="voice"):
            return  # replaced while recognising: its socket is already closed
        if not text:
            await websocket.send_json({"type": "stt.final", "content": text, "emotion": emotion, "confidence": confidence})
            return
        finishing = {entry.task for entry in registry.entries(session_id)
                     if entry.connection_id == connection_id and entry.replied and not entry.task.done()}
        if finishing:
            await asyncio.wait(finishing)
        conversation_id = start_conversation or await voice.create_draft()
        async with conversation_admission(worldline, session_id, conversation_id):
            slot = registry.slot(worldline, session_id, conversation_id)
            try:
                changed = (
                    not session_coordinator.holds_lease(session_id, worldline, websocket, kind="voice")
                    or voice.generation != start_generation
                    or voice.conversation_id not in (start_conversation, None)
                    or slot.sealed
                    or (start_conversation is not None
                        and await models.get_conversation_content_epoch(session_id, worldline, conversation_id)
                        != start_epoch)
                )
            except ConversationNotFound:
                changed = True
            busy = not changed and slot.busy()
            entry = None
            if not changed and not busy:
                state = await voice.turn_state(conversation_id, sessions.get(session_id))
                frames = _TurnFrames(send_queue, conversation_id,
                                     registry.erasures(worldline, session_id, conversation_id))
                entry = registry.register(worldline, session_id, conversation_id, "voice", connection_id)
                state.slot_entry = entry
                entry.state = state
                voice.conversation_id = conversation_id
        if changed:
            await websocket.send_json({"type": "voice.discarded", "reason": "context_changed"})
            return
        if busy:
            await websocket.send_json({"type": "stt.final", "content": text, "emotion": emotion, "confidence": confidence})
            await websocket.send_json({
                "type": "error", "code": "conversation_busy", "recoverable": True,
                "message": "这个会话正在生成回复，请稍后再说。",
            })
            return
        try:
            await soul_engine.apply_speech_emotion(
                session_id, worldline, emotion, confidence, identity_mode=state.identity_mode,
            )
            await websocket.send_json({"type": "stt.final", "content": text, "emotion": emotion, "confidence": confidence})
        except BaseException:
            entry.release()
            raise
        task = asyncio.create_task(run_turn(state, text, conversation_id, frames))
        entry.attach(task)
        turns.add(task)
        task.add_done_callback(turns.discard)

    async def run_turn(state, text: str, conversation_id: str, frames: _TurnFrames) -> None:
        await process_queued_turn(state, text, frames, voice.generation)
        if state.erasure_pending:
            return
        async with conversation_admission(worldline, session_id, conversation_id):
            slot = registry.slot(worldline, session_id, conversation_id)
            keep_turn_emotion(slot, state)
            if state.turn_provider is not None:
                await schedule_history_compression(slot, state.turn_provider, state)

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
                api_key = credential_store.get(voice.provider_id)
                provider_snapshot = provider_registry.snapshot(
                    voice.provider_id,
                    voice.model,
                )
                if provider_snapshot.credential_required and not api_key:
                    await websocket.send_json({"type": "voice.error", "message": "API key required"})
                    continue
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
    except RuntimeError:
        # Sending on a socket the server already closed, e.g. after its lease was replaced.
        if websocket.application_state != WebSocketState.DISCONNECTED:
            raise
    finally:
        writer_task.cancel()
        monitor_task.cancel()
        for task in turns:
            task.cancel()
        await asyncio.gather(writer_task, monitor_task, *turns, return_exceptions=True)
        session_coordinator.release_lease(session_id, websocket, kind="voice")
