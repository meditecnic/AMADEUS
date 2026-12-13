from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple
from uuid import uuid4

from app import models
from app.db import normalize_identity_mode
from app.services import credentials
from app.services.conversation_admission import conversation_admission
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.session_manager import cancel_inflight

if TYPE_CHECKING:
    from app.services.turn_pipeline.session_state import SessionState
    from app.services.provider_runtime import ProviderSnapshot

logger = logging.getLogger(__name__)
SERVER_ERROR = {"type": "error", "message": "Server error", "recoverable": True}
CONVERSATION_NOT_FOUND = {
    "type": "error",
    "message": "请求的会话不存在或不属于当前世界线。",
    "recoverable": True,
}


class Box(NamedTuple):
    worldline: str
    identity_mode: str


@dataclass(eq=False)
class ChatTurn:
    id: str
    owner: str
    worldline: str
    identity_mode: str
    conversation_id: str
    content: str
    outbox: asyncio.Queue
    protocol: int
    queued: bool
    reasoning_effort: str | None = None
    state: SessionState | None = None
    provider: ProviderSnapshot | None = None
    task: asyncio.Task | None = None
    hidden: bool = False
    cancelled: bool = False
    voice_stopped: bool = False
    reported: bool = False

    @property
    def box(self) -> Box:
        return Box(self.worldline, self.identity_mode)

    async def put(self, message: tuple[int, dict]) -> bool:
        if self.hidden:
            return False
        _, frame = message
        if frame["type"] != "segment.audio":
            self.outbox.put_nowait((*message, self, None))
            return True
        delivered = asyncio.get_running_loop().create_future()
        self.outbox.put_nowait((*message, self, delivered))
        return await delivered


