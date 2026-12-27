from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple
from uuid import uuid4

from app.db import normalize_identity_mode
from app.services.credentials import credential_store
from app.services.reply_cut import ReplyCut, cut_stored
from app.services.reply_ending import ReplyEnding
from app.services.conversation_admission import conversation_admission
from app.services.conversation_slots import SlotEntry, keep_turn_emotion, load_turn_state, registry
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.session_manager import cancel_inflight
from app.services.soul_engine import soul_engine
from app.services.voice_previews import voice_previews

if TYPE_CHECKING:
    from app.services.conversations import ConversationRecord
    from app.services.provider_registry import ProviderSnapshot
    from app.services.turn_pipeline.session_state import ChatSession, SessionState

logger = logging.getLogger(__name__)
SERVER_ERROR = {"type": "error", "message": "Server error", "recoverable": True}
CONVERSATION_NOT_FOUND = {
    "type": "error",
    "message": "请求的会话不存在或不属于当前世界线。",
    "recoverable": True,
}
TURN_NOT_FOUND = {**CONVERSATION_NOT_FOUND, "code": "conversation_not_found"}
TURN_FAILED = {**SERVER_ERROR, "code": "turn_failed"}
SEND_FAILED = {**SERVER_ERROR, "code": "send_failed"}
SEND_NOT_FOUND = {**CONVERSATION_NOT_FOUND, "code": "send_conversation_not_found"}
SEND_ERASURE_PENDING = {
    "type": "error",
    "code": "send_erasure_pending",
    "recoverable": True,
    "message": "这个会话正在清除，请稍后再试。",
}
SEND_BUSY = {
    "type": "error",
    "code": "send_conversation_busy",
    "recoverable": True,
    "message": "这个会话正在语音回复，请稍后再发。",
}
SEND_INVALID_ATTACHMENTS = {
    "type": "error",
    "code": "send_invalid",
    "recoverable": True,
    "message": "附件无效或已发送，请重新添加后再试。",
}
TERMINAL_TYPES = frozenset({"turn.completed", "turn.history_saved", "turn.cancelled"})


class Box(NamedTuple):
    worldline: str
    identity_mode: str


@dataclass(frozen=True)
class Replacement:
    user_id: int
    reply_id: int
    content_epoch: int
    provider_id: str | None
    model_id: str | None
    attachments: tuple[str, ...]
    had_reply: bool = True


