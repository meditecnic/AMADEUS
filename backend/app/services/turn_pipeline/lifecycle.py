import asyncio
from contextlib import asynccontextmanager

from app import models
from app.services import estimates
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import history_erasure_cursor
from app.services.reply_ending import ReplyEnding, ending_of
from app.services.turn_pipeline.attachments_context import CapabilityNotAllowedError
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.translation import finish_subtitles

_SETTLE_RETRY_DELAYS = (0.0, 0.2, 0.5, 1.0, 2.0)
_REPLY_NOT_STORED = {
    "type": "error",
    "code": "turn_failed",
    "recoverable": True,
    "message": "这一轮没能存下来，重开应用后就看不到了。",
}


def _turn_ending(exc: Exception) -> ReplyEnding:
    if isinstance(exc, CapabilityNotAllowedError):
        return ReplyEnding("no_images") if exc.code == "vision_not_allowed" else ReplyEnding("attachment", str(exc))
    return ending_of(exc)


def _unsent_error(ending: ReplyEnding, exc: Exception | None) -> dict:
    """For a turn whose message was not stored, so that there is no reply to carry the reason."""
    code, message = "turn_failed", "Server error"
    if isinstance(exc, models.AttachmentBindError):
        code, message = "send_invalid", "附件在发送前已失效，请重新添加后再试。"
    elif ending.reason == "timeout":
        code, message = "upstream_timeout", "这一轮太久没有结果，已经停下。可以再发一次。"
    return {"type": "error", "code": code, "recoverable": True, "message": message}


async def _persist_unfinished(turn, ending: ReplyEnding) -> bool:
    """Store what was said before the turn ended, or an empty reply, with the reason."""
    session, worldline, conversation_id = turn.session, turn.turn_worldline, turn.conversation_id
    if session.erasure_pending:
        return True
    reply, cut = turn.reply_so_far(), turn.cut
    if not reply.all_said(cut):
        turn.delivery.ending = ending
    content, translation = reply.words(cut)
    try:
        async with conversation_admission(worldline, session.session_id, conversation_id):
            if session.erasure_pending or await history_erasure_cursor(
                worldline, session.session_id, conversation_id,
            ) != turn.expected_erasure:
                return True
            if await models.find_turn_message(
                session.session_id, conversation_id, turn.turn_id, "assistant", worldline,
            ) is not None:
                return True
            message_id = await models.save_message(
                session.session_id, "assistant", content, worldline=worldline,
                turn_id=turn.turn_id, revision=turn.epoch, conversation_id=conversation_id,
                translation=translation or None, ending=turn.delivery.ending,
                delivered_image_ids=turn.offered_image_ids if content else (), cut=reply.note(cut),
                # Words said after a lookup keep where they come from, which is also what keeps them out of memory.
                sheets=[*turn.drawn, *(turn.origins() if content else ())],
            )
            if message_id is not None:
                turn.assistant_message_id = int(message_id)
                turn.keep_reply(reply, cut)
    except Exception as exc:
        print(
            f"[Turn] unfinished reply not stored ({type(exc).__name__})",
            flush=True,
        )
        return False
    if (message_id is not None and session.worldline == worldline
            and session.conversation_id == conversation_id):
        session.append_message({"role": "assistant", "content": content, "id": message_id})
    if message_id is not None and content:
        _schedule_background_task(session, finish_subtitles(
            session, reply, conversation_id=conversation_id, worldline=worldline, stored=translation,
        ), droppable=True)
    return True


async def _find_turn_row(session: SessionState, worldline: str, conversation_id: str, turn_id: str) -> int | None:
    for delay in _SETTLE_RETRY_DELAYS:
        await asyncio.sleep(delay)
        try:
            return await models.find_turn_message(session.session_id, conversation_id, turn_id, "user", worldline)
        except Exception as exc:
            logger.warning("[Turn] could not read back the user row (%s)", type(exc).__name__)
    return None


async def _await_despite_cancels(task: asyncio.Task) -> None:
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            pass
        except Exception:
            return


