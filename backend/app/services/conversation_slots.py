from __future__ import annotations

import asyncio
import copy
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol
from weakref import WeakValueDictionary

from app.db import normalize_worldline

if TYPE_CHECKING:
    from app.services.prompt_compiler import OpeningPage
    from app.services.reply_cut import LastReply

CACHE_LIMIT = 64

_commit_locks: WeakValueDictionary = WeakValueDictionary()


def commit_lock(session_id: str) -> asyncio.Lock:
    return _commit_locks.setdefault(session_id, asyncio.Lock())


@dataclass
class ContentCache:
    content_epoch: int
    history: list[dict]
    memory_summary: str
    compressing: bool = False
    compression_failures: int = 0
    compression_skip_turns: int = 0
    compression_credential: str | None = None
    tail_id: int = 0
    no_emo_tags: int = 0
    fallback_emotion: str | None = None
    # The memories the prompt of this conversation opened with today.
    opening_page: OpeningPage | None = None

    def __post_init__(self) -> None:
        self.tail_id = max(self.tail_id, _last_id(self.history))

    def append(self, rows: list[dict]) -> None:
        self.history.extend(rows)
        self.tail_id = max(self.tail_id, _last_id(rows))


def _last_id(rows: list[dict]) -> int:
    return max((int(row["id"]) for row in rows if row.get("id")), default=0)


class _ErasableState(Protocol):
    erasure_pending: bool


@dataclass(eq=False)
class SlotEntry:
    slot: ConversationSlot
    kind: str
    connection_id: str | None
    task: asyncio.Task | None = None
    state: _ErasableState | None = None
    children: set = field(default_factory=set)
    # Those of them that may be thrown away to change the conversation.
    droppable: set = field(default_factory=set)
    on_seal: Callable[[], object] | None = None
    released: bool = False
    replied: bool = False
    # The client has been told that the turn is over. What it still writes follows from the stored reply.
    ended: bool = False

    @property
    def occupying(self) -> bool:
        return not self.replied and (self.task is None or not self.task.done())

    def attach(self, task: asyncio.Task) -> None:
        self.task = task
        task.add_done_callback(self._settle)

    @property
    def unfinished(self) -> set[asyncio.Task]:
        """What has to be over before the lines of this turn may change."""
        return {task for task in (self.task, *(self.children - self.droppable)) if task is not None and not task.done()}

    @property
    def in_use(self) -> bool:
        return self.task is None or bool(self.unfinished)

    def add_child(self, task: asyncio.Task, *, droppable: bool = False) -> None:
        if self.released or task.done():
            return
        self.children.add(task)
        if droppable:
            self.droppable.add(task)
        task.add_done_callback(self._child_done)

    def _child_done(self, task: asyncio.Task) -> None:
        self.children.discard(task)
        self.droppable.discard(task)
        self._settle()

    def _settle(self, _task: asyncio.Task | None = None) -> None:
        if self.task is not None and self.task.done() and all(child.done() for child in self.children):
            self.release()

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        self.slot.turns.discard(self)
        self.slot.wake()

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
        for child in list(self.children):
            child.cancel()


class Seals(set):
    def __init__(self) -> None:
        super().__init__()
        self.since: dict[str, float] = {}

    def add(self, reason: str) -> None:
        self.since.setdefault(reason, time.monotonic())
        super().add(reason)

    def discard(self, reason: str) -> None:
        self.since.pop(reason, None)
        super().discard(reason)


@dataclass(eq=False)
class ConversationSlot:
    key: tuple[str, str, str]
    seals: Seals = field(default_factory=Seals)
    content_epoch: int | None = None
    erasures: int = 0
    turns: set[SlotEntry] = field(default_factory=set)
    cache: ContentCache | None = None
    # The newest reply, sentence by sentence: the person may still break into it after it is stored.
    last_reply: LastReply | None = None
    _idle: asyncio.Event | None = None

    @property
    def sealed(self) -> bool:
        return bool(self.seals)

    def busy(self, *, kind: str | None = None) -> bool:
        return any(entry.occupying and kind in (None, entry.kind) for entry in self.turns)

    @property
    def in_use(self) -> bool:
        return any(entry.in_use for entry in self.turns)

    def wake(self) -> None:
        if not self.turns and self._idle is not None:
            self._idle.set()

    async def wait_idle(self, timeout: float) -> bool:
        if not self.turns:
            return True
        if self._idle is None or self._idle.is_set():
            self._idle = asyncio.Event()
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except TimeoutError:
            return not self.turns
        return True