@dataclass(eq=False)
class ChatTurn:
    id: str
    owner: str
    worldline: str
    identity_mode: str
    conversation_id: str
    content: str
    outbox: asyncio.Queue
    queued: bool
    revision: int = 0
    reasoning_effort: str | None = None
    attachment_ids: tuple[str, ...] = ()
    state: SessionState | None = None
    provider: ProviderSnapshot | None = None
    task: asyncio.Task | None = None
    entry: SlotEntry | None = None
    erasure_mark: int | None = None
    queue: ChatTurnQueue | None = None
    visible_generation: int | None = None
    cancelled: bool = False
    # How far the person let this reply get before they stopped it or sent their next line.
    cut: ReplyCut | None = None
    # The reply this turn broke into.
    into: ReplyCut | None = None
    question_stored: bool = False
    voice_stopped: bool = False
    reported: bool = False
    ended: bool = False
    # Why the task would end unsent: stopped, withdrawn, erased or failed.
    reason: str = "stopped"
    # Why a second try at a reply brought none.
    failure: ReplyEnding | None = None
    ending: asyncio.Future | None = None
    held_end: dict | None = None
    confirmed_speech_emotion: tuple[str, float] | None = None
    replacement: Replacement | None = None
    settling: bool = False

    @property
    def box(self) -> Box:
        return Box(self.worldline, self.identity_mode)

    @property
    def hidden(self) -> bool:
        if self.visible_generation is None or self.queue is None:
            return True
        current = self.queue.view.current
        return current.generation != self.visible_generation or current.owner != self.owner

    @property
    def audible(self) -> bool:
        return (
            self.queue is not None and self.visible_generation is not None
            and self.queue.owner == self.owner and self.queue.view.worldline == self.worldline
            and not self.voice_stopped and not self.cancelled
        )

    def reaches(self, frame: dict) -> bool:
        """What she is saying goes on when its conversation is left; every other frame follows the screen."""
        if frame["type"] == "segment.audio":
            return self.audible
        return not self.hidden or (self.audible and frame["type"].startswith("segment."))

    async def put(self, message: tuple[int, dict]) -> bool:
        _, frame = message
        if self.replacement and frame["type"].startswith("segment."):
            return not self.hidden
        terminal = frame["type"] in TERMINAL_TYPES
        if terminal and (self.ended or self.ending is not None or frame["type"] == "turn.cancelled"):
            return False
        if getattr(self.outbox, "closed", False) or not self.reaches(frame):
            return False
        if frame["type"] not in ("segment.audio", "turn.completed"):
            self.outbox.put_nowait((*message, self, None))
            return True
        delivered = asyncio.get_running_loop().create_future()
        if terminal:
            self.ending = delivered
            delivered.add_done_callback(self._ending_settled)
        self.outbox.put_nowait((*message, self, delivered))
        return await asyncio.shield(delivered)

    def _ending_settled(self, delivered: asyncio.Future) -> None:
        self.ending = None
        if not delivered.cancelled() and delivered.result():
            self.ended = True
            self.held_end = None
        elif self.held_end is not None:
            frame, self.held_end = self.held_end, None
            self.notify(frame)

    def notify(self, frame: dict) -> None:
        if self.queue is None or self.owner != self.queue.owner:
            return
        if frame["type"] in TERMINAL_TYPES:
            if self.ended:
                return
            if self.ending is not None:
                self.held_end = self.held_end or frame
                return
            self.ended = True
        self.outbox.put_nowait((None, frame))

    def end(self) -> None:
        if self.settling:
            return
        if self.attachment_ids:
            from app.services import attachments

            attachments.release(self.id)
        self.notify({
            "type": "turn.cancelled",
            "conversation_id": self.conversation_id,
            "turn_id": self.id,
            "generation": self.revision,
            "reason": self.reason,
            **({"ending": self.failure.as_dict()} if self.failure is not None else {}),
        })


