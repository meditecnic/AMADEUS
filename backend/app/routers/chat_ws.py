import asyncio
import logging
from uuid import uuid4
from anyio import CancelScope
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState
from app.services.model_catalog import model_catalog
from app.services.conversation_admission import conversation_admission
from app.services.conversation_slots import registry, reset_window
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.foreground import CommitFailed, counters
from app.services.foreground_flows import (
    ClaimRefused,
    MaterializeFailed,
    RuntimeScope,
    commit_claim,
    create_draft_conversation,
    materialize,
    prepare_claim,
    reset_generation,
    runtime_locked,
    settle_change,
    switch_conversation,
    switch_worldline,
    update_runtime,
)
from app.services.tts_queue import tts_manager
from app.services.session_manager import cancel_inflight, session_coordinator
from app.services.chat_turn_queue import SEND_FAILED, SEND_NOT_FOUND
from app.services.turn_pipeline.session_state import (
    ChatSession,
    get_session_allowed_emotions,
    turn_state,
)
from app.services.turn_pipeline.session_runtime import (
    _runtime_error,
    _system_prompt_changes_persona,
    foreground_runtime,
    normalize_effort,
    queued_effort,
    set_runtime,
)
from app.services.turn_pipeline.processor import (
    _V2_DELIVERY_TYPES,
    _V2_TERMINAL_TYPES,
)
from app.services.turn_pipeline.tts_delivery import (
    run_tts_pipeline,
    stop_turn_voice,
)
from app.services.turn_pipeline.background_tasks import (
    _log_background_task_failure,
)

from app.services.diagnostics import diagnostic_runtime

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_USER_MESSAGE_LENGTH = 8000


def _send_error(code: str, message: str) -> dict:
    return {"type": "error", "code": code, "recoverable": True, "message": message}


SEND_MISMATCH = _send_error("send_conversation_mismatch", "这条消息属于另一个会话，没有发出。")
SEND_NOT_READY = _send_error("send_not_ready", "连接还没准备好，请稍后再发。")
SEND_TOO_LONG = _send_error("send_too_long", "消息太长了，请分几次发（上限 8000 字）。")
SEND_INVALID_ATTACHMENTS = _send_error("send_invalid", "附件无效或已发送，请重新添加后再试。")
SEND_PROCESSING = _send_error("send_conversation_busy", "系统正在处理中，请稍后再试")
SEND_OBSOLETE_FIELD = _send_error("send_invalid", "禁止使用已废弃的 'message' 字段")
SEND_MISSING_CONTENT = _send_error("send_invalid", "聊天消息中缺失 'content' 字段")
SEND_EMPTY = _send_error("send_invalid", "发送的内容不能为空")


sessions: dict[str, ChatSession] = {}


def chat_session(session_id: str) -> ChatSession:
    session = sessions.get(session_id)
    if session is None:
        session = sessions[session_id] = ChatSession(session_id)
    return session


def _turn_states(session: ChatSession):
    states = [turn.state for turn in session.turn_queue.turns() if turn.state is not None]
    if session.active_task_state is not None:
        states.append(session.active_task_state)
    return states


