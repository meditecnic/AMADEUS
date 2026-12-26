import asyncio

from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState


def _log_background_task_failure(task: asyncio.Task) -> None:
    """Done callback: a fire-and-forget task must never fail silently.

    Retrieving the exception here also replaces asyncio's late "Task exception
    was never retrieved" message. Only the task name and exception type are
    logged: exception text may echo provider payloads or chat content.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "[Background] task %s failed (%s); chat continues",
            task.get_name(),
            type(exc).__name__,
        )


def _schedule_background_task(session: SessionState, coroutine, *, droppable: bool = False) -> asyncio.Task:
    """Run turn follow-up work in the background without losing it.

    The event loop keeps only weak references to tasks, so the session holds a
    strong reference until the task finishes; failures are logged once. While a
    ``droppable`` task runs, the person can still take lines back: that ends it.
    """
    label = getattr(coroutine, "__qualname__", None) or type(coroutine).__name__
    task = asyncio.create_task(coroutine, name=f"chat-bg:{label}")
    session.background_tasks.add(task)
    task.add_done_callback(session.background_tasks.discard)
    task.add_done_callback(_log_background_task_failure)
    entry = session.slot_entry
    if entry is not None:
        entry.add_child(task, droppable=droppable)
    return task
