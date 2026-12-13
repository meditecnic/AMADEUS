"""Session actors, connection leases and active cancellation."""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Iterable

from app.db import get_db, normalize_worldline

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
    from app.routers.chat_ws import sessions

    wl = normalize_worldline(worldline)
    epochs = await models.invalidate_memory_summaries(session_id, wl, identity_mode)
    session = sessions.get(session_id)
    if session is not None:
        async with session.lock:
            cid = getattr(session, 'conversation_id', None)
            if session.worldline == wl and cid in epochs:
                session.memory_summary = ''
                session.content_epoch = epochs[cid]


class SessionCoordinator:
    def __init__(self):
        self._leases: dict[tuple[str, str, str], Any] = {}
        self._lock = asyncio.Lock()

    async def acquire_lease(self, session_id: str, worldline: str, websocket: Any, kind: str = "chat") -> None:
        key = (session_id, kind, normalize_worldline(worldline))
        old_connections = []
        async with self._lock:
            for existing_key, connection in list(self._leases.items()):
                if existing_key[:2] == (session_id, kind):
                    self._leases.pop(existing_key, None)
                    if connection is not websocket:
                        old_connections.append(connection)
            self._leases[key] = websocket
        for old in old_connections:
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

    async def release_lease(self, session_id: str, worldline: str, websocket: Any, kind: str = "chat") -> None:
        key = (session_id, kind, normalize_worldline(worldline))
        async with self._lock:
            if self._leases.get(key) is websocket:
                self._leases.pop(key, None)

    async def get_current(self, session_id: str) -> tuple[str, int]:
        db = await get_db("steins_gate", "control")
        try:
            cur = await db.execute("SELECT worldline,revision FROM session_worldlines WHERE session_id=?", (session_id,))
            row = await cur.fetchone()
            return (row["worldline"], row["revision"]) if row else ("steins_gate", 0)
        finally:
            await db.close()

    async def persist_current(self, session_id: str, worldline: str, revision: int) -> None:
        db = await get_db("steins_gate", "control")
        try:
            await db.execute(
                """INSERT INTO session_worldlines(session_id,worldline,revision,updated_at_utc) VALUES(?,?,?,?)
                   ON CONFLICT(session_id) DO UPDATE SET worldline=excluded.worldline,revision=excluded.revision,updated_at_utc=excluded.updated_at_utc""",
                (session_id, normalize_worldline(worldline), revision, datetime.now(timezone.utc).isoformat()),
            )
            await db.commit()
        finally:
            await db.close()

    async def switch(
        self,
        session: Any,
        target_worldline: str,
        *,
        conversation_mode: str = "history",
    ) -> dict[str, object]:
        target = normalize_worldline(target_worldline)
        runtime_snapshot = {
            "worldline": session.worldline,
            "conversation_id": getattr(session, "conversation_id", None),
            "conversation_mode": getattr(session, "conversation_mode", "history"),
            "history": session.history,
            "memory_summary": getattr(session, "memory_summary", ""),
            "provider_id": getattr(session, "provider_id", "deepseek"),
            "model": getattr(session, "model", ""),
            "api_key": getattr(session, "api_key", ""),
            "identity_mode": getattr(session, "identity_mode", "okabe"),
            "last_assistant_emotion": getattr(session, "last_assistant_emotion", "neutral"),
            "consecutive_no_emo_tags": getattr(session, "consecutive_no_emo_tags", 0),
        }
        foreground = getattr(session, "foreground", None)
        async with foreground(target) if foreground is not None else nullcontext():
            turn_queue = getattr(session, "turn_queue", None)
            if turn_queue is not None:
                await turn_queue.hide_active()
            cancelled = await cancel_inflight(session)
            session.revision = max(getattr(session, "revision", 0), getattr(session, "current_epoch", 0)) + 1
            session.current_epoch = session.revision
            session.worldline = target
            session.history_epoch += 1
            session.history = []
            session.memory_summary = ""
            try:
                if conversation_mode == "draft":
                    await session.enter_draft()
                else:
                    await session.load_from_db()
                await self.persist_current(session.session_id, target, session.revision)
            except Exception:
                # Broad on purpose: restore the runtime snapshot for any failure,
                # then re-raise it unchanged to the caller.
                for attribute, value in runtime_snapshot.items():
                    setattr(session, attribute, value)
                try:
                    await self.persist_current(
                        session.session_id,
                        runtime_snapshot["worldline"],
                        session.revision,
                    )
                except Exception as exc:
                    # Swallowed on purpose: the original switch error is re-raised
                    # below and must not be masked by a failed rollback write.
                    logger.warning(
                        "[Session] worldline rollback persist failed for session %s (%s)",
                        session.session_id,
                        type(exc).__name__,
                    )
                raise
        return {"session_id": session.session_id, "worldline": target, "revision": session.revision, "cancelled_tasks": cancelled, "available": True}


session_coordinator = SessionCoordinator()