class SlotRegistry:
    def __init__(self) -> None:
        self._slots: dict[tuple[str, str, str], ConversationSlot] = {}
        self._cached: OrderedDict[tuple[str, str, str], None] = OrderedDict()

    @staticmethod
    def key(worldline: str, session_id: str, conversation_id: str) -> tuple[str, str, str]:
        return normalize_worldline(worldline), session_id, conversation_id

    def slot(self, worldline: str, session_id: str, conversation_id: str) -> ConversationSlot:
        key = self.key(worldline, session_id, conversation_id)
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = ConversationSlot(key)
        return slot

    def get(self, worldline: str, session_id: str, conversation_id: str | None) -> ConversationSlot | None:
        if not conversation_id:
            return None
        return self._slots.get(self.key(worldline, session_id, conversation_id))

    def sealed(self, worldline: str, session_id: str, conversation_id: str | None) -> bool:
        slot = self.get(worldline, session_id, conversation_id)
        return slot is not None and slot.sealed

    def deleting(self, worldline: str, session_id: str, conversation_id: str) -> bool:
        slot = self.get(worldline, session_id, conversation_id)
        return slot is not None and any(reason.startswith("erasure:delete:") for reason in slot.seals)

    def busy(self, worldline: str, session_id: str, conversation_id: str | None, *, kind: str | None = None) -> bool:
        slot = self.get(worldline, session_id, conversation_id)
        return slot is not None and slot.busy(kind=kind)

    def register(self, worldline: str, session_id: str, conversation_id: str, kind: str,
                 connection_id: str | None) -> SlotEntry:
        slot = self.slot(worldline, session_id, conversation_id)
        entry = SlotEntry(slot, kind, connection_id)
        slot.turns.add(entry)
        return entry

    def entries(self, session_id: str | None = None) -> list[SlotEntry]:
        return [entry for slot in self._slots.values()
                if session_id in (None, slot.key[1]) for entry in slot.turns]

    def has_work(self) -> bool:
        return any(slot.turns for slot in self._slots.values())

    def active_tasks(self) -> list[asyncio.Task]:
        tasks = []
        for entry in self.entries():
            if entry.task is not None and not entry.task.done():
                tasks.append(entry.task)
            tasks.extend(child for child in entry.children if not child.done())
        return tasks

    def erasures(self, worldline: str, session_id: str, conversation_id: str | None) -> int:
        slot = self.get(worldline, session_id, conversation_id)
        return 0 if slot is None else slot.erasures

    def set_content_epoch(self, worldline: str, session_id: str, conversation_id: str, epoch: int) -> None:
        slot = self.slot(worldline, session_id, conversation_id)
        if slot.content_epoch is None or epoch > slot.content_epoch:
            slot.content_epoch = epoch
            slot.last_reply = None
        if slot.cache is not None and slot.cache.content_epoch != epoch:
            slot.cache = None
            self._cached.pop(slot.key, None)

    def use_cache(self, slot: ConversationSlot, cache: ContentCache) -> None:
        slot.cache = cache
        self._cached.pop(slot.key, None)
        self._cached[slot.key] = None
        while len(self._cached) > CACHE_LIMIT:
            key, _ = self._cached.popitem(last=False)
            stale = self._slots.get(key)
            if stale is not None and not stale.turns and (stale.cache is None or not stale.cache.compressing):
                stale.cache = None
            elif stale is not None:
                self._cached[key] = None
                break

    def sealed_keys(self) -> list[tuple[str, str, str]]:
        return [key for key, slot in self._slots.items() if slot.sealed]

    def count_erasure_seals_older_than(self, seconds: float) -> int:
        cutoff = time.monotonic() - seconds
        return sum(
            1 for slot in self._slots.values()
            if any(reason.startswith("erasure:") and since < cutoff for reason, since in slot.seals.since.items())
        )

    def clear(self) -> None:
        self._slots.clear()
        self._cached.clear()


registry = SlotRegistry()


async def seal(worldline: str, session_id: str, conversation_id: str, reason: str) -> ConversationSlot:
    slot = registry.slot(worldline, session_id, conversation_id)
    async with commit_lock(session_id):
        slot.seals.add(reason)
    return slot


async def _refresh_cache(
    worldline: str, session_id: str, conversation_id: str
) -> tuple[ConversationSlot, ContentCache]:
    from app import models
    from app.services.history_window import stored

    epoch = await models.get_conversation_content_epoch(session_id, worldline, conversation_id)
    slot = registry.slot(worldline, session_id, conversation_id)
    cache = slot.cache
    if cache is None or cache.content_epoch != epoch:
        cache = ContentCache(epoch, *await stored(session_id, worldline, conversation_id))
    else:
        cache.append(await models.get_messages_after(
            session_id, worldline, conversation_id, cache.tail_id,
        ))
        cache.memory_summary, reach = await models.get_summary_and_reach(session_id, worldline, conversation_id)
        cache.history = [row for row in cache.history if (row.get("id") or reach + 1) > reach]
    registry.use_cache(slot, cache)
    slot.content_epoch = epoch
    return slot, cache


async def refresh_cache(worldline: str, session_id: str, conversation_id: str) -> ConversationSlot:
    slot, _ = await _refresh_cache(worldline, session_id, conversation_id)
    return slot


async def load_turn_state(state, worldline: str, conversation_id: str) -> None:
    _, cache = await _refresh_cache(worldline, state.session_id, conversation_id)
    state.history = copy.deepcopy(cache.history)
    state.memory_summary = cache.memory_summary
    state.content_epoch = cache.content_epoch
    state._sync_emotion_from_history()
    if cache.no_emo_tags:
        state.consecutive_no_emo_tags = cache.no_emo_tags
        state.last_assistant_emotion = cache.fallback_emotion or state.last_assistant_emotion


def keep_turn_emotion(slot: ConversationSlot, state) -> None:
    cache = slot.cache
    if cache is not None and cache.content_epoch == state.content_epoch:
        cache.no_emo_tags = state.consecutive_no_emo_tags
        cache.fallback_emotion = state.last_assistant_emotion


async def reset_window(worldline: str, session_id: str, conversation_id: str) -> None:
    _, cache = await _refresh_cache(worldline, session_id, conversation_id)
    cache.history = []
    cache.no_emo_tags = 0
    cache.fallback_emotion = None
