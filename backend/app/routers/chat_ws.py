import asyncio
import logging
from uuid import uuid4
import starlette
from anyio import CancelScope
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState
from app.routers.providers import snapshot_with_model_discovery
from app.services.provider_runtime import provider_registry
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.credentials import credential_store
from app.services.conversation_admission import conversation_admission, session_admission
from app.services.tts_queue import tts_manager
from app.services.session_manager import cancel_inflight, session_coordinator
from app.services.turn_pipeline.session_state import (
    SessionState,
    get_session_allowed_emotions,
)
from app.services.turn_pipeline.processor import (
    _V2_DELIVERY_TYPES,
    _V2_TERMINAL_TYPES,
    _bind_turn_conversation,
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


# In-memory session store: { session_id: SessionState }
sessions = {}
sessions_creation_lock = asyncio.Lock()


async def close_chat_sessions() -> None:
    """Drain turn writes before service shutdown, within the desktop exit budget."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 1.0
    current_sessions = list(sessions.values())
    active = set(active_chat_tasks())
    for session in current_sessions:
        if not hasattr(session, "turn_queue"):
            continue
        session.turn_queue.owner = None
        for turn in session.turn_queue.turns():
            turn.hidden = True
    for task in active:
        task.cancel()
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
        streams = set(session.active_streams)
        for turn in session.turn_queue.turns() if hasattr(session, "turn_queue") else ():
            if turn.state is not None:
                streams.update(turn.state.active_streams)
                turn.state.active_streams.clear()
        for stream in streams:
            closing.add(asyncio.create_task(close_stream(stream)))
        session.active_streams.clear()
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
    tasks.extend(
        turn.task for session in sessions.values() if hasattr(session, "turn_queue")
        for turn in session.turn_queue.turns() if turn.task is not None and not turn.task.done()
    )
    return tasks


def has_chat_work() -> bool:
    return bool(active_chat_tasks()) or any(
        session.turn_queue.turns() for session in sessions.values() if hasattr(session, "turn_queue")
    )


def _system_prompt_changes_persona(session: "SessionState", incoming) -> bool:
    """Blank or identical prompts are not a persona change.

    The desktop settings save always includes the prompt field. An empty
    value means "unset" (the server already applied the product default at
    auth) and must not cancel an in-flight turn.
    """
    if not isinstance(incoming, str) or not incoming.strip():
        return False
    current = session.base_system_prompt or ""
    return incoming != current


async def writer_loop(send_queue: asyncio.Queue, session: SessionState, websocket: WebSocket):
    try:
        while True:
            msg = await send_queue.get()
            if msg is None:
                send_queue.task_done()
                break
            
            # Unpack msg
            msg_epoch, payload, *delivery = msg
            turn, delivered = delivery if delivery else (None, None)
            eligible = (msg_epoch is None or msg_epoch == session.current_epoch) and (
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


def _runtime_error(data: dict, code: str, message: str) -> dict:
    request_id = data.get("request_id")
    return {
        "type": "session.runtime_error",
        "request_id": request_id if isinstance(request_id, str) else "",
        "code": code,
        "message": message,
    }


async def _set_session_runtime(session: SessionState, data: dict) -> dict:
    from app.services.conversations import conversation_service

    for field in ("request_id", "provider_id", "model", "reasoning_effort"):
        if field != "request_id" and field not in data:
            continue
        value = data.get(field)
        if field == "reasoning_effort" and value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            return _runtime_error(data, "invalid_request", f"{field} 必须是非空字符串。")

    if "worldline" in data:
        expected_worldline = data.get("worldline")
        if expected_worldline not in ("steins_gate", "beta"):
            return _runtime_error(data, "invalid_request", "worldline 必须是有效的世界线。")
        if expected_worldline != session.worldline:
            return _runtime_error(
                data, "runtime_scope_mismatch", "当前会话或世界线已切换，本次模型设置未生效。",
            )

    if "conversation_id" in data:
        expected_conversation_id = data.get("conversation_id")
        if expected_conversation_id is not None:
            if not isinstance(expected_conversation_id, str) or not expected_conversation_id.strip():
                return _runtime_error(
                    data, "invalid_request", "conversation_id 必须是非空字符串或 null。",
                )
            expected_conversation_id = expected_conversation_id.strip()
        if expected_conversation_id != session.conversation_id:
            return _runtime_error(
                data, "runtime_scope_mismatch", "当前会话或世界线已切换，本次模型设置未生效。",
            )

    if data.get("read_only") is True:
        return {
            "type": "session.runtime_updated",
            "request_id": data["request_id"],
            "provider_id": session.provider_id,
            "model": session.model,
            "reasoning_effort": session.reasoning_effort,
            "effective": "immediate",
        }

    provider_id = data.get("provider_id", session.provider_id).strip()
    provider_changed = provider_id != session.provider_id
    running = session.turn_queue.active() is not None
    if running and provider_changed:
        return _runtime_error(data, "provider_busy", "请等当前回复结束后再切换供应商。")

    model = data.get("model", None if provider_changed else session.model)
    try:
        provider = provider_registry.snapshot(provider_id, model.strip() if model is not None else None)
    except KeyError:
        return _runtime_error(data, "unknown_provider", "请求的模型供应商不存在。")
    except ModelUnavailableError:
        return _runtime_error(data, "model_unavailable", "请求的模型当前不可用。")

    effort = data.get("reasoning_effort", session.reasoning_effort)
    effective_effort = model_catalog.normalize_control(
        provider.provider_id,
        provider.model_id,
        effort.strip() if isinstance(effort, str) else effort,
        getattr(provider.adapter, "base_url", None),
    )
    try:
        api_key = credential_store.get(provider.provider_id)
        if provider.credential_required and not api_key:
            return _runtime_error(data, "missing_credential", "请先在设置中保存供应商凭据。")
        if session.conversation_id is not None and ("provider_id" in data or "model" in data):
            await conversation_service.update(
                session.conversation_id,
                session.session_id,
                session.worldline,
                {"provider_id": provider.provider_id, "model_id": provider.model_id},
            )
    except Exception as exc:
        logger.warning("[Runtime] could not update session %s (%s)", session.session_id, type(exc).__name__)
        return _runtime_error(data, "runtime_update_failed", "无法更新会话设置，请稍后再试。")

    session._set_provider_credentials(provider.provider_id, api_key or "")
    session.model = provider.model_id
    session._set_reasoning_effort(effective_effort)
    return {
        "type": "session.runtime_updated",
        "request_id": data["request_id"],
        "provider_id": provider.provider_id,
        "model": provider.model_id,
        "reasoning_effort": effective_effort,
        "effective": "next_turn" if running else "immediate",
    }


def _switch_reasoning_effort(session: SessionState, data: dict) -> str | None:
    try:
        provider = provider_registry.snapshot(session.provider_id, session.model, allow_unavailable=True)
    except KeyError:
        provider = None
    effective_effort = model_catalog.normalize_control(
        session.provider_id,
        session.model,
        data.get("reasoning_effort", session.reasoning_effort),
        getattr(getattr(provider, "adapter", None), "base_url", None),
    )
    if "reasoning_effort" in data:
        session.reasoning_effort = effective_effort
    return effective_effort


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
    
    # 2. Thread-safe retrieval or initialization of session data
    session_id = websocket.query_params.get("session_id", "default")
    async with sessions_creation_lock:
        if session_id not in sessions:
            sessions[session_id] = SessionState(session_id)
        
    session = sessions[session_id]
    
    turn_queue = session.turn_queue
    
    # Connection-level send_queue and ownership of turns started by this socket.
    connection_id = str(uuid4())
    send_queue = asyncio.Queue()
    
    # 3. Writer Coroutine: reads send_queue and sends to client
    writer_task = asyncio.create_task(writer_loop(send_queue, session, websocket))
    
    authenticated = False
    rejected_runtime_scope = None
    memory_unsubscribe = None

    def subscribe_memory():
        nonlocal memory_unsubscribe
        if memory_unsubscribe is not None:
            memory_unsubscribe()
            memory_unsubscribe = None
        if session.protocol_version >= 2:
            from app.services.memory_v11.events import subscribe
            scope = (session.session_id, session.worldline)

            def receive(payload):
                if (not writer_task.done()
                        and scope == (session.session_id, session.worldline)
                        and payload["conversation_id"] == session.conversation_id):
                    send_queue.put_nowait((session.current_epoch, payload))

            memory_unsubscribe = subscribe((*scope, lambda: session.identity_mode), receive)
    
    try:
        # 4. Reader Coroutine (Main Loop): reads WebSocket frames and routes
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
                await send_queue.put((session.current_epoch, {"type": "error", "message": "数据格式无效"}))
                continue
            
            frame_type = data.get("type")
            
            # Auth logic
            if not authenticated:
                if frame_type == "ping":
                    continue
                if frame_type == "session.set_runtime":
                    send_queue.put_nowait((None, _runtime_error(
                        data, "unauthenticated", "请先完成连接认证。",
                    )))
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
                    await send_queue.put((
                        session.current_epoch,
                        error_frame,
                    ))
                    continue
                async with session.runtime_lock:
                    runtime_update = data.get("runtime_update")
                    requested_worldline = data.get("worldline", session.worldline)
                    worldline = requested_worldline if requested_worldline in ("steins_gate", "beta") else session.worldline
                    requested_protocol = data.get("protocol_version", data.get("protocol", 1))
                    protocol = 2 if requested_protocol in (2, "2", "v2") else 1
                    requested_mode = str(data.get("conversation_mode") or "history").strip()
                    if protocol < 2 or requested_mode not in {"draft", "history"}:
                        requested_mode = "history"
                    requested_conversation_id = str(data.get("conversation_id") or "").strip()
                    if runtime_update is not None and (
                        not isinstance(runtime_update, dict)
                        or rejected_runtime_scope != (
                            turn_queue.owner, session.revision, worldline, requested_conversation_id or None,
                        )
                        or (requested_mode == "draft") != (not requested_conversation_id)
                        or runtime_update.get("worldline") != worldline
                        or runtime_update.get("conversation_id") != (requested_conversation_id or None)
                        or runtime_update.get("read_only") is True
                    ):
                        send_queue.put_nowait((None, {
                            "type": "error",
                            "code": "runtime_scope_mismatch",
                            "message": "当前会话或世界线已切换，本次模型设置未生效。",
                        }))
                        continue
                    session.worldline = worldline
                    session.protocol_version = protocol
                    if requested_mode == "history" and requested_conversation_id:
                        from app.services.conversations import (
                            ConversationNotFound,
                            conversation_service,
                        )
                        try:
                            await conversation_service.select(
                                session.session_id,
                                session.worldline,
                                requested_conversation_id,
                            )
                        except ConversationNotFound:
                            await send_queue.put((
                                session.current_epoch,
                                {
                                    "type": "error",
                                    "message": "请求的会话不存在或不属于当前世界线。",
                                },
                            ))
                            continue
                    # Client settings default for draft materialize (never infer from nicknames).
                    raw_default_mode = data.get("default_identity_mode", data.get("identity_mode"))
                    if raw_default_mode is not None:
                        from app.db import normalize_identity_mode as _norm_mode
                        try:
                            session.default_identity_mode = _norm_mode(str(raw_default_mode))
                        except ValueError:
                            session.default_identity_mode = "okabe"
                    if "self_name" in data:
                        # Reserved/overlong names fail closed to "" (client shows the hint).
                        from app.services.prompt_compiler import sanitize_self_name
                        session.self_name = sanitize_self_name(data.get("self_name"))
                    if "client" in data:
                        session.client_type = data["client"]

                    if requested_mode == "draft":
                        await session.enter_draft()
                        rejected_runtime_scope = (
                            turn_queue.owner, session.revision, session.worldline, None,
                        )
                        if runtime_update is None:
                            requested_provider_id = str(
                                data.get("provider_id") or session.provider_id
                            ).strip()
                            requested_model = str(data.get("model") or "").strip() or None
                            try:
                                draft_provider = await snapshot_with_model_discovery(
                                    requested_provider_id,
                                    requested_model,
                                )
                            except (KeyError, ModelUnavailableError):
                                await send_queue.put((
                                    session.current_epoch,
                                    {
                                        "type": "error",
                                        "code": "model_unavailable",
                                        "recoverable": True,
                                        "message": "请求的模型供应商不可用。",
                                    },
                                ))
                                continue
                            session._set_provider_credentials(
                                draft_provider.provider_id,
                                credential_store.get(draft_provider.provider_id),
                            )
                            session.model = draft_provider.model_id
                    else:
                        await session.load_from_db()
                    if runtime_update is not None:
                        async with session_admission(session):
                            with CancelScope(shield=True):
                                runtime_result = await _set_session_runtime(session, runtime_update)
                        if runtime_result["type"] == "session.runtime_error":
                            send_queue.put_nowait((None, {
                                "type": "error",
                                "code": runtime_result["code"],
                                "message": runtime_result["message"],
                            }))
                            continue
                    rejected_runtime_scope = (
                        turn_queue.owner, session.revision, session.worldline, session.conversation_id,
                    )
                    api_key = credential_store.get(session.provider_id)
                    try:
                        provider_snapshot = await snapshot_with_model_discovery(
                            session.provider_id,
                            session.model,
                        )
                    except (KeyError, ModelUnavailableError):
                        await send_queue.put((
                            session.current_epoch,
                            {
                                "type": "error",
                                "code": "model_unavailable",
                                "recoverable": True,
                                "message": "请求的模型当前不可用。",
                            },
                        ))
                        continue
                    if provider_snapshot.credential_required and not api_key:
                        await send_queue.put((
                            session.current_epoch,
                            {
                                "type": "error",
                                "message": (
                                    f"缺失 {session.provider_id} API Key。"
                                    "请打开设置保存供应商凭据后重新连接。"
                                ),
                            },
                        ))
                        continue
                    # Store credentials in session
                    session._set_provider_credentials(session.provider_id, api_key or "")
                    if "sovits_url" in data:
                        session.sovits_url = data["sovits_url"]

                    from app.security.prompt import get_rendered_system_prompt, SYSTEM_PROMPT_BASE

                    base_prompt = data.get("system_prompt") or SYSTEM_PROMPT_BASE
                    session.base_system_prompt = base_prompt
                    session.system_prompt = get_rendered_system_prompt(
                        base_prompt,
                        session.worldline,
                        session.client_type,
                        identity_mode=session.identity_mode,
                    )

                    if "temperature" in data:
                        try:
                            temp = float(data["temperature"])
                            session.temperature = max(0.0, min(1.2, temp))
                        except (ValueError, TypeError):
                            pass
                    if "enable_tts" in data:
                        session.enable_tts = bool(data["enable_tts"])
                    if runtime_update is None:
                        effort = data.get("reasoning_effort")
                        if (
                            session.conversation_id is not None
                            and (
                                data.get("provider_id", session.provider_id) != session.provider_id
                                or data.get("model", session.model) != session.model
                            )
                        ):
                            effort = None
                        session.reasoning_effort = model_catalog.normalize_control(
                            session.provider_id, session.model, effort,
                            getattr(provider_snapshot.adapter, "base_url", None),
                        )
                    ready_runtime = {
                        "provider_id": session.provider_id,
                        "model": session.model,
                        "reasoning_effort": session.reasoning_effort,
                    }

                    previous_owners = {turn.owner for turn in turn_queue.turns()}
                    turn_queue.owner = connection_id
                    session.current_epoch += 1
                    session.revision = session.current_epoch
                    authenticated = True
                subscribe_memory()
                await session_coordinator.persist_current(session.session_id, session.worldline, session.revision)
                await session_coordinator.acquire_lease(session.session_id, session.worldline, websocket)
                if previous_owners:
                    await asyncio.gather(*(turn_queue.disconnect(owner) for owner in previous_owners))
                    if session.conversation_id is not None:
                        await session.reload_history()
                if (
                    session.active_task is not None
                    and not session.active_task.done()
                    and session.active_task_connection_id != connection_id
                ):
                    if await cancel_inflight(session):
                        await session.reload_history()
                if turn_queue.owner != connection_id:
                    break
                await send_queue.put((session.current_epoch, {
                    "type": "session.ready",
                    **ready_runtime,
                    "conversation_mode": session.conversation_mode,
                    "conversation_id": session.conversation_id,
                    "worldline": session.worldline,
                    "generation": session.current_epoch,
                    "emotion": session.last_assistant_emotion,
                }))
                continue
            
            if turn_queue.owner != connection_id:
                break

            # Already authenticated, check duplicate auth
            if frame_type == "auth":
                await send_queue.put((session.current_epoch, {"type": "error", "message": "已完成认证，请勿重复操作"}))
                continue
                
            # Handle ping frames (keep-alive)
            if frame_type == "ping":
                continue

            if frame_type == "session.set_runtime":
                async with session.runtime_lock, session_admission(session):
                    if turn_queue.owner != connection_id:
                        break
                    # Defer AnyIO cancellation until the database and session updates finish.
                    with CancelScope(shield=True):
                        response = await _set_session_runtime(session, data)
                    send_queue.put_nowait((None, response))
                continue

            if frame_type == "voice.stop":
                active = turn_queue.active()
                pending = turn_queue.pending_start() if active is None else None
                if pending is not None:
                    pending.voice_stopped = True
                else:
                    await stop_turn_voice(active.state if active is not None else session)
                await send_queue.put((session.current_epoch, {
                    "type": "status",
                    "dsk": "thinking" if active is not None or pending is not None or session.is_busy else "idle",
                    "state": "voice_stopped",
                    "tts": "idle",
                }))
                continue

            if frame_type == "turn.cancel":
                active = turn_queue.active()
                pending = turn_queue.cancel_pending_start() if active is None else None
                turn_state = active.state if active is not None else session
                turn_id = pending.id if pending is not None else turn_state.active_turn_id
                pipeline = turn_state.active_segment_pipeline
                if pipeline is not None:
                    await pipeline.cancel(reason="user_turn_cancel")
                elif session.protocol_version >= 2 and turn_id:
                    await send_queue.put((session.current_epoch, {
                        "type": "turn.cancelled",
                        "conversation_id": session.conversation_id,
                        "turn_id": turn_id,
                        "generation": turn_state.revision,
                    }))
                if active is not None:
                    await turn_queue.cancel(active)
                else:
                    await cancel_inflight(session)
                tts_manager.cancel_pending(turn_state.tts_key)
                await send_queue.put((session.current_epoch, {
                    "type": "status",
                    "dsk": "idle",
                    "state": "cancelled",
                    "tts": "idle",
                }))
                continue

            if frame_type == "turn.withdraw":
                await turn_queue.withdraw(connection_id, str(data.get("task_id") or ""))
                continue

            if frame_type == "conversation.switch":
                conversation_id = str(data.get("conversation_id") or "").strip()
                request_id = str(data.get("request_id") or "").strip()
                if not conversation_id:
                    await send_queue.put((session.current_epoch, {
                        "type": "error",
                        "message": "conversation.switch requires conversation_id",
                    }))
                    continue
                from app.services.conversations import ConversationNotFound, conversation_service
                try:
                    await conversation_service.require_owned(
                        conversation_id,
                        session.session_id,
                        session.worldline,
                    )
                except ConversationNotFound as exc:
                    await send_queue.put((session.current_epoch, {
                        "type": "conversation.switch_error",
                        "request_id": request_id,
                        "code": "conversation_not_found",
                        "message": "请求的会话不存在或不属于当前世界线。",
                    }))
                    continue
                runtime_snapshot = {
                    "conversation_id": session.conversation_id,
                    "conversation_mode": session.conversation_mode,
                    "history": session.history,
                    "memory_summary": session.memory_summary,
                    "provider_id": session.provider_id,
                    "model": session.model,
                    "api_key": session.api_key,
                    "identity_mode": session.identity_mode,
                    "last_assistant_emotion": session.last_assistant_emotion,
                    "consecutive_no_emo_tags": session.consecutive_no_emo_tags,
                }
                previous_selected = None
                try:
                    previous_selected = await conversation_service.get_selected(
                        session.session_id,
                        session.worldline,
                    )
                    await turn_queue.hide_active()
                    pipeline = session.active_segment_pipeline
                    if pipeline is not None:
                        await pipeline.cancel(reason="superseded_generation")
                    await cancel_inflight(session)
                    await conversation_service.select(
                        session.session_id,
                        session.worldline,
                        conversation_id,
                    )
                    session.history_epoch += 1
                    session.current_epoch += 1
                    session.revision = session.current_epoch
                    await session.load_from_db()
                except Exception as switch_exc:
                    # Broad on purpose: any DB/runtime failure must roll back
                    # and answer conversation.switch_error, never end the reader.
                    logger.warning(
                        "[Conversation] switch failed for session %s (%s); rolling back",
                        session.session_id,
                        type(switch_exc).__name__,
                    )
                    for attribute, value in runtime_snapshot.items():
                        setattr(session, attribute, value)
                    try:
                        if previous_selected is None:
                            raise RuntimeError("previous selection unavailable")
                        await conversation_service.select(
                            session.session_id,
                            session.worldline,
                            str(previous_selected["id"]),
                        )
                    except Exception as restore_exc:
                        # Swallowed on purpose: best-effort restore of the
                        # durable selection; the in-memory runtime is already
                        # restored and the client gets switch_error below.
                        logger.warning(
                            "[Conversation] could not restore previous selection "
                            "for session %s (%s)",
                            session.session_id,
                            type(restore_exc).__name__,
                        )
                    await send_queue.put((session.current_epoch, {
                        "type": "conversation.switch_error",
                        "request_id": request_id,
                        "code": "conversation_switch_failed",
                        "message": "会话切换失败，当前会话已保留。",
                    }))
                    continue
                subscribe_memory()
                await send_queue.put((session.current_epoch, {
                    "type": "conversation.switched",
                    "request_id": request_id,
                    "conversation_id": session.conversation_id,
                    "worldline": session.worldline,
                    "generation": session.current_epoch,
                    "emotion": session.last_assistant_emotion,
                    "reasoning_effort": _switch_reasoning_effort(session, data),
                }))
                continue

            if frame_type == "worldline.switch":
                request_id = str(data.get("request_id") or "").strip()
                target_worldline = str(data.get("target_worldline") or "").strip()
                requested_mode = str(data.get("conversation_mode") or "draft").strip()
                if target_worldline not in {"steins_gate", "beta"}:
                    await send_queue.put((session.current_epoch, {
                        "type": "worldline.switch_error",
                        "request_id": request_id,
                        "code": "invalid_worldline",
                        "message": "worldline.switch requires a valid target_worldline",
                    }))
                    continue
                if requested_mode not in {"draft", "history"}:
                    requested_mode = "draft"
                pipeline = session.active_segment_pipeline
                if pipeline is not None:
                    await pipeline.cancel(reason="superseded_generation")
                try:
                    await session_coordinator.switch(
                        session,
                        target_worldline,
                        conversation_mode=requested_mode,
                    )
                    await session_coordinator.acquire_lease(
                        session.session_id,
                        target_worldline,
                        websocket,
                    )
                except Exception as switch_exc:
                    # Broad on purpose: switch() restores its own snapshot on
                    # failure; any switch/lease error answers
                    # worldline.switch_error and never ends the reader.
                    logger.warning(
                        "[Worldline] switch failed for session %s (%s)",
                        session.session_id,
                        type(switch_exc).__name__,
                    )
                    await send_queue.put((session.current_epoch, {
                        "type": "worldline.switch_error",
                        "request_id": request_id,
                        "code": "worldline_switch_failed",
                        "message": "世界线切换失败，当前世界线已保留。",
                    }))
                    continue
                subscribe_memory()
                await send_queue.put((session.current_epoch, {
                    "type": "worldline.switched",
                    "request_id": request_id,
                    "worldline": session.worldline,
                    "conversation_mode": session.conversation_mode,
                    "conversation_id": session.conversation_id,
                    "generation": session.current_epoch,
                    "emotion": session.last_assistant_emotion,
                    "provider_id": session.provider_id,
                    "model": session.model,
                    "reasoning_effort": _switch_reasoning_effort(session, data),
                }))
                continue
                
            if frame_type == "config_update":
                if "api_key" in data:
                    # Credentials are write-only through the local provider API.
                    # Never retain secrets received in a long-lived WS frame.
                    pass
                    
                if "sovits_url" in data:
                    session.sovits_url = data["sovits_url"]
                
                from app.security.prompt import get_rendered_system_prompt, SYSTEM_PROMPT_BASE
                needs_reset = False
                raw_default_mode = data.get("default_identity_mode", data.get("identity_mode"))
                if raw_default_mode is not None:
                    from app.db import normalize_identity_mode as _norm_mode
                    try:
                        session.default_identity_mode = _norm_mode(str(raw_default_mode))
                    except ValueError:
                        session.default_identity_mode = "okabe"
                    if session.conversation_id is None:
                        session.identity_mode = session.default_identity_mode
                if "self_name" in data:
                    # Reserved/overlong names fail closed to "" (client shows the hint).
                    from app.services.prompt_compiler import sanitize_self_name
                    session.self_name = sanitize_self_name(data.get("self_name"))
                if "system_prompt" in data and _system_prompt_changes_persona(
                    session, data.get("system_prompt")
                ):
                    base_prompt = data["system_prompt"]
                    session.base_system_prompt = base_prompt
                    session.system_prompt = get_rendered_system_prompt(
                        base_prompt,
                        session.worldline,
                        session.client_type,
                        identity_mode=session.identity_mode,
                    )
                    needs_reset = True
                if "worldline" in data:
                    new_wl = data["worldline"]
                    if new_wl in ("steins_gate", "beta") and session.worldline != new_wl:
                        old_wl = session.worldline
                        await session_coordinator.release_lease(session.session_id, old_wl, websocket)
                        await session_coordinator.switch(session, new_wl)
                        base_prompt = session.base_system_prompt or SYSTEM_PROMPT_BASE
                        session.system_prompt = get_rendered_system_prompt(
                            base_prompt,
                            new_wl,
                            session.client_type,
                            identity_mode=session.identity_mode,
                        )
                        await session_coordinator.acquire_lease(session.session_id, new_wl, websocket)
                        needs_reset = False
                
                if needs_reset:
                    active = turn_queue.active()
                    if active is not None:
                        await turn_queue.cancel(active)
                    session.history = []
                    session._reset_emotion()
                    session.history_epoch += 1
                    session.current_epoch += 1
                    await cancel_inflight(session)
                    await send_queue.put((session.current_epoch, {
                        "type": "error",
                        "code": "turn_interrupted",
                        "recoverable": True,
                        "message": "人设更新中断了进行中的回复。请再发一次。",
                    }))
                    await send_queue.put((session.current_epoch, {"type": "status", "dsk": "idle", "state": "done"}))
                    
                if "temperature" in data:
                    try:
                        temp = float(data["temperature"])
                        session.temperature = max(0.0, min(1.2, temp))
                    except (ValueError, TypeError):
                        pass
                if "enable_tts" in data:
                    session.enable_tts = bool(data["enable_tts"])
                if "model" in data:
                    requested_model = str(data.get("model") or "").strip()
                    if requested_model:
                        row = model_catalog.public_model(
                            session.provider_id,
                            requested_model,
                        )
                        # Catalog-driven only: refuse unknown/unverified non-custom.
                        if row.get("callable"):
                            session.model = requested_model
                if "reasoning_effort" in data:
                    try:
                        current_provider = provider_registry.snapshot(
                            session.provider_id, session.model, allow_unavailable=True,
                        )
                    except KeyError:
                        current_provider = None
                    effective_effort = model_catalog.normalize_control(
                        session.provider_id,
                        session.model,
                        data.get("reasoning_effort"),
                        getattr(getattr(current_provider, "adapter", None), "base_url", None),
                    )
                    session._set_reasoning_effort(effective_effort)
                    # Echo the effective tier so clients can reconcile saved aliases.
                    await send_queue.put((session.current_epoch, {
                        "type": "config_applied",
                        "reasoning_effort": session.reasoning_effort,
                    }))
                subscribe_memory()
                continue
                
            elif frame_type == "interrupt-signal":
                active = turn_queue.active()
                if active is not None:
                    await turn_queue.cancel(active)
                else:
                    turn_queue.cancel_pending_start()
                await cancel_inflight(session)
                tts_manager.cancel_pending(session.tts_key)
                session.current_epoch += 1
                await send_queue.put((session.current_epoch, {
                    "type": "text_chunk",
                    "content": "[Interrupted by user]",
                    "emotion": "neutral",
                    "audio_degraded": True,
                    "degraded_reason": "interrupted"
                }))
                await send_queue.put((session.current_epoch, {
                    "type": "status",
                    "dsk": "idle",
                    "state": "done",
                    "tts": "idle"
                }))
                continue

            elif frame_type == "tts_debug":
                if "content" not in data or "emotion" not in data:
                    await send_queue.put((session.current_epoch, {"type": "error", "message": "tts_debug 需要 content 和 emotion 字段"}))
                    continue
                emotion = data.get("emotion", "neutral")
                content = data.get("content", "").strip()
                if not content:
                    continue
                allowed = get_session_allowed_emotions(session)
                if emotion not in allowed:
                    await send_queue.put((session.current_epoch, {"type": "error", "message": f"未知情绪: {emotion}"}))
                    continue
                if session.is_busy or turn_queue.active() is not None:
                    await send_queue.put((session.current_epoch, {"type": "error", "message": "系统正在处理中，请稍后再试"}))
                    continue
                session.is_busy = True
                session.active_task = asyncio.create_task(
                    run_tts_pipeline(session, content, emotion, send_queue, session.current_epoch)
                )
                session.active_task_connection_id = connection_id
                continue

            elif frame_type in ("chat", "chat.send"):
                if "message" in data:
                    await send_queue.put((session.current_epoch, {"type": "error", "message": "禁止使用已废弃的 'message' 字段"}))
                    continue
                if "content" not in data:
                    await send_queue.put((session.current_epoch, {"type": "error", "message": "聊天消息中缺失 'content' 字段"}))
                    continue
                    
                content = data.get("content", "").strip()
                if not content and not (frame_type == "chat.send" and data.get("attachment_ids")):
                    await send_queue.put((session.current_epoch, {"type": "error", "message": "发送的内容不能为空"}))
                    continue
                    
                if len(content) > MAX_USER_MESSAGE_LENGTH:
                    await send_queue.put((session.current_epoch, {
                        "type": "error",
                        "code": "message_too_long",
                        "recoverable": True,
                        "message": "消息太长了，请分几次发（上限 8000 字）。",
                    }))
                    continue
                if data.get("attachment_ids") or data.get("voice_preview_id"):
                    await send_queue.put((session.current_epoch, {
                        "type": "error",
                        "code": "not_open",
                        "recoverable": True,
                        "message": "附件和语音确认发送还没开放。",
                    }))
                    continue

                async with session_admission(session):
                    if turn_queue.owner != connection_id:
                        break
                    if session.erasure_pending:
                        await send_queue.put((session.current_epoch, {'type':'error', 'message':'正在清空会话，请稍后再试。'}))
                        continue
                    if session.is_busy or (session.protocol_version < 2 and turn_queue.has_work()):
                        await send_queue.put((session.current_epoch, {"type": "error", "message": "系统正在处理中，请稍后再试"}))
                        continue
                    wanted = data.get("conversation_id")
                    if wanted is not None and wanted != session.conversation_id:
                        await send_queue.put((session.current_epoch, {
                            "type": "error",
                            "code": "conversation_mismatch",
                            "recoverable": True,
                            "message": "这条消息属于另一个会话，没有发出。",
                        }))
                        continue
                    if session.conversation_id is None:
                        await _bind_turn_conversation(session)
                        target = (session.worldline, session.session_id, session.conversation_id)
                        async with conversation_admission(
                            *target,
                        ):
                            if (turn_queue.owner == connection_id
                                    and target == (session.worldline, session.session_id, session.conversation_id)):
                                turn_queue.enqueue(connection_id, content, send_queue)
                    else:
                        turn_queue.enqueue(connection_id, content, send_queue)
                
            else:
                await send_queue.put((session.current_epoch, {"type": "error", "message": f"Unknown frame type: {frame_type}"}))
                
    except Exception as e:
        # Broad on purpose: connection boundary; the finally below must still
        # cancel tasks and release the lease.
        print(f"[Reader Exception] Session {session_id}: ({type(e).__name__})")
        try:
            await send_queue.put((session.current_epoch, {"type": "error", "message": "Server error"}))
        except Exception as notify_exc:
            # Swallowed on purpose: the connection is already failing; not
            # being able to queue the last error frame must not skip cleanup.
            logger.warning(
                "[Reader] could not queue error frame for session %s (%s)",
                session_id,
                type(notify_exc).__name__,
            )
    finally:
        async def disconnect():
            tasks = {writer_task}
            writer_task.cancel()
            try:
                if memory_unsubscribe is not None:
                    memory_unsubscribe()
                await turn_queue.disconnect(connection_id)
            finally:
                if session.active_task and session.active_task_connection_id == connection_id:
                    if not session.active_task.done():
                        session.active_task.cancel()
                    tasks.add(session.active_task)
                try:
                    await asyncio.wait(tasks)
                finally:
                    if session.active_task_connection_id == connection_id:
                        session.is_busy = False
                    await session_coordinator.release_lease(session.session_id, session.worldline, websocket)

        # Finish cleanup before propagating cancellation of the connection.
        cleanup = asyncio.create_task(disconnect())
        try:
            await asyncio.shield(cleanup)
        finally:
            with CancelScope(shield=True):
                await cleanup