async def close_chat_sessions() -> None:
    """Drain turn writes before service shutdown, within the desktop exit budget."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 1.0
    current_sessions = list(sessions.values())
    active = set(active_chat_tasks())
    for session in current_sessions:
        try:
            await asyncio.wait_for(session.foreground.shutdown(), 0.25)
        except TimeoutError:
            logger.warning("[Shutdown] the foreground of session %s did not settle", session.session_id)
    for task in active:
        task.cancel()
    for entry in registry.entries():
        entry.cancel()
    if active:
        await asyncio.wait(active, timeout=0.25)

    background = {task for session in current_sessions
                  for task in session.background_tasks if not task.done()}
    if background:
        await asyncio.wait(background, timeout=max(0.0, deadline - loop.time()))
    pending = {task for task in active | background if not task.done()}
    for task in pending:
        task.cancel()

    async def close_stream(stream):
        try:
            await stream.aclose()
        except Exception as exc:
            logger.warning("[Shutdown] stream close failed (%s)", type(exc).__name__)

    closing = set()
    for session in current_sessions:
        for state in _turn_states(session):
            for stream in state.active_streams:
                closing.add(asyncio.create_task(close_stream(stream)))
            state.active_streams.clear()
    waiting = pending | closing
    if waiting:
        done, remaining = await asyncio.wait(
            waiting, timeout=max(0.0, deadline - loop.time()),
        )
        for task in done:
            if not task.cancelled():
                task.exception()
        for task in remaining:
            # Asyncio cannot force a task that suppresses cancellation to finish.
            # Do not let its cleanup hold up the process shutdown indefinitely.
            task.cancel()
            task.add_done_callback(_log_background_task_failure)


def active_chat_tasks() -> list[asyncio.Task]:
    tasks = [session.active_task for session in sessions.values()
             if session.active_task is not None and not session.active_task.done()]
    tasks.extend(registry.active_tasks())
    return tasks


def has_chat_work() -> bool:
    return bool(active_chat_tasks()) or registry.has_work()


def _current_content(turn) -> bool:
    if turn is None or turn.erasure_mark is None:
        return True
    return registry.erasures(turn.worldline, turn.queue.view.session_id, turn.conversation_id) == turn.erasure_mark


def _drain_receipts(send_queue: asyncio.Queue) -> None:
    send_queue.closed = True
    while True:
        try:
            item = send_queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        if item is not None and len(item) > 3 and item[3] is not None and not item[3].done():
            item[3].set_result(False)
        send_queue.task_done()


async def writer_loop(send_queue: asyncio.Queue, session: ChatSession, websocket: WebSocket):
    try:
        while True:
            msg = await send_queue.get()
            if msg is None:
                send_queue.task_done()
                break
            
            # Unpack msg
            msg_epoch, payload, *delivery = msg
            turn, delivered = delivery if delivery else (None, None)
            eligible = (msg_epoch is None or msg_epoch == session.current_epoch) and _current_content(turn) and (
                turn is None or not turn.hidden
            )
            if (isinstance(payload, dict) and payload.get("type") == "memory.recorded"
                    and (session.protocol_version < 2
                         or payload.get("conversation_id") != session.conversation_id)):
                send_queue.task_done()
                continue
            if eligible:
                observer = None
                payload_type = payload.get("type") if isinstance(payload, dict) else None
                turn_id = payload.get("turn_id") if isinstance(payload, dict) else None
                generation = payload.get("generation") if isinstance(payload, dict) else None
                if (
                    payload_type in _V2_DELIVERY_TYPES
                    and isinstance(turn_id, str)
                    and isinstance(generation, int)
                ):
                    observer = diagnostic_runtime.find_turn_observer(turn_id, generation)
                if payload_type == "error" and str(payload.get("code", "")).startswith("send_"):
                    counters.send_rejections[payload["code"]] += 1
                try:
                    await websocket.send_json(payload)
                except asyncio.CancelledError:
                    eligible = False
                    raise
                except WebSocketDisconnect:
                    eligible = False
                    if observer is not None:
                        observer.delivery(payload, "failed", "websocket_disconnected")
                    if payload_type in _V2_TERMINAL_TYPES and turn_id is not None:
                        diagnostic_runtime.release_turn_observer(turn_id, generation)
                    raise
                except Exception:
                    eligible = False
                    # Broad on purpose: record any transport failure for
                    # diagnostics, then re-raise it unchanged.
                    if observer is not None:
                        observer.delivery(payload, "failed", "transport_failed")
                    if payload_type in _V2_TERMINAL_TYPES and turn_id is not None:
                        diagnostic_runtime.release_turn_observer(turn_id, generation)
                    raise
                else:
                    if observer is not None:
                        observer.delivery(payload, "succeeded")
                    if payload_type in _V2_TERMINAL_TYPES and turn_id is not None:
                        diagnostic_runtime.release_turn_observer(turn_id, generation)
                finally:
                    if delivered is not None and not delivered.done():
                        delivered.set_result(eligible)
            elif delivered is not None and not delivered.done():
                delivered.set_result(False)
            send_queue.task_done()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        # Broad on purpose: the writer ends quietly; the reader's finally
        # cancels and gathers it on disconnect.
        print(f"[Writer Exception] Session {session.session_id}: ({type(e).__name__})")
    finally:
        _drain_receipts(send_queue)


class ChatConnection:
    def __init__(self, session: ChatSession, websocket: WebSocket):
        self.session = session
        self.websocket = websocket
        self.connection_id = str(uuid4())
        self.send_queue = asyncio.Queue()
        self.writer_task = asyncio.create_task(writer_loop(self.send_queue, session, websocket))
        self.authenticated = False
        self.runtime_scope = RuntimeScope()
        self.memory_unsubscribe = None

    @property
    def manager(self):
        return self.session.foreground

    @property
    def owner(self) -> bool:
        return self.session.current.owner == self.connection_id

    def reply(self, frame: dict) -> None:
        self.send_queue.put_nowait((None, frame))

    def subscribe_memory(self) -> None:
        session = self.session
        if self.memory_unsubscribe is not None:
            self.memory_unsubscribe()
            self.memory_unsubscribe = None
        if session.protocol_version >= 2:
            from app.services.memory_v11.events import subscribe
            scope = (session.session_id, session.worldline)

            def receive(payload):
                if (not self.writer_task.done() and self.owner
                        and scope == (session.session_id, session.worldline)
                        and payload["conversation_id"] == session.conversation_id):
                    self.send_queue.put_nowait((session.generation, payload))

            self.memory_unsubscribe = subscribe((*scope, lambda: session.identity_mode), receive)

    async def authenticate(self, data: dict) -> None:
        session = self.session
        row_failed = False
        try:
            async with runtime_locked(session):
                claim = await prepare_claim(session, data, self.runtime_scope)
                new, replaced = await commit_claim(session, self.connection_id, self.websocket, claim)
                if (claim.row_update is not None and session.current.owner == self.connection_id
                        and session.current.generation == new.generation):
                    try:
                        async with conversation_admission(new.worldline, session.session_id, new.conversation_id):
                            await conversation_service.update(
                                new.conversation_id, session.session_id, new.worldline, claim.row_update,
                            )
                    except Exception as exc:
                        logger.warning("[Runtime] could not update session %s (%s)",
                                       session.session_id, type(exc).__name__)
                        row_failed = True
        except ClaimRefused as refused:
            self.reply(refused.frame)
            return
        except Exception as exc:
            if not isinstance(exc, CommitFailed):
                logger.warning("[Auth] could not claim session %s (%s)", session.session_id, type(exc).__name__)
            self.reply({"type": "error", "recoverable": True, "message": "连接暂时没能接管会话，请稍后重试。"})
            return
        await session_coordinator.close_replaced(session.session_id, replaced.sockets)
        if replaced.owners:
            await asyncio.gather(*(session.turn_queue.disconnect(owner) for owner in replaced.owners))
        if replaced.inflight is not None:
            await cancel_inflight(replaced.inflight)
        if session.current.owner != self.connection_id:
            return
        if row_failed:
            self.runtime_scope.expected = (self.connection_id, new.generation, new.worldline, new.conversation_id)
            self.reply({"type": "error", "code": "runtime_update_failed",
                        "message": "无法更新会话设置，请稍后再试。"})
            return
        if session.generation == new.generation:
            self.subscribe_memory()
        self.authenticated = True
        session.turn_queue.channel = (self.connection_id, self.send_queue)
        self.reply({
            "type": "session.ready",
            "provider_id": claim.provider_id,
            "model": claim.model,
            "reasoning_effort": new.reasoning_effort,
            "conversation_mode": new.mode,
            "conversation_id": new.conversation_id,
            "worldline": new.worldline,
            "generation": new.generation,
            "emotion": claim.emotion,
        })

    def switch_failed(self, frame: dict) -> None:
        self.manager.suspend(self.connection_id)
        self.reply(frame)

    async def switch_conversation(self, data: dict) -> None:
        session = self.session
        conversation_id = str(data.get("conversation_id") or "").strip()
        request_id = str(data.get("request_id") or "").strip()
        if not conversation_id:
            self.reply({"type": "error", "message": "conversation.switch requires conversation_id"})
            return
        failure = {
            "type": "conversation.switch_error",
            "request_id": request_id,
            "code": "conversation_switch_failed",
            "message": "会话切换失败，当前会话已保留。",
        }
        try:
            async with runtime_locked(session):
                old, new, emotion = await switch_conversation(session, self.connection_id, conversation_id, data)
        except ConversationNotFound:
            self.switch_failed({**failure, "code": "conversation_not_found",
                                "message": "请求的会话不存在或不属于当前世界线。"})
            return
        except Exception as exc:
            logger.warning("[Conversation] switch failed for session %s (%s)", session.session_id, type(exc).__name__)
            self.switch_failed(failure)
            return
        self.reply({
            "type": "conversation.switched",
            "request_id": request_id,
            "conversation_id": new.conversation_id,
            "worldline": new.worldline,
            "generation": new.generation,
            "emotion": emotion,
            "reasoning_effort": new.reasoning_effort,
        })
        await settle_change(session, old.generation, new.generation)
        if session.generation == new.generation:
            self.subscribe_memory()

    async def switch_worldline(self, data: dict) -> None:
        session = self.session
        request_id = str(data.get("request_id") or "").strip()
        target = str(data.get("target_worldline") or "").strip()
        mode = str(data.get("conversation_mode") or "draft").strip()
        if target not in {"steins_gate", "beta"}:
            self.switch_failed({
                "type": "worldline.switch_error",
                "request_id": request_id,
                "code": "invalid_worldline",
                "message": "worldline.switch requires a valid target_worldline",
            })
            return
        if mode not in {"draft", "history"}:
            mode = "draft"
        try:
            async with runtime_locked(session):
                old, new, (provider_id, model), emotion = await switch_worldline(
                    session, target, mode, data, connection_id=self.connection_id, bind=True,
                )
        except Exception as exc:
            logger.warning("[Worldline] switch failed for session %s (%s)", session.session_id, type(exc).__name__)
            self.switch_failed({
                "type": "worldline.switch_error",
                "request_id": request_id,
                "code": "worldline_switch_failed",
                "message": "世界线切换失败，当前世界线已保留。",
            })
            return
        self.reply({
            "type": "worldline.switched",
            "request_id": request_id,
            "worldline": new.worldline,
            "conversation_mode": new.mode,
            "conversation_id": new.conversation_id,
            "generation": new.generation,
            "emotion": emotion,
            "provider_id": provider_id,
            "model": model,
            "reasoning_effort": new.reasoning_effort,
        })
        await settle_change(session, old.generation, new.generation)
        if session.generation == new.generation:
            self.subscribe_memory()

    async def reset(self, frames: list[dict]) -> bool:
        session = self.session
        turn_queue = session.turn_queue
        active = turn_queue.active()
        if active is None:
            turn_queue.cancel_pending_start()
        result = await reset_generation(session, self.connection_id)
        if active is not None:
            await turn_queue.cancel(active)
        if result is not None:
            await settle_change(session, result[0].generation, result[1].generation)
        if session.active_task is not None and session.active_task_connection_id == self.connection_id:
            await cancel_inflight(session.active_task_state)
        for frame in frames:
            self.reply(frame)
        return result is not None

    async def config_update(self, data: dict) -> None:
        session = self.session
        if "sovits_url" in data:
            session.sovits_url = data["sovits_url"]
        needs_reset = False
        raw_default_mode = data.get("default_identity_mode", data.get("identity_mode"))
        if raw_default_mode is not None:
            from app.db import normalize_identity_mode
            try:
                session.default_identity_mode = normalize_identity_mode(str(raw_default_mode))
            except ValueError:
                session.default_identity_mode = "okabe"
            if session.conversation_mode == "draft":
                await update_runtime(session, self.connection_id, identity_mode=session.default_identity_mode)
        if "self_name" in data:
            # Reserved/overlong names fail closed to "" (client shows the hint).
            from app.services.prompt_compiler import sanitize_self_name
            session.self_name = sanitize_self_name(data.get("self_name"))
        if "system_prompt" in data and _system_prompt_changes_persona(session, data.get("system_prompt")):
            session.base_system_prompt = data["system_prompt"]
            needs_reset = True
        new_worldline = data.get("worldline")
        if new_worldline in ("steins_gate", "beta") and session.worldline != new_worldline:
            try:
                async with runtime_locked(session):
                    old, new, _runtime, _emotion = await switch_worldline(
                        session, new_worldline, "history", data, connection_id=self.connection_id, bind=False,
                    )
            except Exception as exc:
                logger.warning("[Worldline] config switch failed for session %s (%s)",
                               session.session_id, type(exc).__name__)
                self.switch_failed({"type": "error", "recoverable": True,
                                    "message": "世界线切换失败，当前世界线已保留。"})
            else:
                await settle_change(session, old.generation, new.generation)
                if session.generation == new.generation:
                    self.subscribe_memory()
                needs_reset = False

        if needs_reset:
            reset = await self.reset([
                {"type": "error", "code": "turn_interrupted", "recoverable": True,
                 "message": "人设更新中断了进行中的回复。请再发一次。"},
                {"type": "status", "dsk": "idle", "state": "done"},
            ])
            current = session.current
            if reset and current.conversation_id is not None:
                async with conversation_admission(current.worldline, session.session_id, current.conversation_id):
                    await reset_window(current.worldline, session.session_id, current.conversation_id)

        if "temperature" in data:
            try:
                session.temperature = max(0.0, min(1.2, float(data["temperature"])))
            except (ValueError, TypeError):
                pass
        if "enable_tts" in data:
            session.enable_tts = bool(data["enable_tts"])
        if "model" in data:
            await self.update_model(str(data.get("model") or "").strip())
        if "reasoning_effort" in data:
            binding = self.manager.implicit(self.connection_id)
            if binding is not None:
                try:
                    provider_id, model = await foreground_runtime(session)
                except ConversationNotFound:
                    provider_id = model = None
                if provider_id is not None:
                    effort = normalize_effort(provider_id, model, data.get("reasoning_effort"))
                    if await update_runtime(session, self.connection_id, reasoning_effort=effort):
                        queued_effort(session, binding.worldline, binding.conversation_id, effort)
            # Echo the effective tier so clients can reconcile saved aliases.
            self.reply({"type": "config_applied", "reasoning_effort": session.reasoning_effort})
        self.subscribe_memory()

    async def update_model(self, requested: str) -> None:
        session = self.session
        binding = self.manager.implicit(self.connection_id)
        if not requested or binding is None:
            return
        try:
            provider_id, _model = await foreground_runtime(session)
        except ConversationNotFound:
            return
        # Catalog-driven only: refuse unknown/unverified non-custom.
        if not model_catalog.public_model(provider_id, requested).get("callable"):
            return
        if binding.mode == "draft":
            await update_runtime(session, self.connection_id, draft_model=requested)
            return
        try:
            async with conversation_admission(binding.worldline, session.session_id, binding.conversation_id):
                await conversation_service.update(
                    binding.conversation_id, session.session_id, binding.worldline, {"model_id": requested},
                )
        except Exception as exc:
            logger.warning("[Runtime] could not update the model of session %s (%s)",
                           session.session_id, type(exc).__name__)

    async def interrupt(self) -> None:
        session = self.session
        state = session.active_task_state
        await self.reset([])
        if state is not None:
            tts_manager.cancel_pending(state.tts_key)
        self.reply({
            "type": "text_chunk",
            "content": "[Interrupted by user]",
            "emotion": "neutral",
            "audio_degraded": True,
            "degraded_reason": "interrupted",
        })
        self.reply({"type": "status", "dsk": "idle", "state": "done", "tts": "idle"})

    def tts_debug(self, data: dict) -> None:
        session = self.session
        if "content" not in data or "emotion" not in data:
            self.reply({"type": "error", "message": "tts_debug 需要 content 和 emotion 字段"})
            return
        emotion = data.get("emotion", "neutral")
        content = data.get("content", "").strip()
        if not content:
            return
        if emotion not in get_session_allowed_emotions(session):
            self.reply({"type": "error", "message": f"未知情绪: {emotion}"})
            return
        if session.is_busy or session.turn_queue.active() is not None:
            self.reply({"type": "error", "message": "系统正在处理中，请稍后再试"})
            return
        current = session.current
        state = turn_state(session, session.session_id)
        state.worldline = current.worldline
        state.conversation_id = current.conversation_id
        state.conversation_mode = current.mode
        state.identity_mode = current.identity_mode
        state.current_epoch = state.revision = current.generation
        session.active_task_state = state
        session.active_task_generation = current.generation
        session.active_task_connection_id = self.connection_id
        session.active_task = state.active_task = asyncio.create_task(
            run_tts_pipeline(state, content, emotion, self.send_queue, current.generation)
        )

    def stale_target(self) -> bool:
        """A control command without a task ID acts only on this connection's confirmed target."""
        if self.manager.binding(self.connection_id) is not None:
            return False
        self.reply({"type": "error", "code": "turn_scope_mismatch", "recoverable": True,
                    "message": "界面和当前会话不一致，已重新对齐，请再试一次。"})
        return True

    async def voice_stop(self) -> None:
        session = self.session
        if self.stale_target():
            return
        active = session.turn_queue.active()
        pending = session.turn_queue.pending_start() if active is None else None
        if pending is not None:
            pending.voice_stopped = True
        elif active is not None:
            await stop_turn_voice(active.state)
        elif session.active_task_state is not None:
            await stop_turn_voice(session.active_task_state)
        self.reply({
            "type": "status",
            "dsk": "thinking" if active is not None or pending is not None or session.is_busy else "idle",
            "state": "voice_stopped",
            "tts": "idle",
        })

    async def chat_send(self, frame_type: str, data: dict) -> None:
        session = self.session
        if "message" in data:
            self.reply(SEND_OBSOLETE_FIELD)
            return
        if "content" not in data:
            self.reply(SEND_MISSING_CONTENT)
            return
        content = data.get("content", "").strip()
        if not content and not (frame_type == "chat.send" and data.get("attachment_ids")):
            self.reply(SEND_EMPTY)
            return
        if len(content) > MAX_USER_MESSAGE_LENGTH:
            self.reply(SEND_TOO_LONG)
            return
        preview_id = data.get("voice_preview_id") if frame_type == "chat.send" else None
        raw_attachments = data.get("attachment_ids")
        attachment_ids: tuple[str, ...] = ()
        if raw_attachments is not None:
            from app.services.attachments import MAX_ATTACHMENTS_PER_MESSAGE

            if (
                frame_type != "chat.send"
                or not isinstance(raw_attachments, list)
                or len(raw_attachments) > MAX_ATTACHMENTS_PER_MESSAGE
                or any(not isinstance(item, str) or not item.strip() for item in raw_attachments)
            ):
                self.reply(SEND_INVALID_ATTACHMENTS)
                return
            attachment_ids = tuple(dict.fromkeys(item.strip() for item in raw_attachments))
        if session.is_busy or (session.protocol_version < 2 and session.turn_queue.has_work()):
            self.reply(SEND_PROCESSING)
            return
        manager = self.manager
        binding = manager.binding(self.connection_id)
        wanted = data.get("conversation_id")
        if wanted is not None:
            if binding is None or binding.mode != "history" or wanted != binding.conversation_id:
                worldline = binding.worldline if binding is not None else session.worldline
                try:
                    await conversation_service.require_owned(str(wanted), session.session_id, worldline)
                except ConversationNotFound:
                    self.reply(SEND_NOT_FOUND)
                    return
                except Exception:
                    self.reply(SEND_FAILED)
                    return
                self.reply(SEND_MISMATCH)
                return
            await self.enqueue(content, binding.worldline, binding.conversation_id, explicit=True,
                               attachment_ids=attachment_ids, voice_preview_id=preview_id)
            return
        binding = manager.implicit(self.connection_id)
        if binding is None:
            self.reply(SEND_MISMATCH)
            return
        if binding.mode == "history":
            await self.enqueue(content, binding.worldline, binding.conversation_id, explicit=False,
                               attachment_ids=attachment_ids, voice_preview_id=preview_id)
            return
        if attachment_ids:
            self.reply(SEND_INVALID_ATTACHMENTS)
            return
        await self.send_from_draft(content, binding, voice_preview_id=preview_id)

    def still_valid(self, conversation_id: str, explicit: bool):
        def check():
            if not self.owner:
                return SEND_NOT_READY
            binding = self.manager.binding(self.connection_id)
            if binding is None or binding.conversation_id != conversation_id or (binding.suspended and not explicit):
                return SEND_MISMATCH
            return None

        return check

    async def enqueue(
        self,
        content: str,
        worldline: str,
        conversation_id: str,
        *,
        explicit: bool,
        attachment_ids: tuple[str, ...] = (),
        voice_preview_id: str | None = None,
    ):
        session = self.session
        async with conversation_admission(worldline, session.session_id, conversation_id):
            return await session.turn_queue.enqueue(
                self.connection_id, content, self.send_queue,
                worldline=worldline, conversation_id=conversation_id,
                reasoning_effort=session.reasoning_effort,
                still_valid=self.still_valid(conversation_id, explicit),
                attachment_ids=attachment_ids,
                voice_preview_id=voice_preview_id,
            )

    async def send_from_draft(self, content: str, binding, *, voice_preview_id: str | None = None) -> None:
        session = self.session
        try:
            conversation_id = await create_draft_conversation(session)
        except MaterializeFailed:
            self.reply(SEND_FAILED)
            return
        async with conversation_admission(binding.worldline, session.session_id, conversation_id):
            try:
                await materialize(session, self.connection_id, binding, conversation_id)
            except CommitFailed:
                moved = self.manager.implicit(self.connection_id) is not binding
                self.reply(SEND_MISMATCH if moved else SEND_FAILED)
                return
            turn = await session.turn_queue.enqueue(
                self.connection_id, content, self.send_queue,
                worldline=binding.worldline, conversation_id=conversation_id,
                reasoning_effort=session.reasoning_effort,
                still_valid=self.still_valid(conversation_id, False),
                voice_preview_id=voice_preview_id,
            )
            if turn is None:
                self.manager.forget(self.connection_id)

    async def disconnect(self) -> None:
        session = self.session
        if self.owner:
            session.turn_queue.channel = None
        tasks = {self.writer_task}
        self.writer_task.cancel()
        try:
            if self.memory_unsubscribe is not None:
                self.memory_unsubscribe()
            await self.manager.release(self.connection_id)
            await session.turn_queue.disconnect(self.connection_id)
        finally:
            if session.active_task and session.active_task_connection_id == self.connection_id:
                if not session.active_task.done():
                    session.active_task.cancel()
                tasks.add(session.active_task)
            try:
                await asyncio.wait(tasks)
            finally:
                session_coordinator.release_lease(session.session_id, self.websocket)


