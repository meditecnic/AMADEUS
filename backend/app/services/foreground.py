from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import chain, repeat

from app.db import DEFAULT_DB_BUDGET_SECONDS, get_db, normalize_identity_mode, normalize_worldline
from app.services.conversation_slots import commit_lock, registry
from app.services.conversations import ConversationNotFound, conversation_service

logger = logging.getLogger(__name__)

COMMIT_BUDGET_SECONDS = 3.0
RUNTIME_LOCK_SECONDS = 5.0
_REALIGN_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
_REALIGN_MAX_DELAY = 30.0
_SEALED_REPORT_SECONDS = 60.0


class Counters:
    def __init__(self) -> None:
        self.send_rejections: Counter[str] = Counter()
        self.unaligned = 0

    def report(self) -> dict:
        return {
            "send_rejections": dict(self.send_rejections),
            "unaligned": self.unaligned,
            "sealed_over_minute": registry.count_erasure_seals_older_than(_SEALED_REPORT_SECONDS),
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

    def binding(self, connection_id: str) -> Binding | None:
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
        binding = self.bindings.get(connection_id)
        if binding is not None:
            binding.suspended = True

    def forget(self, connection_id: str) -> None:
        self.bindings.pop(connection_id, None)

    async def commit(
        self,
        change: Change,
        *,
        check: Check | None = None,
        persist: bool = False,
        bind: str | None = None,
        applied: Callable[[Foreground, Foreground], None] | None = None,
    ) -> Foreground:
        return await self._run(self._commit(change, check, persist, bind, applied, COMMIT_BUDGET_SECONDS))

    async def apply(self, change: Change) -> Foreground:
        return await self._run(self._commit(change, None, False, None, None, None))

    async def _run(self, commit) -> Foreground:
        task = asyncio.get_running_loop().create_task(commit, name=f"foreground-commit:{self.session_id}")
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        # A caller cancelled while it waited never reads the outcome.
        if not task.cancelled():
            task.exception()

    async def _commit(
        self,
        change: Change,
        check: Check | None,
        persist: bool,
        bind: str | None,
        applied: Callable[[Foreground, Foreground], None] | None,
        budget: float | None,
    ) -> Foreground:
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
                assert deadline is not None
                await self._seed(deadline)
            old = self.current
            if check is not None:
                assert deadline is not None
                await check(old, deadline)
            if self.current is not old:
                raise CommitFailed("the foreground changed during the check")
            new = change(old)
            if new is old:
                return old
            if persist:
                assert deadline is not None
                await self._persist(old, new, deadline)
            self.current = new
            if bind is not None:
                self.bindings[bind] = Binding.of(new)
            if applied is not None:
                applied(old, new)
            return new
        finally:
            lock.release()

    async def _seed(self, deadline: float) -> None:
        remaining = deadline - asyncio.get_running_loop().time()
        stored = None
        if remaining > 0:
            try:
                stored = await asyncio.wait_for(_read_foreground(self.session_id, budget=remaining), remaining)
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
                get_db("steins_gate", "control", budget=remaining_ms / 1000), remaining_ms / 1000,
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
            try:
                await db.close()
            except Exception as exc:
                logger.warning("[Foreground] closing the control database failed (%s)", type(exc).__name__)

    def _unalign(self, old: Foreground, new: Foreground) -> None:
        self.aligned = False
        counters.unaligned += 1
        task = asyncio.get_running_loop().create_task(
            self._realign(old, new), name=f"foreground-realign:{self.session_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _realign(self, old: Foreground, candidate: Foreground) -> None:
        for delay in chain(_REALIGN_DELAYS, repeat(_REALIGN_MAX_DELAY)):
            await asyncio.sleep(delay)
            stored = await _read_foreground(self.session_id)
            if stored is None:
                continue
            try:
                target = await self._live_target(candidate if _landed(stored, candidate) else old)
            except Exception as exc:
                logger.warning("[Foreground] could not check the realigned target (%s)", type(exc).__name__)
                continue
            async with commit_lock(self.session_id):
                current = self.current
                self.current = replace(target, owner=current.owner,
                                       generation=max(current.generation, stored[2]) + 1)
                self.aligned = True
            return

    async def _live_target(self, target: Foreground) -> Foreground:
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

    async def release(self, connection_id: str) -> None:
        def change(old: Foreground) -> Foreground:
            if old.owner != connection_id:
                return old
            return replace(old, owner=None, generation=old.generation + 1)

        self.forget(connection_id)
        await self.apply(change)

    async def shutdown(self) -> None:
        await self.apply(lambda old: replace(old, owner=None, generation=old.generation + 1))

    async def conversation_removed(self, worldline: str, conversation_id: str, *,
                                   provider_id: str | None, model: str | None,
                                   identity_mode: str) -> bool:
        wl = normalize_worldline(worldline)

        def change(old: Foreground) -> Foreground:
            if (old.worldline, old.mode, old.conversation_id) != (wl, "history", conversation_id):
                return old
            return replace(old, generation=old.generation + 1, mode="draft", conversation_id=None,
                           identity_mode=identity_mode, draft_provider_id=provider_id, draft_model=model)

        before = self.current
        return (await self.apply(change)) is not before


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
    stored = await _read_foreground(session_id)
    if stored is None:
        raise RuntimeError("could not read the stored foreground")
    return stored[0], stored[2]


async def _read_foreground(
    session_id: str, *, budget: float = DEFAULT_DB_BUDGET_SECONDS,
) -> tuple[str, str | None, int] | None:
    try:
        db = await get_db("steins_gate", "control", budget=budget)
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


def _landed(stored: tuple[str, str | None, int], new: Foreground) -> bool:
    worldline, _conversation_id, revision = stored
    return (worldline, revision) == (new.worldline, new.generation)


def _matches(stored: tuple[str, str | None, int], new: Foreground) -> bool:
    return _landed(stored, new) and (new.mode != "history" or stored[1] == new.conversation_id)