class ChatTurnQueue:
    def __init__(self, view: ChatSession):
        self.view = view
        self.channel: tuple[str, asyncio.Queue] | None = None
        self.lanes: dict[Box, list[ChatTurn]] = {}
        self.runners: dict[Box, asyncio.Task] = {}

    @property
    def owner(self) -> str | None:
        return self.view.current.owner

    def turns(self, worldline: str | None = None):
        return [
            turn
            for box, lane in self.lanes.items()
            if worldline in (None, box.worldline)
            for turn in lane
        ]

    def active(self) -> ChatTurn | None:
        return next(
            (
                turn
                for turn in self.turns(self.view.worldline)
                if turn.owner == self.owner
                and turn.task is not None
                and not turn.task.done()
                and turn.conversation_id == self.view.conversation_id
            ),
            None,
        )

    def pending_start(self) -> ChatTurn | None:
        for box, lane in self.lanes.items():
            if box.worldline != self.view.worldline or not lane:
                continue
            turn = lane[0]
            if (
                turn.task is None
                and not turn.cancelled
                and turn.owner == self.owner
                and turn.conversation_id == self.view.conversation_id
            ):
                return turn
        return None

    def cancel_pending_start(self) -> ChatTurn | None:
        turn = self.pending_start()
        if turn is not None:
            turn.cancelled = True
        return turn

    def has_work(self) -> bool:
        return any(turn.task is None or not turn.task.done() for turn in self.turns())

    def emit(self, turn: ChatTurn, frame: dict) -> None:
        if turn.owner == self.owner:
            turn.outbox.put_nowait(
                (
                    None,
                    {
                        **frame,
                        "conversation_id": turn.conversation_id,
                        "worldline": turn.worldline,
                    },
                )
            )

    def publish(self, turn: ChatTurn) -> None:
        if not (turn.queued or turn.reported or (turn.hidden and not turn.ended)):
            return
        matching = [
            other
            for other in self.lanes.get(turn.box, ())
            if other.owner == turn.owner and other.conversation_id == turn.conversation_id
        ]
        for other in matching:
            other.reported = True
        self.emit(
            turn,
            {
                "type": "conversation.turn_state",
                "running": any(other.task is not None for other in matching),
                "queued": [other.id for other in matching if other.task is None and other.queued],
            },
        )

    async def enqueue(
        self,
        owner: str,
        content: str,
        outbox: asyncio.Queue,
        *,
        worldline: str,
        conversation_id: str,
        reasoning_effort: str | None,
        still_valid=None,
        voice_preview_id: str | None = None,
        attachment_ids: tuple[str, ...] = (),
        send_id: str | None = None,
        cut: ReplyCut | None = None,
        on_reject: Callable[[], None] | None = None,
    ) -> ChatTurn | None:
        from app import models

        view = self.view
        try:
            record = await conversation_service.require_owned(conversation_id, view.session_id, worldline)
        except ConversationNotFound:
            outbox.put_nowait((None, SEND_NOT_FOUND))
            if on_reject is not None:
                on_reject()
            return None
        except Exception as exc:
            logger.warning("[Turn] could not enqueue turn (%s)", type(exc).__name__)
            outbox.put_nowait((None, SEND_FAILED))
            if on_reject is not None:
                on_reject()
            return None
        rejection = still_valid() if still_valid is not None else None
        if rejection is None and registry.sealed(worldline, view.session_id, conversation_id):
            rejection = SEND_ERASURE_PENDING
        if rejection is None and registry.busy(worldline, view.session_id, conversation_id, kind="voice"):
            rejection = SEND_BUSY
        turn_id = send_id or str(uuid4())
        if send_id and rejection is None and (
            any(turn.id == send_id for turn in self.turns())
            or await models.find_turn_message(view.session_id, conversation_id, send_id, "user", worldline)
        ):
            outbox.put_nowait((None, {
                "type": "turn.accepted", "task_id": send_id, "queued": False, "repeated": True,
                "conversation_id": conversation_id, "worldline": worldline,
            }))
            return None
        if rejection is None and attachment_ids:
            from app.services import attachments

            if any(
                attachments.is_reserved(worldline, view.session_id, conversation_id, aid)
                for aid in attachment_ids
            ):
                rejection = SEND_INVALID_ATTACHMENTS
            else:
                found = await attachments.list_by_ids(
                    worldline, view.session_id, conversation_id, list(attachment_ids), unbound_only=True,
                )
                if len(found) != len(attachment_ids):
                    rejection = SEND_INVALID_ATTACHMENTS
                elif not attachments.reserve(worldline, view.session_id, conversation_id, attachment_ids, turn_id):
                    rejection = SEND_INVALID_ATTACHMENTS
        if rejection is not None:
            outbox.put_nowait((None, rejection))
            if on_reject is not None:
                on_reject()
            return None
        box = Box(worldline, normalize_identity_mode(record["identity_mode"]))
        turn = ChatTurn(
            turn_id,
            owner,
            worldline,
            box.identity_mode,
            conversation_id,
            content,
            outbox,
            queued=False,
            revision=max(view.generation, 1),
            reasoning_effort=reasoning_effort,
            attachment_ids=attachment_ids,
            queue=self,
            into=cut,
        )
        preview = voice_previews.take(view.session_id, voice_preview_id) if voice_preview_id else None
        if preview is not None and preview.worldline == worldline:
            turn.confirmed_speech_emotion = (preview.emotion, preview.confidence)
        await self.stop_speech(except_conversation=conversation_id)
        if cut is not None:
            self.break_into(cut, turn)
        return self.register(turn)

    def break_into(self, cut: ReplyCut, line: ChatTurn) -> None:
        """End the reply the line cuts short, without waiting: its last words need the admission held here."""
        for turn in self.turns():
            if (
                turn.id != cut.turn_id or turn.owner != line.owner or turn.replacement or turn.cut or turn.cancelled
                or (turn.box, turn.conversation_id) != (line.box, line.conversation_id)
                or (turn.task is not None and turn.task.done())
            ):
                continue
            turn.cut = cut
            if turn.state is not None and turn.state.active_segment_pipeline is not None:
                turn.state.active_segment_pipeline.seal()
                if cut.said is not None:
                    turn.state.active_segment_pipeline.silence(cut.said)
            # Until its question is stored it runs on, and then ends by itself.
            if turn.task is not None and turn.question_stored:
                turn.task.cancel()

    async def find_send_conversation(self, send_id: str, worldline: str) -> str | None:
        from app import models

        for turn in self.turns():
            if turn.id == send_id and turn.worldline == worldline:
                return turn.conversation_id
        return await models.find_turn_conversation(self.view.session_id, send_id, "user", worldline)

    async def settled_elsewhere(self, send_id: str, owner: str) -> bool:
        """A line sent again may still be running for the connection that was lost: wait until that has ended."""
        for _ in range(100):
            if not any(turn.id == send_id and turn.owner != owner for turn in self.turns()):
                return True
            await asyncio.sleep(0.1)
        return False

    def register(self, turn: ChatTurn) -> ChatTurn:
        box = turn.box
        lane = self.lanes.setdefault(box, [])
        turn.queued = any(other.cut is None and (other.task is None or not other.task.done()) for other in lane)
        turn.entry = registry.register(turn.worldline, self.view.session_id, turn.conversation_id, "chat", turn.owner)
        turn.entry.on_seal = lambda: self.drop(turn)
        lane.append(turn)
        if turn.replacement:
            turn.reported = True
        else:
            self.emit(turn, {"type": "turn.accepted", "task_id": turn.id, "queued": turn.queued})
        if turn.queued:
            self.publish(turn)
        if box not in self.runners:
            self.runners[box] = asyncio.create_task(self.run(box))
        return turn

    def remove(self, turn: ChatTurn) -> None:
        if turn.attachment_ids:
            from app.services import attachments

            attachments.release(turn.id)
        lane = self.lanes.get(turn.box, [])
        if turn in lane:
            lane.remove(turn)
            if turn.task is None:
                if turn.entry is not None:
                    turn.entry.release()
                turn.end()
            self.publish(turn)

    def drop(self, turn: ChatTurn) -> None:
        if turn.task is None:
            turn.cancelled = True
            turn.reason = "erased"
            self.remove(turn)

    async def withdraw(self, owner: str, task_id: str) -> None:
        for turn in self.turns():
            if turn.owner == owner and turn.id == task_id and turn.task is None:
                # Mark intent before waiting for the admission lock held during preparation.
                turn.cancelled = True
                turn.reason = "withdrawn"
                async with conversation_admission(
                    turn.worldline, self.view.session_id, turn.conversation_id
                ):
                    if turn.task is None:
                        self.remove(turn)
                return

    async def cancel(self, turn: ChatTurn) -> None:
        if not turn.cancelled:
            turn.cancelled = True
            if turn.state is not None:
                await cancel_inflight(turn.state)
        elif turn.task is not None:
            await asyncio.gather(turn.task, return_exceptions=True)

    async def disconnect(self, owner: str) -> bool:
        owned = [turn for turn in self.turns() if turn.owner == owner]
        if not owned:
            return False
        for turn in owned:
            if turn.task is None:
                turn.cancelled = True
        # Cancel active turns across worldlines before waiting on their writes.
        await asyncio.gather(*(self.cancel(turn) for turn in owned if turn.task is not None))
        for turn in owned:
            async with conversation_admission(
                turn.worldline, self.view.session_id, turn.conversation_id
            ):
                self.remove(turn)
        return True

    async def stop_speech(self, *, lost_only: bool = False, except_conversation: str | None = None) -> None:
        for turn in self.turns():
            if turn.conversation_id == except_conversation:
                continue
            if turn.ended or turn.visible_generation is None or turn.voice_stopped or (lost_only and turn.audible):
                continue
            turn.voice_stopped = True
            if turn.state is not None:
                await turn.state.stop_voice()

    async def hide_lost(self, generation: int) -> None:
        await self.stop_speech(lost_only=True)
        for turn in self.turns():
            if (turn.visible_generation == generation and turn.hidden and turn.task is not None
                    and not turn.ended):
                self.publish(turn)

    async def cut_last_reply(self, worldline: str, conversation_id: str, cut: ReplyCut) -> None:
        """A reply that was stored before the person broke into it. The conversation's admission is held."""
        try:
            await cut_stored(worldline, self.view.session_id, conversation_id, cut)
        except Exception as exc:
            logger.warning("[Turn] could not cut a stored reply short (%s)", type(exc).__name__)

    async def snapshot(self, turn: ChatTurn, record: ConversationRecord) -> SessionState:
        from app.services.turn_pipeline.session_state import render_system_prompt, turn_state

        view = self.view
        state = turn_state(view, view.session_id)
        state.turn = turn
        state.active_turn_id = turn.id
        state.worldline = turn.worldline
        state.conversation_id = turn.conversation_id
        state.conversation_mode = "history"
        state.identity_mode = turn.identity_mode
        state.slot_entry = turn.entry
        chosen = {"provider_id": turn.replacement.provider_id, "model_id": turn.replacement.model_id} if turn.replacement else record
        state.provider_id, state.model = await conversation_service.runtime_of(chosen, self.view.session_id)
        if not record.get("provider_id"):
            # Talking in it settles its model: what was said here does not follow a later choice to another service.
            await conversation_service.update(
                turn.conversation_id, self.view.session_id, turn.worldline,
                {"provider_id": state.provider_id, "model_id": state.model},
            )
        state.reasoning_effort = turn.reasoning_effort
        state.api_key = credential_store.get(state.provider_id) or ""
        state.system_prompt = render_system_prompt(
            view.base_system_prompt, turn.worldline, view.client_type, turn.identity_mode,
        )
        state.current_epoch = state.revision = turn.revision
        await load_turn_state(state, turn.worldline, turn.conversation_id)
        if turn.replacement:
            from app import models
            from app.services import attachments

            target = turn.replacement
            if state.content_epoch != target.content_epoch:
                raise ConversationNotFound(turn.conversation_id)
            rows = await models.get_messages_after(view.session_id, turn.worldline, turn.conversation_id, 0)
            if [row["id"] for row in rows[-2:]] != [target.user_id, target.reply_id]:
                raise ConversationNotFound(turn.conversation_id)
            if target.attachments:
                bound = await attachments.raw_for_messages(turn.worldline, turn.conversation_id, [target.user_id])
                files = bound.get(target.user_id, [])
                if (tuple(file["id"] for file in files) != target.attachments
                        or any(not attachments.describe(file)["available"] for file in files)):
                    raise ValueError("missing attachment")
            state.history = rows[:-1]
            state.memory_summary = ""
            state._sync_emotion_from_history()
        turn.erasure_mark = registry.erasures(turn.worldline, state.session_id, turn.conversation_id)
        return state

    async def apply_speech(self, turn: ChatTurn) -> None:
        speech, turn.confirmed_speech_emotion = turn.confirmed_speech_emotion, None
        if speech is None:
            return
        try:
            await soul_engine.apply_speech_emotion(
                self.view.session_id, turn.worldline, *speech, identity_mode=turn.identity_mode,
            )
        except Exception as exc:
            logger.warning("[Turn] could not apply speech emotion (%s)", type(exc).__name__)

    async def process(self, turn: ChatTurn, state: SessionState, epoch: int) -> None:
        from app.services.turn_pipeline.processor import process_queued_turn

        await self.apply_speech(turn)
        if turn.replacement:
            from app.services.turn_pipeline.processor import processor_loop

            await processor_loop(state, turn.content, turn, epoch, attachment_ids=turn.replacement.attachments)
        elif turn.attachment_ids:
            await process_queued_turn(state, turn.content, turn, epoch, attachment_ids=turn.attachment_ids)
        else:
            await process_queued_turn(state, turn.content, turn, epoch)

    def start(self, turn: ChatTurn, state: SessionState) -> asyncio.Task[None]:
        self.decide_visibility(turn, state)
        turn.state = state
        state.voice_stopped_turn_id = turn.id if turn.voice_stopped else None
        task = asyncio.create_task(self.process(turn, state, state.current_epoch))
        turn.task = state.active_task = task
        if turn.entry is not None:
            turn.entry.attach(task)
        self.publish(turn)
        return task

    def decide_visibility(self, turn: ChatTurn, state: SessionState) -> None:
        current = self.view.current
        in_front = (
            current.owner == turn.owner
            and (not turn.replacement or current.generation == turn.revision)
            and (current.worldline, current.mode, current.conversation_id)
            == (turn.worldline, "history", turn.conversation_id)
            and not registry.sealed(turn.worldline, self.view.session_id, turn.conversation_id)
        )
        turn.visible_generation = current.generation if in_front else None
        if in_front:
            state.current_epoch = state.revision = current.generation

    async def run(self, box: Box) -> None:
        from app.services.turn_pipeline.history_compression import schedule_history_compression

        view = self.view
        worldline = box.worldline
        lane = self.lanes[box]
        try:
            while lane:
                turn = lane[0]
                lock = conversation_admission(worldline, view.session_id, turn.conversation_id)
                async with lock:
                    if turn not in lane:
                        continue
                    if turn.task is not None or turn.cancelled or turn.owner != self.owner:
                        self.remove(turn)
                        continue
                    if registry.sealed(worldline, view.session_id, turn.conversation_id):
                        self.drop(turn)
                        continue
                    try:
                        record = await conversation_service.require_owned(
                            turn.conversation_id,
                            view.session_id,
                            worldline,
                        )
                        if normalize_identity_mode(record["identity_mode"]) != turn.identity_mode:
                            raise ConversationNotFound(turn.conversation_id)
                        if turn.into is not None:
                            await self.cut_last_reply(turn.worldline, turn.conversation_id, turn.into)
                        state = await self.snapshot(turn, record)
                    except Exception as exc:
                        if not isinstance(exc, ConversationNotFound):
                            logger.warning(
                                "[Turn] could not prepare queued turn (%s)", type(exc).__name__
                            )
                        current = view.current
                        if turn.owner == current.owner and (
                            current.worldline, current.conversation_id
                        ) == (worldline, turn.conversation_id):
                            failure = TURN_NOT_FOUND if isinstance(exc, ConversationNotFound) else TURN_FAILED
                            turn.outbox.put_nowait((None, failure))
                        if not turn.cancelled:
                            turn.reason = "failed"
                        self.remove(turn)
                        continue
                    if turn.cancelled or turn.owner != self.owner or turn not in lane:
                        self.remove(turn)
                        continue
                    task = self.start(turn, state)
                await asyncio.gather(task, return_exceptions=True)
                turn.end()
                async with lock:
                    try:
                        slot = registry.slot(worldline, view.session_id, turn.conversation_id)
                        if not state.erasure_pending:
                            keep_turn_emotion(slot, state)
                        if not state.erasure_pending and not turn.replacement and turn.provider is not None:
                            await schedule_history_compression(slot, turn.provider, state)
                    except Exception as exc:
                        logger.warning("[Turn] could not schedule compression (%s)", type(exc).__name__)
                    finally:
                        self.remove(turn)
        finally:
            self.runners.pop(box, None)
            if not lane:
                self.lanes.pop(box, None)