@router.websocket("/ws/chat")
async def websocket_chat_endpoint(websocket: WebSocket):
    from app.security.local_transport import accept_local_websocket

    if not await accept_local_websocket(websocket):
        return
    from app.services.data_startup import available
    if not available():
        await websocket.send_json({"type": "error", "message": "Server error"})
        await websocket.close()
        return
    
    session_id = websocket.query_params.get("session_id", "default")
    session = chat_session(session_id)
    conn = ChatConnection(session, websocket)
    turn_queue = session.turn_queue
    
    try:
        while True:
            try:
                data = await websocket.receive_json()
                if not isinstance(data, dict):
                    raise ValueError("frame must be an object")
            except WebSocketDisconnect:
                break
            except Exception as e:
                if (
                    getattr(websocket, "client_state", None) == WebSocketState.DISCONNECTED
                    or getattr(websocket, "application_state", None) == WebSocketState.DISCONNECTED
                    or (
                        isinstance(e, RuntimeError)
                        and 'Cannot call "receive" once a disconnect message has been received.' in str(e)
                    )
                ):
                    break
                # Malformed JSON/frames remain recoverable on a connected socket.
                print(f"[Invalid Frame] Session {session.session_id}: ({type(e).__name__})")
                conn.reply({"type": "error", "message": "数据格式无效"})
                continue
            
            frame_type = data.get("type")
            
            if not conn.authenticated:
                if frame_type == "ping":
                    continue
                if frame_type == "session.set_runtime":
                    conn.reply(_runtime_error(data, "unauthenticated", "请先完成连接认证。"))
                    continue
                if frame_type in ("chat", "chat.send"):
                    conn.reply(SEND_NOT_READY)
                    continue
                if frame_type != "auth":
                    error_frame = {
                        "type": "error",
                        "message": "未认证。请打开设置并配置您的 API Key。",
                    }
                    if frame_type == "worldline.switch":
                        error_frame.update({
                            "type": "worldline.switch_error",
                            "request_id": data.get("request_id", ""),
                            "code": "unauthenticated",
                        })
                    conn.reply(error_frame)
                    continue
                await conn.authenticate(data)
                continue
            
            if not conn.owner:
                if frame_type in ("chat", "chat.send"):
                    conn.reply(SEND_NOT_READY)
                    continue
                break

            if frame_type == "auth":
                conn.reply({"type": "error", "message": "已完成认证，请勿重复操作"})
                continue
                
            if frame_type == "ping":
                continue

            if frame_type == "session.set_runtime":
                try:
                    async with runtime_locked(session):
                        # Defer AnyIO cancellation until the database and session updates finish.
                        with CancelScope(shield=True):
                            response = await set_runtime(session, conn.connection_id, data)
                except CommitFailed:
                    response = _runtime_error(data, "runtime_update_failed", "无法更新会话设置，请稍后再试。")
                conn.reply(response)
                continue

            if frame_type == "voice.stop":
                await conn.voice_stop()
                continue

            if frame_type == "turn.cancel":
                if conn.stale_target():
                    continue
                active = turn_queue.active()
                pending = turn_queue.cancel_pending_start() if active is None else None
                state = active.state if active is not None else session.active_task_state
                pipeline = state.active_segment_pipeline if state is not None else None
                if pipeline is not None:
                    await pipeline.cancel(reason="user_turn_cancel")
                if pending is not None:
                    pending.end()
                if active is not None:
                    await turn_queue.cancel(active)
                elif state is not None and session.active_task_connection_id == conn.connection_id:
                    await cancel_inflight(state)
                if state is not None:
                    tts_manager.cancel_pending(state.tts_key)
                conn.reply({"type": "status", "dsk": "idle", "state": "cancelled", "tts": "idle"})
                continue

            if frame_type == "turn.withdraw":
                await turn_queue.withdraw(conn.connection_id, str(data.get("task_id") or ""))
                continue

            if frame_type == "conversation.switch":
                await conn.switch_conversation(data)
                continue

            if frame_type == "worldline.switch":
                await conn.switch_worldline(data)
                continue
                
            if frame_type == "config_update":
                await conn.config_update(data)
                continue
                
            elif frame_type == "interrupt-signal":
                await conn.interrupt()
                continue

            elif frame_type == "tts_debug":
                conn.tts_debug(data)
                continue

            elif frame_type in ("chat", "chat.send"):
                await conn.chat_send(frame_type, data)
                
            else:
                conn.reply({"type": "error", "message": f"Unknown frame type: {frame_type}"})
                
    except Exception as e:
        # Broad on purpose: connection boundary; the finally below must still
        # cancel tasks and release the lease.
        print(f"[Reader Exception] Session {session_id}: ({type(e).__name__})")
        try:
            conn.reply({"type": "error", "message": "Server error"})
        except Exception as notify_exc:
            # Swallowed on purpose: the connection is already failing; not
            # being able to queue the last error frame must not skip cleanup.
            logger.warning(
                "[Reader] could not queue error frame for session %s (%s)",
                session_id,
                type(notify_exc).__name__,
            )
    finally:
        # Finish cleanup before propagating cancellation of the connection.
        cleanup = asyncio.create_task(conn.disconnect())
        try:
            await asyncio.shield(cleanup)
        finally:
            with CancelScope(shield=True):
                await cleanup
