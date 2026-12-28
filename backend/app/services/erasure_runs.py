"""Runs one erasure of a conversation: seal it, wait for its turns, erase, settle."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from app import models
from app.db import normalize_identity_mode
from app.services.chat_sessions import sessions
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import (
    ErasurePending,
    ErasureProgress,
    history_erasure_cursor,
    replace_reply,
    seal_reason,
    settle_conversation,
    settle_request,
    spawn_settle,
)
from app.services.conversation_slots import commit_lock, registry
from app.services.conversations import ConversationRecord, conversation_service

logger = logging.getLogger(__name__)


class ErasureRefused(Exception):
    """The conversation is busy, or an earlier erasure of it has not finished."""


_ERASURE_WAIT_SECONDS = 10.0
_erasures: set[asyncio.Task] = set()


async def _settle_foreground(conversation_id: str, session_id: str, worldline: str, *,
                             deleted: ConversationRecord | None, neighbor: str | None) -> None:
    if deleted is None:
        epoch = await models.get_conversation_content_epoch(session_id, worldline, conversation_id)
        registry.set_content_epoch(worldline, session_id, conversation_id, epoch)
        return

    registry.slot(worldline, session_id, conversation_id).cache = None
    session = sessions.get(session_id)
    if session is not None:
        before = session.generation
        if await session.foreground.conversation_removed(
            worldline, conversation_id,
            provider_id=str(deleted.get("provider_id") or "deepseek"), model=deleted.get("model_id"),
            identity_mode=normalize_identity_mode(session.default_identity_mode),
        ):
            await session.turn_queue.hide_lost(before)
    conversation_service.repair_selection(session_id, worldline, conversation_id, neighbor or "")


async def _wait_for_ended_turns(slot) -> None:
    """Let the turns that are over finish writing. One that is not over refuses, now or as soon as it shows up."""
    try:
        async with asyncio.timeout(_ERASURE_WAIT_SECONDS):
            while slot.in_use:
                if any(entry.in_use and not entry.ended for entry in slot.turns):
                    raise ErasureRefused("conversation_busy")
                await asyncio.wait(set().union(*(entry.unfinished for entry in slot.turns)),
                                   return_when=asyncio.FIRST_COMPLETED)
    except TimeoutError:
        raise ErasureRefused("conversation_busy") from None


async def erase(conversation_id: str, session_id: str, worldline: str, work, *,
                 deleting: bool = False, require_idle: bool = False):
    slot = registry.slot(worldline, session_id, conversation_id)
    checking = f"checking:{uuid4()}"
    if require_idle:
        await _wait_for_ended_turns(slot)
    try:
        async with conversation_admission(worldline, session_id, conversation_id):
            record = await conversation_service.require_owned(conversation_id, session_id, worldline)
            if slot.sealed:
                raise ErasureRefused("conversation_erasure_pending")
            if require_idle and slot.in_use:
                raise ErasureRefused("conversation_busy")
            async with commit_lock(session_id):
                slot.seals.add(checking)
            neighbor = None
            if deleting:
                selected = await conversation_service.read_selected(session_id, worldline)
                if selected is not None and selected["id"] == conversation_id:
                    neighbor = await conversation_service.neighbor(conversation_id, session_id, worldline)
            entries = list(slot.turns)
            for entry in entries:
                if entry.state is not None:
                    entry.state.erasure_pending = True
                if entry.task is None and entry.on_seal is not None:
                    entry.on_seal()
        for entry in entries:
            entry.cancel()
        if not await slot.wait_idle(_ERASURE_WAIT_SECONDS):
            raise ErasureRefused("conversation_busy")
    except BaseException:
        slot.seals.discard(checking)
        raise

    async def settled() -> None:
        await _settle_foreground(conversation_id, session_id, worldline,
                                 deleted=record if deleting else None, neighbor=neighbor)

    task = asyncio.create_task(_store_and_erase(slot, checking, record, work, settled),
                               name="conversation-erasure")
    _erasures.add(task)
    task.add_done_callback(_erasure_done)
    return await asyncio.shield(task)


def erasures_running() -> bool:
    return any(not task.done() for task in _erasures)


def _erasure_done(task: asyncio.Task) -> None:
    _erasures.discard(task)
    if not task.cancelled():
        task.exception()


@dataclass
class ErasurePhase:
    name: Literal["checking", "may_be_stored", "stored"] = "checking"
    request: dict | None = None
    erased: bool = False

    def owns(self, request: dict) -> bool:
        return self.request is not None and request["request_id"] == self.request["request_id"]


async def _store_and_erase(slot, checking: str, record: Mapping[str, object], work, settled, *, replacement=None):
    worldline, session_id, conversation_id = slot.key
    phase = ErasurePhase()

    def attempting(request: dict) -> None:
        phase.name, phase.request = "may_be_stored", request

    def not_stored() -> None:
        if replacement and replacement.settling:
            replacement.settling = False
            replacement.reason = "failed"
            replacement.end()
        phase.name, phase.request = "checking", None

    def recorded(request: dict) -> None:
        phase.name, phase.request = "stored", request
        slot.seals.add(seal_reason(request))
        slot.seals.discard(checking)

    def erased(request: dict) -> None:
        if phase.erased or not phase.owns(request):
            return
        phase.erased = True
        slot.cache = None
        slot.erasures += 1
        slot.last_reply = None

    def finish_later(request: dict) -> None:
        if replacement:
            replacement.settling = True
        if phase.name != "stored":
            recorded(request)
        spawn_settle(settle_request(worldline, session_id, conversation_id, request["request_id"], settled, progress))

    progress = ErasureProgress(attempting, not_stored, recorded, erased)
    async with conversation_admission(worldline, session_id, conversation_id):
        try:
            result = await work(record, progress)
        except ErasurePending as pending:
            if phase.owns(pending.args[0]):
                finish_later(pending.args[0])
            else:
                slot.seals.discard(checking)
                spawn_settle(settle_conversation(worldline, session_id, conversation_id))
            raise ErasureRefused("conversation_erasure_pending") from None
        except Exception as exc:
            if phase.request is None:
                slot.seals.discard(checking)
                raise
            logger.warning("[Erasure] outcome unknown (%s); finishing in the background", type(exc).__name__)
            finish_later(phase.request)
            raise ErasureRefused("conversation_erasure_pending") from None
        except BaseException:
            if phase.request is None:
                slot.seals.discard(checking)
            else:
                finish_later(phase.request)
            raise
        try:
            await settled()
        except Exception as exc:
            logger.warning("[Erasure] could not settle after erasing (%s); retrying in the background",
                           type(exc).__name__)
            if phase.name == "stored" and phase.request is not None:
                finish_later(phase.request)
            else:
                slot.seals.discard(checking)
            return result
        slot.seals.discard(checking)
        if phase.name == "stored" and phase.request is not None:
            slot.seals.discard(seal_reason(phase.request))
    return result


async def commit_replacement(turn, handed_over, report_saved):
    session = turn.session
    worldline, session_id, conversation_id = turn.turn_worldline, session.session_id, turn.conversation_id
    key = (worldline, session_id, conversation_id)
    slot = registry.slot(*key)
    checking = f"checking:{uuid4()}"
    async with conversation_admission(*key):
        if (slot.sealed or session.erasure_pending or await history_erasure_cursor(*key) != turn.expected_erasure
                or await models.get_conversation_content_epoch(session_id, worldline, conversation_id) != session.content_epoch):
            return
        async with commit_lock(session.session_id):
            slot.seals.add(checking)

    async def work(_record, progress):
        return await replace_reply(turn, handed_over, progress)

    async def settled():
        await _settle_foreground(conversation_id, session_id, worldline, deleted=None, neighbor=None)
        rows = await models.get_recent_messages(session.session_id, 1, session.worldline, turn.conversation_id)
        turn.assistant_message_id = rows[0]["id"]
        turn.expected_erasure = await history_erasure_cursor(*key)
        session.slot_entry.replied = True
        await turn.sync_diary_windows(turn.turn_identity_mode)
        await report_saved()

    task = asyncio.create_task(_store_and_erase(slot, checking, {}, work, settled, replacement=session.turn))
    _erasures.add(task)
    task.add_done_callback(_erasure_done)
    try:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()
    except ErasureRefused:
        if not session.turn.settling:
            raise
