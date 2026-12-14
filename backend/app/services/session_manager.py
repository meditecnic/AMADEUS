"""Session actors, connection leases and active cancellation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Iterable

from app.db import normalize_worldline

logger = logging.getLogger(__name__)


async def cancel_inflight(session: Any) -> int:
    cancelled = 0
    task = getattr(session, "active_task", None)
    if task is not None and not task.done():
        task.cancel()
        cancelled += 1
        await asyncio.gather(task, return_exceptions=True)
    current_task = getattr(session, "active_task", None)
    if current_task is not None and current_task is not task:
        return cancelled
    streams = list(getattr(session, "active_streams", set()))
    for stream in streams:
        closer = getattr(stream, "aclose", None)
        if closer:
            try:
                await closer()
            except Exception as exc:
                # Swallowed on purpose: provider/TTS stream cleanup can raise
                # any type (already running, transport errors); cancellation
                # must still clear the session's busy state below.
                logger.warning(
                    "[Session] closing an in-flight stream failed (%s)",
                    type(exc).__name__,
                )
    getattr(session, "active_streams", set()).clear()
    session.active_task = None
    session.active_task_connection_id = None
    session.is_busy = False
    return cancelled


def set_turn_injected_fact_ids(session: Any, fact_ids: Iterable[str]) -> tuple[str, ...]:
    """v11 (dispatch 55 E): stable fact_ids injected into this turn's prompt.

    Turn-scoped and in-memory only; prompt compilation resets it every turn
    before selecting facts. recall_memory excludes these ids and lookup
    notices switch wording when it is non-empty.
    """
    ids = tuple(dict.fromkeys(str(item) for item in (fact_ids or ()) if str(item or "")))
    try:
        session.turn_injected_fact_ids = ids
    except AttributeError:  # slotted/frozen test doubles
        pass
    return ids


def turn_injected_fact_ids(session: Any) -> tuple[str, ...]:
    return tuple(str(item) for item in (getattr(session, "turn_injected_fact_ids", ()) or ()))


async def clear_working_summaries(
    session_id: str, worldline: str, identity_mode: str | None = None,
) -> None:
    from app import models
    from app.services.conversation_slots import registry

    wl = normalize_worldline(worldline)
    epochs = await models.invalidate_memory_summaries(session_id, wl, identity_mode)
    for conversation_id, epoch in epochs.items():
        registry.set_content_epoch(wl, session_id, conversation_id, epoch)


class SessionCoordinator:
    def __init__(self):
        self._leases: dict[tuple[str, str, str], Any] = {}

    def claim(self, session_id: str, worldline: str, websocket: Any, kind: str = "chat") -> list[Any]:
        """Make ``websocket`` the lease holder in one synchronous step; returns the replaced connections."""
        replaced = []
        for key, connection in list(self._leases.items()):
            if key[:2] == (session_id, kind):
                self._leases.pop(key, None)
                if connection is not websocket:
                    replaced.append(connection)
        self._leases[(session_id, kind, normalize_worldline(worldline))] = websocket
        return replaced

    async def close_replaced(self, session_id: str, connections: Iterable[Any]) -> None:
        for old in connections:
            try:
                await old.close(code=4409, reason="session connection replaced")
            except TypeError:  # compatibility with simple test doubles
                await old.close(code=4409)
            except Exception as exc:
                # Swallowed on purpose: the replaced socket may already be
                # closing or gone (RuntimeError/OSError/disconnect types vary by
                # server); the new connection's lease is granted regardless.
                logger.warning(
                    "[Session] closing replaced connection for session %s failed (%s)",
                    session_id,
                    type(exc).__name__,
                )

    async def acquire_lease(self, session_id: str, worldline: str, websocket: Any, kind: str = "chat") -> None:
        await self.close_replaced(session_id, self.claim(session_id, worldline, websocket, kind))

    def holds_lease(self, session_id: str, worldline: str, websocket: Any, kind: str = "chat") -> bool:
        return self._leases.get((session_id, kind, normalize_worldline(worldline))) is websocket

    def release_lease(self, session_id: str, websocket: Any, kind: str = "chat") -> None:
        for key, connection in list(self._leases.items()):
            if key[:2] == (session_id, kind) and connection is websocket:
                self._leases.pop(key, None)


session_coordinator = SessionCoordinator()
