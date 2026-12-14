"""The chat foreground of a session: one immutable value, changed only by commits.

Every change goes through a commit task owned by the session's
``ForegroundManager``: it takes the session's ``commit_lock`` within a time
budget, re-checks its preconditions, writes the durable selection and
``session_worldlines`` in one control-database transaction when the change
needs it, and then swaps the value synchronously. A requester that is cancelled
only stops waiting; the commit task still finishes and releases the lock.

Each chat connection has a binding: the value it last confirmed to its client.
A binding is valid while it names the current generation, worldline, mode and
conversation, and the connection is still the owner. Implicit requests (a send
without a conversation id, a persona reset) need a valid binding that is not
suspended; a switch failure suspends it until the connection's next
confirmation.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import chain, repeat

from app.db import DEFAULT_TIMEOUT_SECONDS, get_db, normalize_identity_mode, normalize_worldline
from app.services.conversation_slots import commit_lock, registry
from app.services.conversations import ConversationNotFound, conversation_service

logger = logging.getLogger(__name__)

COMMIT_BUDGET_SECONDS = 3.0
RUNTIME_LOCK_SECONDS = 5.0
_REALIGN_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
_REALIGN_MAX_DELAY = 30.0
_SEALED_REPORT_SECONDS = 60.0


class Counters:
    """Process-wide foreground counts for the diagnostics bundle."""

    def __init__(self) -> None:
        self.send_rejections: Counter[str] = Counter()
        self.unaligned = 0

    def report(self) -> dict:
        return {
            "send_rejections": dict(self.send_rejections),
            "unaligned": self.unaligned,
            "sealed_over_minute": registry.sealed_longer_than(_SEALED_REPORT_SECONDS),
        }


counters = Counters()


@dataclass(frozen=True)
class Foreground:
    generation: int = 0
    owner: str | None = None
    worldline: str = "steins_gate"
    mode: str = "draft"
    conversation_id: str | None = None
    identity_mode: str = "okabe"
    reasoning_effort: str | None = None
    draft_provider_id: str | None = None
    draft_model: str | None = None

    @property
    def target(self) -> tuple[str, str, str | None]:
        return self.worldline, self.mode, self.conversation_id


@dataclass
class Binding:
    worldline: str
    mode: str
    conversation_id: str | None
    generation: int
    suspended: bool = False

    @classmethod
    def of(cls, foreground: Foreground) -> Binding:
        return cls(foreground.worldline, foreground.mode, foreground.conversation_id, foreground.generation)


class CommitFailed(Exception):
    """A definite failure: nothing was changed."""


Check = Callable[[Foreground, float], Awaitable[None]]
Change = Callable[[Foreground], Foreground]


class ForegroundManager:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self.current = Foreground()
        self.bindings: dict[str, Binding] = {}
        self.aligned = True
        self.seeded = False
        self._tasks: set[asyncio.Task] = set()

    # --- bindings ------------------------------------------------------------

    def binding(self, connection_id: str) -> Binding | None:
        """The connection's binding while it still names the current value."""
        binding = self.bindings.get(connection_id)
        current = self.current
        if (
            binding is None
            or current.owner != connection_id
            or binding.generation != current.generation
            or (binding.worldline, binding.mode, binding.conversation_id) != current.target
        ):
            return None
        return binding

    def implicit(self, connection_id: str) -> Binding | None:
        binding = self.binding(connection_id)
        return None if binding is None or binding.suspended else binding

    def suspend(self, connection_id: str) -> None:
        """Called in the same step that queues a switch failure for this connection."""
        binding = self.bindings.get(connection_id)
        if binding is not None:
            binding.suspended = True

    def forget(self, connection_id: str) -> None:
        self.bindings.pop(connection_id, None)

    # --- commits -------------------------------------------------------------

    async def commit(
        self,
        change: Change,
        *,
        check: Check | None = None,
        persist: bool = False,
        bind: str | None = None,
        applied: Callable[[Foreground, Foreground], None] | None = None,
        budget: float | None = COMMIT_BUDGET_SECONDS,
    ) -> Foreground:
        """Run one commit in its own task and wait for its outcome.

        ``change`` builds the candidate from the current value and raises
        ``CommitFailed`` to refuse it; ``check`` re-reads what the candidate
        depends on. With ``budget=None`` the commit only waits for the lock:
        memory-only changes such as a release never fail.
        """
        task = asyncio.get_running_loop().create_task(
            self._commit(change, check, persist, bind, applied, budget),
            name=f"foreground-commit:{self.session_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        # A caller cancelled while it waited never reads the outcome.
        if not task.cancelled():
            task.exception()

    async def _commit(self, change, check, persist, bind, applied, budget) -> Foreground:
        loop = asyncio.get_running_loop()
        deadline = None if budget is None else loop.time() + budget
        lock = commit_lock(self.session_id)
        try:
            if deadline is None:
                await lock.acquire()
            else:
                await asyncio.wait_for(lock.acquire(), max(0.0, deadline - loop.time()))
        except TimeoutError:
            raise CommitFailed("the commit lock is busy") from None
        try:
            if persist and not self.aligned:
                raise CommitFailed("the foreground is being realigned")
            if persist and not self.seeded:
                await self._seed(deadline if deadline is not None else loop.time() + COMMIT_BUDGET_SECONDS)
            old = self.current
            if check is not None:
                await check(old, deadline if deadline is not None else loop.time() + COMMIT_BUDGET_SECONDS)
            if self.current is not old:
                raise CommitFailed("the foreground changed during the check")
            new = change(old)
            if new is old:
                return old
            if persist:
                await self._persist(old, new, deadline if deadline is not None else loop.time() + COMMIT_BUDGET_SECONDS)
            self.current = new
            if bind is not None:
                self.bindings[bind] = Binding.of(new)
            if applied is not None:
                applied(old, new)
            return new
        finally:
            lock.release()

    async def _seed(self, deadline: float) -> None:
        """Continue the generation from the stored revision, so ``messages.revision`` stays monotonic."""
        remaining = deadline - asyncio.get_running_loop().time()
        stored = None
        if remaining > 0:
            try:
                stored = await asyncio.wait_for(_read_foreground(self.session_id, timeout=remaining), remaining)
            except TimeoutError:
                pass
        if stored is None:
            raise CommitFailed("could not read the stored foreground")
        self.current = replace(self.current, generation=max(self.current.generation, stored[2]))
        self.seeded = True

    async def _persist(self, old: Foreground, new: Foreground, deadline: float) -> None:
        loop = asyncio.get_running_loop()
        remaining_ms = int((deadline - loop.time()) * 1000)
        if remaining_ms <= 0:
            raise CommitFailed("the commit budget ran out")
        try:
            db = await asyncio.wait_for(
                get_db("steins_gate", "control", timeout=remaining_ms / 1000), remaining_ms / 1000,
            )
        except Exception as exc:
            raise CommitFailed("could not open the control database") from exc
        try:
            try:
                await db.execute(f"PRAGMA busy_timeout={max(1, int((deadline - loop.time()) * 1000))}")
                await db.execute("BEGIN IMMEDIATE")
                await _write_foreground(db, self.session_id, new)
                if loop.time() > deadline:
                    raise TimeoutError("the commit budget ran out")
            except Exception as exc:
                try:
                    await db.rollback()
                except Exception as rollback_exc:
                    logger.warning("[Foreground] rollback failed (%s)", type(rollback_exc).__name__)
                raise CommitFailed("the control write failed") from exc
            try:
                await db.commit()
            except Exception as exc:
                logger.warning("[Foreground] commit outcome unknown (%s)", type(exc).__name__)
                stored = await _read_foreground(self.session_id)
                if stored is not None and _matches(stored, new):
                    return
                if stored is not None:
                    raise CommitFailed("the control commit did not land") from exc
                self._unalign(old, new)
                raise CommitFailed("the control commit outcome is unknown") from exc
        finally:
            await db.close()

    def _unalign(self, old: Foreground, new: Foreground) -> None:
        self.aligned = False
        counters.unaligned += 1
        task = asyncio.get_running_loop().create_task(
            self._realign(old, new), name=f"foreground-realign:{self.session_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _realign(self, old: Foreground, candidate: Foreground) -> None:
        """Settle an unknown commit: the stored revision says whether ``candidate`` or ``old`` is in front."""
        for delay in chain(_REALIGN_DELAYS, repeat(_REALIGN_MAX_DELAY)):
            await asyncio.sleep(delay)
            stored = await _read_foreground(self.session_id)
            if stored is None:
                continue
            try:
                target = await self._usable(candidate if _matches(stored, candidate) else old)
            except Exception as exc:
                logger.warning("[Foreground] could not check the realigned target (%s)", type(exc).__name__)
                continue
            async with commit_lock(self.session_id):
                current = self.current
                self.current = replace(target, owner=current.owner,
                                       generation=max(current.generation, stored[2]) + 1)
                self.aligned = True
            return

    async def _usable(self, target: Foreground) -> Foreground:
        """``target`` with its conversation's identity, or its line's draft once that conversation is gone."""
        if target.mode != "history" or not target.conversation_id:
            return target
        if not registry.sealed(target.worldline, self.session_id, target.conversation_id):
            try:
                record = await conversation_service.require_owned(
                    target.conversation_id, self.session_id, target.worldline,
                )
            except ConversationNotFound:
                pass
            else:
                return replace(target, identity_mode=normalize_identity_mode(record.get("identity_mode")))
        return replace(target, mode="draft", conversation_id=None)

    # --- entry points that never fail ----------------------------------------

    async def release(self, connection_id: str) -> None:
        """A disconnected owner leaves the foreground without an owner."""

        def change(old: Foreground) -> Foreground:
            if old.owner != connection_id:
                return old
            return replace(old, owner=None, generation=old.generation + 1)

        self.forget(connection_id)
        await self.commit(change, budget=None)

    async def shutdown(self) -> None:
        await self.commit(lambda old: replace(old, owner=None, generation=old.generation + 1), budget=None)

    async def conversation_removed(self, worldline: str, conversation_id: str, *,
                                   provider_id: str | None, model: str | None,
                                   identity_mode: str) -> bool:
        """A deleted conversation in front turns the foreground into a draft on its line."""
        wl = normalize_worldline(worldline)

        def change(old: Foreground) -> Foreground:
            if (old.worldline, old.mode, old.conversation_id) != (wl, "history", conversation_id):
                return old
            return replace(old, generation=old.generation + 1, mode="draft", conversation_id=None,
                           identity_mode=identity_mode, draft_provider_id=provider_id, draft_model=model)

        before = self.current
        return (await self.commit(change, budget=None)) is not before


async def _write_foreground(db, session_id: str, new: Foreground) -> None:
    now = datetime.now(timezone.utc).isoformat()
    if new.mode == "history" and new.conversation_id:
        await db.execute(
            """INSERT INTO session_conversation_selections(session_id,worldline,conversation_id,updated_at_utc)
               VALUES(?,?,?,?)
               ON CONFLICT(session_id,worldline) DO UPDATE SET
                   conversation_id=excluded.conversation_id, updated_at_utc=excluded.updated_at_utc""",
            (session_id, new.worldline, new.conversation_id, now),
        )
    await db.execute(
        """INSERT INTO session_worldlines(session_id,worldline,revision,updated_at_utc) VALUES(?,?,?,?)
           ON CONFLICT(session_id) DO UPDATE SET worldline=excluded.worldline,
               revision=excluded.revision, updated_at_utc=excluded.updated_at_utc""",
        (session_id, new.worldline, new.generation, now),
    )


async def stored_foreground(session_id: str) -> tuple[str, int]:
    """The stored worldline and revision, for a session whose manager has not committed yet."""
    stored = await _read_foreground(session_id)
    if stored is None:
        raise RuntimeError("could not read the stored foreground")
    return stored[0], stored[2]


async def _read_foreground(
    session_id: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str, str | None, int] | None:
    """The stored worldline, its selection and revision, read on a fresh connection."""
    try:
        db = await get_db("steins_gate", "control", timeout=timeout)
        try:
            row = await (await db.execute(
                "SELECT worldline, revision FROM session_worldlines WHERE session_id=?", (session_id,),
            )).fetchone()
            if row is None:
                return "steins_gate", None, 0
            selected = await (await db.execute(
                """SELECT conversation_id FROM session_conversation_selections
                   WHERE session_id=? AND worldline=?""",
                (session_id, row["worldline"]),
            )).fetchone()
        finally:
            await db.close()
    except Exception as exc:
        logger.warning("[Foreground] could not read the stored foreground (%s)", type(exc).__name__)
        return None
    return row["worldline"], (selected["conversation_id"] or None) if selected else None, int(row["revision"])


def _matches(stored: tuple[str, str | None, int], new: Foreground) -> bool:
    worldline, conversation_id, revision = stored
    if (worldline, revision) != (new.worldline, new.generation):
        return False
    return new.mode != "history" or conversation_id == new.conversation_id

