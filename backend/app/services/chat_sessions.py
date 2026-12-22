"""Every open chat session, and how they are wound down."""

import asyncio
import logging

from app.services.conversation_slots import registry
from app.services.turn_pipeline.background_tasks import _log_background_task_failure
from app.services.turn_pipeline.session_state import ChatSession

logger = logging.getLogger(__name__)

sessions: dict[str, ChatSession] = {}


def chat_session(session_id: str) -> ChatSession:
    session = sessions.get(session_id)
    if session is None:
        session = sessions[session_id] = ChatSession(session_id)
    return session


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
        for turn in session.turn_queue.turns():
            if turn.state is None:
                continue
            for stream in turn.state.active_streams:
                closing.add(asyncio.create_task(close_stream(stream)))
            turn.state.active_streams.clear()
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
    return registry.active_tasks()


def has_chat_work() -> bool:
    return registry.has_work()