class ChatTurnQueue:
    def __init__(self, view: SessionState):
        self.view = view
        self.owner: str | None = None
        self.lanes: dict[Box, list[ChatTurn]] = {}
        self.runners: dict[Box, asyncio.Task] = {}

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

    def busy(self, worldline: str, conversation_id: str) -> bool:
        return any(turn.conversation_id == conversation_id for turn in self.turns(worldline))

    def emit(self, turn: ChatTurn, frame: dict) -> None:
        if turn.owner == self.owner and turn.protocol >= 2:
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
        if not (turn.queued or turn.hidden or turn.reported):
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
                "queued": [other.id for other in matching if other.task is None],
            },
        )

    async def enqueue(self, owner: str, content: str, outbox: asyncio.Queue) -> None:
        view = self.view
        worldline, conversation_id = view.worldline, view.conversation_id
        protocol, reasoning_effort = view.protocol_version, view.reasoning_effort
        try:
            record = await conversation_service.require_owned(
                conversation_id, view.session_id, worldline
            )
        except ConversationNotFound:
            outbox.put_nowait((view.current_epoch, CONVERSATION_NOT_FOUND))
            return
        except Exception as exc:
            logger.warning("[Turn] could not enqueue turn (%s)", type(exc).__name__)
            outbox.put_nowait((view.current_epoch, SERVER_ERROR))
            return
        box = Box(worldline, normalize_identity_mode(record["identity_mode"]))
        lane = self.lanes.setdefault(box, [])
        turn = ChatTurn(
            str(uuid4()),
            owner,
            worldline,
            box.identity_mode,
            conversation_id,
            content,
            outbox,
            protocol,
            queued=any(other.task is None or not other.task.done() for other in lane),
            reasoning_effort=reasoning_effort,
        )
        lane.append(turn)
        if turn.queued:
            self.emit(turn, {"type": "turn.accepted", "task_id": turn.id, "queued": True})
            self.publish(turn)
        if box not in self.runners:
            self.runners[box] = asyncio.create_task(self.run(box))

    def remove(self, turn: ChatTurn) -> None:
        lane = self.lanes.get(turn.box, [])
        if turn in lane:
            lane.remove(turn)
            self.publish(turn)

    async def withdraw(self, owner: str, task_id: str) -> None:
        for turn in self.turns():
            if turn.owner == owner and turn.id == task_id and turn.task is None:
                # Mark intent before waiting for the admission lock held during preparation.
                turn.cancelled = True
                async with conversation_admission(
                    turn.worldline, self.view.session_id, turn.conversation_id
                ):
                    if turn.task is None:
                        self.remove(turn)
                return

    async def erase(self, worldline: str, conversation_id: str) -> None:
        """Called with the target conversation's admission held."""
        for turn in self.turns(worldline):
            if turn.conversation_id == conversation_id:
                self.remove(turn)
                if turn.state is not None:
                    turn.state.erasure_pending = True
                    if turn.cancelled and not turn.task.done():
                        turn.task.cancel()
                    await self.cancel(turn)

    async def cancel(self, turn: ChatTurn) -> None:
        if not turn.cancelled:
            turn.cancelled = True
            if turn.state is not None:
                await cancel_inflight(turn.state)
        elif turn.task is not None:
            await asyncio.gather(turn.task, return_exceptions=True)

    async def disconnect(self, owner: str) -> bool:
        owned = [turn for turn in self.turns() if turn.owner == owner]
        if self.owner == owner:
            self.owner = None
        if not owned:
            return False
        for turn in owned:
            turn.hidden = True
        # Cancel active turns across worldlines before waiting on their writes.
        await asyncio.gather(*(self.cancel(turn) for turn in owned if turn.task is not None))
        for turn in owned:
            async with conversation_admission(
                turn.worldline, self.view.session_id, turn.conversation_id
            ):
                self.remove(turn)
        return True

    async def hide_active(self) -> None:
        turn = self.active()
        if turn is None or turn.hidden:
            return
        from app.services.turn_pipeline.tts_delivery import stop_turn_voice

        turn.hidden = True
        self.publish(turn)
        if turn.state is not None:
            await stop_turn_voice(turn.state)

    async def snapshot(self, turn: ChatTurn, record: dict) -> SessionState:
        view = self.view
        state = copy.copy(view)
        state.turn = turn
        state.erasure_pending = False
        state.is_busy = False
        state.active_task = None
        state.active_task_connection_id = None
        state.active_turn_id = turn.id
        state.active_streams = set()
        state.active_segment_pipeline = None
        state.lock = asyncio.Lock()
        state.worldline = turn.worldline
        state.conversation_id = turn.conversation_id
        state.conversation_mode = "history"
        state.history = view.history if not turn.hidden else []
        state.identity_mode = turn.identity_mode
        if turn.hidden:
            state.provider_id = record.get("provider_id") or state.provider_id
            state.model = record.get("model_id") or state.model
            state.reasoning_effort = turn.reasoning_effort
            state.compression_failures = 0
            state.compression_skip_turns = 0
            state.compressing = False
        state.api_key = credentials.credential_store.get(state.provider_id) or ""
        epoch = await models.get_conversation_content_epoch(
            state.session_id,
            turn.worldline,
            turn.conversation_id,
        )
        if turn.queued or turn.hidden or state.content_epoch != epoch:
            await state.reload_history()
        state.content_epoch = epoch
        return state

    async def run(self, box: Box) -> None:
        from app.services.turn_pipeline.history_compression import schedule_history_compression
        from app.services.turn_pipeline.processor import process_queued_turn

        view = self.view
        worldline = box.worldline
        lane = self.lanes[box]
        try:
            while lane:
                turn = lane[0]
                lock = conversation_admission(worldline, view.session_id, turn.conversation_id)
                async with lock, view.foreground_locks[worldline]:
                    if turn not in lane:
                        continue
                    if turn.cancelled or turn.owner != self.owner:
                        self.remove(turn)
                        continue
                    try:
                        record = await conversation_service.require_owned(
                            turn.conversation_id,
                            view.session_id,
                            worldline,
                        )
                        if normalize_identity_mode(record["identity_mode"]) != turn.identity_mode:
                            raise ConversationNotFound(turn.conversation_id)
                        turn.hidden = (view.worldline, view.conversation_id) != (
                            worldline,
                            turn.conversation_id,
                        )
                        state = await self.snapshot(turn, record)
                    except ConversationNotFound:
                        if (
                            turn.owner == self.owner
                            and not turn.queued
                            and (view.worldline, view.conversation_id)
                            == (worldline, turn.conversation_id)
                        ):
                            await turn.put((view.current_epoch, CONVERSATION_NOT_FOUND))
                        self.remove(turn)
                        continue
                    except Exception as exc:
                        logger.warning(
                            "[Turn] could not prepare queued turn (%s)", type(exc).__name__
                        )
                        if turn.owner == self.owner and not turn.hidden:
                            await turn.put(
                                (view.current_epoch, {"type": "error", "message": "Server error"})
                            )
                        self.remove(turn)
                        continue
                    if turn.cancelled or turn.owner != self.owner or turn not in lane:
                        self.remove(turn)
                        continue
                    turn.hidden |= view.current_epoch != state.current_epoch or (
                        view.worldline,
                        view.conversation_id,
                    ) != (worldline, turn.conversation_id)
                    turn.state = state
                    state.voice_stopped_turn_id = turn.id if turn.voice_stopped else None
                    turn.task = state.active_task = asyncio.create_task(
                        process_queued_turn(
                            state,
                            turn.content,
                            turn,
                            state.current_epoch,
                            state.history_epoch,
                        )
                    )
                    self.publish(turn)
                await asyncio.gather(turn.task, return_exceptions=True)
                async with lock, view.foreground_locks[worldline]:
                    if (
                        not state.erasure_pending
                        and turn.owner == self.owner
                        and (turn.hidden or view.history_epoch == state.history_epoch)
                        and (view.worldline, view.conversation_id)
                        == (worldline, turn.conversation_id)
                    ):
                        view.history = state.history
                        if view.content_epoch <= state.content_epoch:
                            view.memory_summary = state.memory_summary
                            view.content_epoch = state.content_epoch
                        view.last_assistant_emotion = state.last_assistant_emotion
                        view.consecutive_no_emo_tags = state.consecutive_no_emo_tags
                        if turn.provider is not None:
                            await schedule_history_compression(
                                view, turn.provider, turn_state=state
                            )
                    self.remove(turn)
        finally:
            self.runners.pop(box, None)
            if not lane:
                self.lanes.pop(box, None)