class TurnLifecycle:
    def __init__(self, turn, timeout):
        self.turn = turn
        self.timeout = timeout
        self.turn_loop = asyncio.get_running_loop()
        self.processor_task = asyncio.current_task()
        self.deadline_handle = None
        self.turn_deadline = None
        self.deadline_expired = False

    def expire_turn(self):
        self.deadline_expired = True
        if self.processor_task is not None:
            self.processor_task.cancel()

    def start_turn_deadline(self):
        self.turn_deadline = self.turn_loop.time() + self.timeout
        self.deadline_handle = self.turn_loop.call_at(self.turn_deadline, self.expire_turn)

    def stop_deadline(self):
        if self.deadline_handle is not None:
            self.deadline_handle.cancel()

    async def stored_user_row(self) -> int | None:
        turn = self.turn
        session = turn.session
        if turn.user_message_id is None and turn.user_row is not None:
            await _await_despite_cancels(turn.user_row)
            if not turn.user_row.cancelled() and turn.user_row.exception() is None:
                turn.user_message_id = turn.user_row.result()
            else:
                turn.user_message_id = await _find_turn_row(session, turn.turn_worldline, turn.conversation_id, turn.turn_id)
        return turn.user_message_id if isinstance(turn.user_message_id, int) and turn.user_message_id > 0 else None

    async def settle_unless_done(self, ending: ReplyEnding, failure: Exception | None = None):
        turn = self.turn
        if turn.interrupted_history_settled:
            return
        turn.interrupted_history_settled = True
        if turn.delivery.segment_pipeline is not None:
            turn.delivery.segment_pipeline.seal()
        await _await_despite_cancels(_schedule_background_task(turn.session, self.settle(ending, failure)))

    async def settle(self, ending: ReplyEnding, failure: Exception | None):
        """End a turn that has no whole reply: what was said is stored with the reason, and the client hears of it."""
        turn = self.turn
        if turn.session.turn is not None and turn.session.turn.replacement:
            await self.settle_replacement(ending)
            return
        if turn.conversation_id is None or await self.stored_user_row() is None:
            if ending.reason not in {"stopped", "cut_in", "interrupted"}:
                if turn.session.turn is not None:
                    turn.session.turn.reason = "failed"
                await turn.send_queue.put((turn.epoch, _unsent_error(ending, failure)))
            return
        if turn.assistant_message_id is None:
            for delay in _SETTLE_RETRY_DELAYS:
                await asyncio.sleep(delay)
                if await _persist_unfinished(turn, turn.cut.ending if turn.cut is not None else ending):
                    break
            else:
                await turn.send_queue.put((turn.epoch, _REPLY_NOT_STORED))
            if turn.cut is not None and turn.assistant_message_id is not None:
                # The person's line was said all the same, so it is remembered like any other.
                _schedule_background_task(turn.session, turn.enqueue_memory(turn.turn_identity_mode))
        await self.report_history_saved()

    async def settle_replacement(self, ending: ReplyEnding):
        """The old reply stays. Where there was none, only a reason, this is the reason now."""
        turn = self.turn
        queued = turn.session.turn
        if ending.reason in {"stopped", "interrupted"}:
            return
        queued.reason, queued.failure = "failed", ending
        if not queued.replacement.had_reply:
            try:
                await models.set_reply_ending(queued.replacement.reply_id, turn.turn_worldline, ending)
            except Exception as exc:
                logger.warning("[Turn] could not keep why the reply failed (%s)", type(exc).__name__)

    async def report_history_saved(self):
        turn = self.turn
        session, send_queue, epoch = turn.session, turn.send_queue, turn.epoch
        delivery = turn.delivery
        if delivery.segment_pipeline is None:
            return
        frame = {
            "type": "turn.history_saved",
            "conversation_id": turn.conversation_id,
            "turn_id": turn.turn_id,
            "generation": delivery.segment_pipeline.identity.generation,
            **({"ending": delivery.ending.as_dict()} if delivery.ending is not None else {}),
        }
        if session.turn is not None:
            session.turn.notify(frame)
        else:
            await send_queue.put((epoch, frame))

    @asynccontextmanager
    async def run(self):
        turn = self.turn
        session, delivery = turn.session, turn.delivery
        session.is_busy = True
        turn.pending_user = session._history[-1] if session._history else None
        if turn.pending_user is not None and (
            turn.pending_user.get("role") != "user" or turn.pending_user.get("content") != turn.user_msg
            or turn.pending_user.get("id") is not None
        ):
            turn.pending_user = None

        try:
            yield
        except asyncio.CancelledError:
            self.stop_deadline()
            if self.deadline_expired and self.processor_task is not None:
                self.processor_task.uncancel()
                ending = ReplyEnding("timeout")
            else:
                ending = turn.cut.ending if turn.cut is not None else ReplyEnding("interrupted")
            await self.settle_unless_done(ending)
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            if not self.deadline_expired:
                raise
        except Exception as exc:
            self.stop_deadline()
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
                if delivery.diagnostic_observer is not None:
                    delivery.diagnostic_observer.turn_error(delivery.segment_pipeline.identity, "generation_failed")
            ending = _turn_ending(exc)
            print(f"[Processor Error] Session {session.session_id}: {ending.reason} ({type(exc).__name__})")
            await self.settle_unless_done(ending, exc)
        finally:
            self.stop_deadline()
            if turn.conversation_id is not None:
                estimates.running(turn.turn_worldline, turn.conversation_id, None)
            if (turn.pending_user is not None and turn.pending_user.get("id") is None
                    and session._history and session._history[-1] is turn.pending_user):
                session._history.pop()
            if delivery.segment_pipeline is not None and turn.assistant_message_id is None:
                delivery.segment_pipeline.drop_subtitles()
            if session.active_segment_pipeline is delivery.segment_pipeline:
                session.active_segment_pipeline = None
            session.is_busy = False
