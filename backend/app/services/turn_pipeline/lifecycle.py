import asyncio
from contextlib import asynccontextmanager

from app import models
from app.services import sheets
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import history_erasure_cursor
from app.services.ocr import OcrError
from app.services.provider_adapters import ProviderRequestError, ProviderStallError
from app.services.search import SearchEvidenceError
from app.services.turn_pipeline.attachments_context import CapabilityNotAllowedError
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState

_UPSTREAM_TIMEOUT_MESSAGE = (
    "上游模型太久没有响应，这一轮已停止。可以稍后再试，或在设置里换一个模型。"
)


_ABORTED_TURN_JA = "この質問は途中で止まった。もう一度送って。"


_ABORTED_TURN_ZH = "这一问中断了，没有收到回复。请再发一次。"
_SETTLE_RETRY_DELAYS = (0.0, 0.2, 0.5, 1.0, 2.0)
_NOTICE_FAILED = {
    "type": "error",
    "code": "turn_failed",
    "recoverable": True,
    "message": "这一问中断了，中断提示没能保存。",
}


async def _persist_aborted_turn(
    *,
    session: SessionState,
    worldline: str,
    conversation_id: str,
    turn_id: str,
    revision: int,
    expected_erasure: int,
    drawn: list[dict],
) -> bool:
    if session.erasure_pending:
        return True
    content = f"[EMO:disappointed] {_ABORTED_TURN_JA}"
    try:
        async with conversation_admission(worldline, session.session_id, conversation_id):
            if session.erasure_pending or await history_erasure_cursor(
                worldline, session.session_id, conversation_id,
            ) != expected_erasure:
                return True
            if await models.find_turn_message(
                session.session_id, conversation_id, turn_id, "assistant", worldline,
            ) is not None:
                return True
            message_id = await models.save_message(
                session.session_id, "assistant", content, worldline=worldline,
                turn_id=turn_id, revision=revision, conversation_id=conversation_id,
                translation=_ABORTED_TURN_ZH,
            )
            if message_id is not None:
                await sheets.store(worldline, session.session_id, conversation_id, int(message_id), drawn)
    except Exception as exc:
        print(
            f"[Turn] aborted-turn notice failed ({type(exc).__name__})",
            flush=True,
        )
        return False
    if (message_id is not None and session.worldline == worldline
            and session.conversation_id == conversation_id):
        session.append_message({"role": "assistant", "content": content, "id": message_id})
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
    def __init__(self, turn, timeout, tts_manager):
        self.turn = turn
        self.timeout = timeout
        self.tts_manager = tts_manager
        self.turn_loop = asyncio.get_running_loop()
        self.processor_task = asyncio.current_task()
        self.deadline_handle = None
        self.turn_deadline = None
        self.deadline_expired = False

    def expire_turn(self):
        self.deadline_expired = True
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

    async def settle_interrupted_history(self):
        turn = self.turn
        session, send_queue, epoch = turn.session, turn.send_queue, turn.epoch
        if await self.stored_user_row() is None:
            return
        if turn.assistant_message_id is None:
            for delay in _SETTLE_RETRY_DELAYS:
                await asyncio.sleep(delay)
                if await _persist_aborted_turn(
                    session=session,
                    worldline=turn.turn_worldline,
                    conversation_id=turn.conversation_id,
                    turn_id=turn.turn_id,
                    revision=epoch,
                    expected_erasure=turn.expected_erasure,
                    drawn=[] if session.turn and session.turn.replacement else turn.drawn,
                ):
                    break
            else:
                await send_queue.put((epoch, _NOTICE_FAILED))
        await self.report_history_saved()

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
        }
        if session.turn is not None:
            session.turn.notify(frame)
        else:
            await send_queue.put((epoch, frame))

    @asynccontextmanager
    async def run(self):
        turn = self.turn
        session, send_queue, epoch = turn.session, turn.send_queue, turn.epoch
        user_msg, delivery = turn.user_msg, turn.delivery
        session.is_busy = True
        turn_failed = False
        turn.pending_user = session._history[-1] if session._history else None
        if turn.pending_user is not None and (
            turn.pending_user.get("role") != "user" or turn.pending_user.get("content") != user_msg
            or turn.pending_user.get("id") is not None
        ):
            turn.pending_user = None

        try:
            yield
        except (asyncio.CancelledError, ProviderStallError) as exc:
            upstream_timeout = self.deadline_expired or isinstance(exc, ProviderStallError)
            self.stop_deadline()
            if self.deadline_expired:
                self.processor_task.uncancel()
            if not turn.interrupted_history_settled and turn.user_row is not None and turn.conversation_id:
                turn.interrupted_history_settled = True
                await _await_despite_cancels(_schedule_background_task(session, self.settle_interrupted_history()))
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            self.tts_manager.cancel_pending(session.tts_key)
            if not upstream_timeout:
                raise
            await send_queue.put((epoch, {
                "type": "error",
                "code": "upstream_timeout",
                "recoverable": True,
                "message": _UPSTREAM_TIMEOUT_MESSAGE,
            }))
        except (OcrError, CapabilityNotAllowedError) as e:
            turn_failed = True
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            if delivery.segment_pipeline is not None and delivery.diagnostic_observer is not None:
                delivery.diagnostic_observer.turn_error(delivery.segment_pipeline.identity, "generation_failed")
            print(f"[Attachment Gate Error] Session {session.session_id}: {e.code}")
            await send_queue.put((epoch, {
                "type": "error",
                "code": e.code,
                "recoverable": True,
                "message": str(e),
            }))
        except models.AttachmentBindError:
            turn_failed = True
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            await send_queue.put((epoch, {
                "type": "error",
                "code": "send_invalid",
                "recoverable": True,
                "message": "附件在发送前已失效，请重新添加后再试。",
            }))
        except SearchEvidenceError as e:
            turn_failed = True
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            if delivery.segment_pipeline is not None and delivery.diagnostic_observer is not None:
                delivery.diagnostic_observer.turn_error(delivery.segment_pipeline.identity, "generation_failed")
            print(f"[Search Evidence Error] Session {session.session_id}: {e.code}")
            await send_queue.put((epoch, {
                "type": "error",
                "code": f"web_search_{e.code}",
                "recoverable": True,
                "message": str(e),
            }))
        except Exception as e:
            turn_failed = True
            if delivery.segment_pipeline is not None:
                await delivery.segment_pipeline.cancel(reason=None)
            if delivery.segment_pipeline is not None and delivery.diagnostic_observer is not None:
                delivery.diagnostic_observer.turn_error(delivery.segment_pipeline.identity, "generation_failed")
            print(f"[Processor Error] Session {session.session_id}: ({type(e).__name__})")
            await send_queue.put((epoch, {
                "type": "error",
                "code": "turn_failed",
                "recoverable": True,
                "message": f"Server error: {e}" if isinstance(e, ProviderRequestError) else "Server error",
            }))
        finally:
            try:
                if (turn.pending_user is not None and turn.pending_user.get("id") is None
                        and session._history and session._history[-1] is turn.pending_user):
                    session._history.pop()
                self.stop_deadline()
                if not turn.interrupted_history_settled and turn.user_row is not None and turn.conversation_id:
                    await self.settle_interrupted_history()
                if turn_failed and session.turn is not None and (
                    turn.user_message_id is None or session.turn.replacement
                ):
                    session.turn.reason = "failed"
                if session.active_segment_pipeline is delivery.segment_pipeline:
                    session.active_segment_pipeline = None
            finally:
                session.is_busy = False
