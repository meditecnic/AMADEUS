import asyncio
import base64
from contextlib import nullcontext
import json
from datetime import datetime, timezone
from uuid import uuid4

from app import models
from app.db import get_db
from app.domain.segments import (
    AudioErrorCode,
    IncrementalJapaneseSegmenter,
    Segment,
    SegmentPipeline,
    TransientSegmentError,
    TurnIdentity,
    is_ignorable_non_speech_segment,
    is_unspoken_formula,
    prepare_tts_text,
    should_hard_reject_tts_source,
)
from app.security.guard import contains_leak
from app.services import attachments, sheets
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import history_erasure_cursor
from app.services.diagnostics import diagnostic_runtime
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.ocr import OcrError
from app.services.prompt_compiler import compile_for_session
from app.services.provider_adapters import ProviderRequestError, ProviderStallError
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.provider_runtime import deepseek_service, provider_registry
from app.services.search import SearchEvidenceError, block_outbound_search, search_service
from app.services.tts_queue import TTSServiceError, tts_manager, tts_speech_surface
from app.services.turn_pipeline.attachments_context import (
    VISION_DEGRADED_NOTICE,
    CapabilityNotAllowedError,
    build_attachment_history,
)
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.generation import (
    _request_system_prompt,
    get_clean_text_stream,
    turn_tail_message,
)
from app.services.turn_pipeline.language_gate import (
    _LEAK_FALLBACK,
    _is_publishable_japanese,
    build_tool_result_context,
)
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.routing import execute_tool_call, should_force_search
from app.services.turn_pipeline.session_state import SessionState, get_session_allowed_emotions
from app.services.turn_pipeline.translation import (
    _build_translation_context,
    repair_turn_translation,
    translate_with_provider,
)
from app.services.turn_pipeline.tts_delivery import (
    _dispatch_streaming_voice_tts,
    _dispatch_tts_sentences,
)
from app.services.turn_tool_orchestrator import effective_request_budget, provider_message_builder
from app.services.web_outbound import (
    REPORTED_ONLY_WHEN_ASKED,
    TurnOutbound,
    first_round_web_tools,
    refusal_status,
    without_links,
)


# Normal turns finish far sooner; one provider read already allows 120 seconds.
TURN_TIMEOUT_SECONDS = 300.0


_UPSTREAM_TIMEOUT_MESSAGE = (
    "上游模型太久没有响应，这一轮已停止。可以稍后再试，或在设置里换一个模型。"
)


_V2_DELIVERY_TYPES = frozenset(
    {
        "turn.started",
        "segment.ready",
        "segment.audio",
        "segment.audio_error",
        "turn.translation_repaired",
        "turn.completed",
        "memory.referenced",
        "turn.cancelled",
    }
)


_V2_TERMINAL_TYPES = frozenset({"turn.completed", "turn.cancelled"})


async def _previous_user_interaction(session: SessionState) -> datetime | None:
    db = await get_db(session.worldline, "history")
    try:
        cursor = await db.execute(
            """SELECT m.created_at FROM messages AS m
               JOIN conversations AS c ON c.id = m.conversation_id
               WHERE m.session_id = ? AND c.identity_mode = ?
                     AND m.role = 'user'
               ORDER BY m.id DESC LIMIT 1""",
            (session.session_id, session.identity_mode),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        try:
            created_at = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
        except ValueError:
            return None
        return created_at.replace(tzinfo=timezone.utc) if created_at.tzinfo is None else created_at
    finally:
        await db.close()


# Durable stand-in when a turn saved the user row and then died before the
# assistant row. History must not stay user-only with no visible outcome.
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
    except Exception as exc:
        # Broad on purpose: runs while the turn is being cancelled; a DB error
        # here must not replace the CancelledError being propagated.
        print(
            f"[Turn] aborted-turn notice failed ({type(exc).__name__})",
            flush=True,
        )
        return False
    if (message_id is not None and session.worldline == worldline
            and session.conversation_id == conversation_id):
        session.append_message({"role": "assistant", "content": content, "id": message_id})
    return True


async def _bind_turn_conversation(session: SessionState) -> None:
    from app.db import normalize_identity_mode
    from app.services.conversations import ConversationNotFound, conversation_service

    if session.conversation_id is None:
        draft_mode = normalize_identity_mode(
            getattr(session, "default_identity_mode", None)
            or getattr(session, "identity_mode", None)
        )
        selected = None
        if session.conversation_mode != "draft":
            selected = await conversation_service.get_selected(session.session_id, session.worldline)
        if selected is None:
            selected = await conversation_service.create(
                session.session_id,
                session.worldline,
                provider_id=session.provider_id,
                model_id=session.model,
                identity_mode=draft_mode,
            )
        session.conversation_id = str(selected["id"])
        session.conversation_mode = "history"
        # Turn-start snapshot from conversation record (Q21 immutable); never infer.
        session.identity_mode = normalize_identity_mode(selected.get("identity_mode"))
    else:
        # Always re-sync mode from durable conversation row so switch/rollback
        # cannot leave a stale self/okabe label on the wrong session (P3).
        try:
            owned = await conversation_service.require_owned(
                str(session.conversation_id),
                session.session_id,
                session.worldline,
            )
            session.identity_mode = normalize_identity_mode(owned.get("identity_mode"))
        except ConversationNotFound:
            session.identity_mode = normalize_identity_mode(
                getattr(session, "identity_mode", None)
            )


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


async def process_queued_turn(
    session: SessionState,
    user_msg: str,
    send_queue: asyncio.Queue,
    epoch: int,
    *,
    attachment_ids: tuple[str, ...] = (),
) -> None:
    # A task cancelled before it starts must leave no pending row in history.
    session.append_message({"role": "user", "content": user_msg})
    if attachment_ids:
        await processor_loop(session, user_msg, send_queue, epoch, attachment_ids=attachment_ids)
    else:
        await processor_loop(session, user_msg, send_queue, epoch)


class TurnDelivery:
    def __init__(self):
        self.segment_pipeline = None
        self.turn_audio = None
        self.diagnostic_observer = None
        self.segment_count = 0
        self.history_translation = ""
        self.completion_delivered = False
        self.needs_translation_repair = False
        self.streaming_splitter = None
        self.streamed_segments = []
        self.referenced_items = []
        self.turn_sheets = []

    async def start(self, session, send_queue, epoch, turn_id, conversation_id,
                    user_msg, turn_provider, turn_identity_mode, start_turn_deadline):
        from app.services.voice_cache import TurnAudioRecorder

        self.turn_audio = TurnAudioRecorder(foreground=session.turn is None or not session.turn.hidden)

        async def emit_segment_event(event: dict):
            payload = dict(event)
            if isinstance(payload.get("data"), bytes):
                payload["data"] = base64.b64encode(payload["data"]).decode("utf-8")
            if payload.get("type") == "turn.completed" and self.referenced_items:
                await send_queue.put((epoch, {
                    "type": "memory.referenced", "items": self.referenced_items,
                    **{key: payload[key] for key in ("conversation_id", "turn_id", "generation")},
                }))
            if payload.get("type") == "turn.completed" and self.turn_sheets:
                payload["sheets"] = self.turn_sheets
            delivered = await send_queue.put((epoch, payload))
            if payload["type"] == "turn.completed":
                self.completion_delivered = delivered is not False
            if delivered is not False:
                self.turn_audio.on_event(event)
            elif payload["type"] in _V2_TERMINAL_TYPES:
                diagnostic_runtime.release_turn_observer(turn_id, session.revision)
            if payload["type"] == "turn.started":
                start_turn_deadline()

        async def translate_segment(text: str, segment: Segment | None = None) -> str:
            prior_ja = (
                [item.text for item in self.streamed_segments[:segment.id]]
                if segment is not None and segment.id > 0
                else None
            )
            emotion_tag = (
                segment.emotion
                if segment is not None
                else getattr(session, "last_assistant_emotion", None)
            )
            context = _build_translation_context(
                emotion_tag=emotion_tag,
                identity_mode=turn_identity_mode,
                user_turn=user_msg,
                prior_ja=prior_ja,
            )
            return await translate_with_provider(
                turn_provider,
                text,
                session.api_key,
                context=context or None,
            )

        async def synthesize_segment(text: str, emotion: str) -> bytes:
            from app.domain.language_publication import is_neutral_data_fragment

            if should_hard_reject_tts_source(text):
                raise TTSServiceError(AudioErrorCode.DISPLAY_ONLY)
            if session.turn is not None and session.turn.hidden:
                raise TTSServiceError(AudioErrorCode.DISPLAY_ONLY)
            if not session.enable_tts:
                raise TTSServiceError(AudioErrorCode.USER_DISABLED)
            prepared = prepare_tts_text(text)
            if prepared.error is not None:
                if prepared.error is AudioErrorCode.INVALID_LANGUAGE and (
                    is_neutral_data_fragment(text) or is_unspoken_formula(text)
                ):
                    raise TTSServiceError(AudioErrorCode.DISPLAY_ONLY)
                raise TTSServiceError(prepared.error)
            try:
                speech_kwargs = (
                    {"quoted_source": user_msg}
                    if tts_speech_surface(prepared.text, user_msg)
                    != tts_speech_surface(prepared.text)
                    else {}
                )
                return await tts_manager.synthesize_async(
                    prepared.text,
                    emotion,
                    sovits_url=session.sovits_url,
                    **speech_kwargs,
                )
            except TTSServiceError as exc:
                if exc.retryable:
                    raise TransientSegmentError(exc.code.value) from exc
                raise

        turn_identity = TurnIdentity(conversation_id, turn_id, session.revision)
        self.diagnostic_observer = diagnostic_runtime.create_turn_observer(turn_identity)
        self.segment_pipeline = SegmentPipeline(
            turn_identity,
            emit=emit_segment_event,
            translate=translate_segment,
            synthesize=synthesize_segment,
            tts_concurrency=2,
            tts_retries=1,
            translation_retries=1,
            translation_timeout=10.0,
            tts_observer=self.diagnostic_observer,
            turn_observer=self.diagnostic_observer,
        )
        session.active_segment_pipeline = self.segment_pipeline
        await self.segment_pipeline.start()
        if session.voice_stopped_turn_id == turn_id:
            await self.segment_pipeline.stop_voice()
        self.streaming_splitter = IncrementalJapaneseSegmenter()

        self.pending_neutral_tts: list[str] = []

    def _flush_neutral_prefix(self, speech_text: str) -> str:
        if not self.pending_neutral_tts:
            return speech_text
        prefix = "".join(self.pending_neutral_tts)
        self.pending_neutral_tts.clear()
        return prefix + speech_text

    async def submit_text_delta(self, delta: str, emotion: str):
        self._submit(self.streaming_splitter.feed(delta, emotion=emotion), emotion)

    def _submit(self, segments, emotion):
        from app.domain.language_publication import is_neutral_data_fragment

        for segment in segments:
            delivered = segment
            if is_ignorable_non_speech_segment(segment.text):
                continue
            if contains_leak(segment.text):
                delivered = Segment(
                    segment.id,
                    _LEAK_FALLBACK,
                    "neutral",
                )
                self.pending_neutral_tts.clear()
            elif should_hard_reject_tts_source(segment.text):
                while self.pending_neutral_tts:
                    label = Segment(
                        len(self.streamed_segments), self.pending_neutral_tts.pop(0), emotion
                    )
                    self.streamed_segments.append(label)
                    self.segment_pipeline.submit(label)
            else:
                prepared = prepare_tts_text(segment.text)
                if prepared.error is not None:
                    if prepared.error in {
                        AudioErrorCode.EMPTY_TEXT,
                        AudioErrorCode.ACTION_ONLY,
                    }:
                        continue
                    if (
                        prepared.error is AudioErrorCode.INVALID_LANGUAGE
                        and is_neutral_data_fragment(segment.text)
                    ):
                        self.pending_neutral_tts.append(segment.text)
                        continue
                    if (
                        prepared.error is AudioErrorCode.INVALID_LANGUAGE
                        and not _is_publishable_japanese(segment.text)
                    ):
                        continue
                merged = self._flush_neutral_prefix(delivered.text)
                if merged != delivered.text:
                    delivered = Segment(
                        delivered.id, merged, delivered.emotion
                    )
            delivered = Segment(
                len(self.streamed_segments),
                delivered.text,
                delivered.emotion,
            )
            self.streamed_segments.append(delivered)
            self.segment_pipeline.submit(delivered)

    async def finish(self, session, send_queue, epoch, final_text, final_emotion,
                     user_msg, turn_provider, turn_identity_mode):
        if session.protocol_version >= 2 and self.segment_pipeline is not None:
            self._submit(self.streaming_splitter.finish(), final_emotion)
            while self.pending_neutral_tts:
                label = self.pending_neutral_tts.pop(0)
                tail = Segment(len(self.streamed_segments), label, final_emotion)
                self.streamed_segments.append(tail)
                self.segment_pipeline.submit(tail)
            if not self.streamed_segments:
                recovery = "ごめん。応答を正しく生成できなかった。もう一度試して。"
                recovery_emotion = "disappointed"
                recovery_segment = Segment(0, recovery, recovery_emotion)
                self.streamed_segments.append(recovery_segment)
                self.segment_pipeline.submit(recovery_segment)
                print(
                    f"[Recovery] empty v2 turn forced recovery segment "
                    f"(len={len(recovery)})",
                    flush=True,
                )
            self.segment_count = len(self.streamed_segments)
            await self.segment_pipeline.finish(segment_count=self.segment_count, emit_completed=False)
            self.full_ja_text = "".join(segment.text for segment in self.streamed_segments)
            self.history_translation = self.segment_pipeline.translation_text
            self.needs_translation_repair = self.segment_pipeline.has_translation_errors
        elif session.client_type == "voice" and (session.turn is None or not session.turn.hidden):
            self.full_ja_text = await _dispatch_streaming_voice_tts(session, final_text, final_emotion, send_queue, epoch)
        else:
            self.full_ja_text = await _dispatch_tts_sentences(session, final_text, final_emotion, send_queue, epoch)

        self.history_content = f"[EMO:{final_emotion}] {self.full_ja_text}" if self.full_ja_text.strip() else self.full_ja_text

        if self.full_ja_text.strip() and session.protocol_version < 2:
            try:
                self.history_translation = await translate_with_provider(
                    turn_provider,
                    self.full_ja_text,
                    session.api_key,
                    context=_build_translation_context(
                        emotion_tag=final_emotion,
                        identity_mode=turn_identity_mode,
                        user_turn=user_msg,
                    ) or None,
                )
            except Exception as exc:
                print(
                    f"[Translation] unavailable; chat continues ({type(exc).__name__})",
                    flush=True,
                )
                self.history_translation = ""


class TurnState:
    def __init__(self, session, user_msg, send_queue, epoch, attachment_ids):
        self.session = session
        self.user_msg = user_msg
        self.send_queue = send_queue
        self.epoch = epoch
        self.attachment_ids = attachment_ids
        self.delivery = TurnDelivery()
        self.conversation_id = None
        self.expected_erasure = 0
        self.turn_worldline = session.worldline
        self.user_message_id = None
        self.user_row = None
        self.assistant_message_id = None
        self.interrupted_history_settled = False
        self.turn_provider = None

    async def receive(self, start_turn_deadline) -> bool:
        session, send_queue, epoch = self.session, self.send_queue, self.epoch
        if session.erasure_pending:
            await send_queue.put((epoch, {'type': 'error', 'message': '正在清空会话，请稍后再试。'}))
            return False
        self.turn_id = session.active_turn_id or str(uuid4())
        session.active_turn_id = self.turn_id
        if session.turn is None:
            await _bind_turn_conversation(session)
        self.conversation_id = session.conversation_id
        from app.services.model_usage import set_chat_context

        set_chat_context(self.turn_worldline, self.conversation_id)
        self.turn_api_key = session.api_key
        self.turn_identity_mode = getattr(session, "identity_mode", None)
        try:
            registered_provider = provider_registry.snapshot(
                session.provider_id,
                session.model,
            )
        except (KeyError, ModelUnavailableError):
            await send_queue.put((epoch, {
                "type": "error",
                "code": "model_unavailable",
                "recoverable": True,
                "message": "所选模型当前不可用，请刷新模型列表或选择其他模型。",
            }))
            return False
        self.turn_provider = ProviderSnapshot(
            provider_id=registered_provider.provider_id,
            model_id=registered_provider.model_id,
            capabilities=registered_provider.capabilities,
            adapter=(
                deepseek_service
                if registered_provider.provider_id == "deepseek"
                else registered_provider.adapter
            ),
            credential_required=registered_provider.credential_required,
            base_url_configurable=registered_provider.base_url_configurable,
            context_window=registered_provider.context_window,
            max_output_tokens=registered_provider.max_output_tokens,
            temperature=session.temperature,
            reasoning_effort=model_catalog.normalize_control(
                registered_provider.provider_id,
                registered_provider.model_id,
                session.reasoning_effort,
                getattr(registered_provider.adapter, "base_url", None),
            ),
        )
        self.turn_provider.require(ProviderTask.CHAT)
        content_epoch = await models.get_conversation_content_epoch(
            session.session_id, self.turn_worldline, self.conversation_id,
        )
        if content_epoch != session.content_epoch:
            await session.reload_history()
            if self.pending_user is not None:
                session.append_message(self.pending_user)
                self.pending_user = session._history[-1]
            session.content_epoch = content_epoch
        self.expected_erasure = await history_erasure_cursor(self.turn_worldline, session.session_id, self.conversation_id)
        self.active_history = session.history
        if session.protocol_version >= 2:
            await self.delivery.start(
                session, send_queue, epoch, self.turn_id, self.conversation_id,
                self.user_msg, self.turn_provider, self.turn_identity_mode, start_turn_deadline,
            )
        if session.protocol_version < 2:
            start_turn_deadline()
        await send_queue.put((epoch, {
            "type": "status",
            "dsk": "thinking",
            "state": "thinking",
            "tts": "idle"
        }))
        return True

    async def prepare_context(self):
        session, user_msg = self.session, self.user_msg
        now = datetime.now()
        session.turn_now_local = now.astimezone() if now.tzinfo is None else now
        session.turn_previous_user_at = await _previous_user_interaction(session)
        session.turn_compiled_prompt = None
        session.system_prompt = await compile_for_session(session, user_msg, provider=self.turn_provider)
        self.compiled_prompt = session.turn_compiled_prompt
        save_kwargs: dict = {
            "worldline": session.worldline,
            "turn_id": self.turn_id,
            "revision": session.revision,
            "conversation_id": self.conversation_id,
        }
        if self.attachment_ids:
            save_kwargs["attachment_ids"] = self.attachment_ids
        self.user_row = asyncio.ensure_future(models.save_message(
            session.session_id,
            "user",
            user_msg,
            **save_kwargs,
        ))
        self.user_message_id = await asyncio.shield(self.user_row)
        if self.pending_user is not None:
            self.pending_user["id"] = int(self.user_message_id)

    async def enqueue_memory(self, turn_record):
        session, user_msg = self.session, self.user_msg
        from app.services.memory_v11.jobs import enqueue_memory_job
        if user_msg.strip():
            try:
                provider_id = getattr(self.turn_provider, "provider_id", None) or "deepseek"
                model_id = getattr(self.turn_provider, "model_id", None) or ""
                await enqueue_memory_job(
                    session_id=session.session_id,
                    worldline=session.worldline,
                    conversation_id=self.conversation_id,
                    identity_mode=getattr(session, "identity_mode", "okabe"),
                    source_message_id=int(self.user_message_id),
                    provider_id=str(provider_id),
                    model_id=str(model_id),
                )
            except Exception as exc:
                logger.warning(
                    "[MemoryV11] enqueue failed (%s); chat continues",
                    type(exc).__name__,
                )
        try:
            from app.services.memory_v11.diary_generation import (
                sync_conversation_diary_windows,
            )

            await sync_conversation_diary_windows(
                session_id=session.session_id,
                identity_mode=turn_record.snapshot.identity_mode,
                worldline=self.turn_worldline,
                conversation_id=self.conversation_id,
                through_message_id=self.assistant_message_id,
            )
        except Exception as exc:
            logger.warning(
                "[MemoryV11] diary window sync failed (%s); chat continues",
                type(exc).__name__,
            )

    async def persist(self, final_emotion, outbound, turn_record, turn_deadline, report_history_saved):
        session, user_msg = self.session, self.user_msg
        send_queue, epoch, delivery = self.send_queue, self.epoch, self.delivery
        if session.conversation_id == self.conversation_id:
            if delivery.full_ja_text.strip():
                async with conversation_admission(self.turn_worldline, session.session_id, self.conversation_id):
                    if (
                        session.worldline == self.turn_worldline and session.conversation_id == self.conversation_id
                        and await history_erasure_cursor(
                            self.turn_worldline, session.session_id, self.conversation_id,
                        ) == self.expected_erasure
                    ):
                        self.assistant_message_id = await models.save_message(
                            session.session_id, "assistant", delivery.history_content, worldline=self.turn_worldline,
                            turn_id=self.turn_id, revision=session.revision, conversation_id=self.conversation_id,
                            translation=delivery.history_translation or None,
                        )
                        if self.assistant_message_id is not None and outbound.lookups:
                            delivery.turn_sheets = await sheets.store(
                                self.turn_worldline, session.session_id, self.conversation_id,
                                int(self.assistant_message_id), outbound.sources(),
                            )
                if self.assistant_message_id is None:
                    self.interrupted_history_settled = True
                    if delivery.segment_pipeline is not None:
                        await delivery.segment_pipeline.cancel(reason="superseded_generation")
                    await send_queue.put((epoch, {"type": "status", "dsk": "idle", "state": "done", "tts": "idle"}))
                    return
                if (delivery.turn_audio is not None and delivery.segment_pipeline is not None
                        and (session.turn is None or not session.turn.hidden)):
                    staged_segments = delivery.turn_audio.complete_segments(
                        voice_stopped=bool(
                            getattr(delivery.segment_pipeline, "_voice_stopped", False)
                            or session.voice_stopped_turn_id == self.turn_id
                        ),
                        tts_enabled=bool(session.enable_tts),
                    )
                    if staged_segments:
                        try:
                            from app.services.voice_cache import archive_audio

                            await archive_audio(
                                worldline=self.turn_worldline,
                                session_id=session.session_id,
                                conversation_id=self.conversation_id,
                                message_id=int(self.assistant_message_id),
                                expected_erasure=self.expected_erasure,
                                segments=staged_segments,
                                source="original",
                            )
                        except Exception as exc:
                            logger.warning("[VoiceCache] archive failed (%s); chat continues", type(exc).__name__)
                session.append_message(
                    {
                        "role": "assistant",
                        "content": delivery.history_content,
                        "id": int(self.assistant_message_id),
                    }
                )
                if isinstance(self.user_message_id, int) and self.user_message_id > 0:
                    _schedule_background_task(session, self.enqueue_memory(turn_record))
            else:
                session.append_message({"role": "assistant", "content": delivery.history_content, "id": None})

            from app.services.conversations import conversation_service

            conversation_service.schedule_auto_title(
                self.conversation_id,
                session.session_id,
                session.worldline,
                user_text=user_msg,
                assistant_text=delivery.history_content,
                api_key=session.api_key,
                provider_snapshot=self.turn_provider,
                expected_erasure=self.expected_erasure,
            )

        await self.complete(final_emotion, turn_record, turn_deadline, report_history_saved)

    async def complete(self, final_emotion, turn_record, turn_deadline, report_history_saved):
        session, user_msg = self.session, self.user_msg
        send_queue, epoch, delivery = self.send_queue, self.epoch, self.delivery
        if delivery.history_translation and session.protocol_version < 2:
            await send_queue.put((epoch, {
                "type": "translation",
                "content": delivery.history_translation
            }))

        slot_entry = session.slot_entry
        if slot_entry is not None and self.assistant_message_id is not None:
            slot_entry.replied = True
        await send_queue.put((epoch, {
            "type": "status",
            "dsk": "idle",
            "state": "done",
            "tts": "idle"
        }))

        if delivery.segment_pipeline is not None:
            if (self.assistant_message_id is not None and delivery.full_ja_text.strip()
                    and session.current_epoch == epoch
                    and session.conversation_id == self.conversation_id):
                from app.services.memory_v11.events import referenced_items_for_turn
                delivery.referenced_items = await referenced_items_for_turn(
                    (session.session_id, self.turn_worldline, turn_record.snapshot.identity_mode),
                    session.turn_compiled_prompt or self.compiled_prompt,
                    turn_record.sent_recall_fact_ids,
                )
            await delivery.segment_pipeline.complete(segment_count=delivery.segment_count)
            self.interrupted_history_settled = True
            if self.assistant_message_id is not None and not delivery.completion_delivered:
                await report_history_saved()

        if (
            delivery.needs_translation_repair
            and self.assistant_message_id is not None
            and delivery.full_ja_text.strip()
        ):
            async def translate_whole_turn(text: str) -> str:
                return await translate_with_provider(
                    self.turn_provider,
                    text,
                    self.turn_api_key,
                    context=_build_translation_context(
                        emotion_tag=final_emotion,
                        identity_mode=self.turn_identity_mode,
                        user_turn=user_msg,
                    ) or None,
                )

            _schedule_background_task(
                session,
                repair_turn_translation(
                    session,
                    text=delivery.full_ja_text,
                    message_id=self.assistant_message_id,
                    conversation_id=self.conversation_id,
                    worldline=self.turn_worldline,
                    turn_id=self.turn_id,
                    generation=epoch,
                    send_queue=send_queue,
                    translate=translate_whole_turn,
                    deadline=turn_deadline,
                ),
            )

        session.turn_provider = self.turn_provider
        if session.turn is not None:
            session.turn.provider = self.turn_provider


async def processor_loop(
    session: SessionState,
    user_msg: str,
    send_queue: asyncio.Queue,
    epoch: int,
    *,
    attachment_ids: tuple[str, ...] = (),
):
    session.is_busy = True
    turn = TurnState(session, user_msg, send_queue, epoch, attachment_ids)
    delivery = turn.delivery
    turn_failed = False
    turn_loop = asyncio.get_running_loop()
    processor_task = asyncio.current_task()
    deadline_handle = None
    turn_deadline = None
    deadline_expired = False

    def expire_turn() -> None:
        nonlocal deadline_expired
        deadline_expired = True
        processor_task.cancel()

    def start_turn_deadline() -> None:
        nonlocal deadline_handle, turn_deadline
        turn_deadline = turn_loop.time() + TURN_TIMEOUT_SECONDS
        deadline_handle = turn_loop.call_at(turn_deadline, expire_turn)

    async def stored_user_row() -> int | None:
        if turn.user_message_id is None and turn.user_row is not None:
            await _await_despite_cancels(turn.user_row)
            if not turn.user_row.cancelled() and turn.user_row.exception() is None:
                turn.user_message_id = turn.user_row.result()
            else:
                turn.user_message_id = await _find_turn_row(session, turn.turn_worldline, turn.conversation_id, turn.turn_id)
        return turn.user_message_id if isinstance(turn.user_message_id, int) and turn.user_message_id > 0 else None

    async def settle_interrupted_history() -> None:
        if await stored_user_row() is None:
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
                ):
                    break
            else:
                await send_queue.put((epoch, _NOTICE_FAILED))
        await report_history_saved()

    async def report_history_saved() -> None:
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

    turn.pending_user = session._history[-1] if session._history else None
    if turn.pending_user is not None and (
        turn.pending_user.get("role") != "user" or turn.pending_user.get("content") != user_msg
        or turn.pending_user.get("id") is not None
    ):
        turn.pending_user = None
    try:
        if not await turn.receive(start_turn_deadline):
            return
        await turn.prepare_context()
        from app.services.turn_events import TurnModeState
        from app.services.turn_tool_orchestrator import (
            TurnExecutionRecord,
            apply_unsupported_combo,
            apply_v11_tool_batch,
            build_v11_web_evidence_context,
            generate_with_retrieval_router,
            plan_first_round_tools,
            prepare_second_round_payload,
            refresh_candidates_for_send,
            route_native_retrieval,
            should_route_retrieval,
            snapshot_from_session,
            tool_status_payload,
            unsupported_failsoft_history,
        )

        async def report_tool(name: str) -> None:
            await send_queue.put((epoch, {
                "type": "status",
                "dsk": "thinking",
                "state": "thinking",
                "tts": "idle",
                **tool_status_payload(name),
            }))

        prepared_attachments = await build_attachment_history(
            turn.active_history,
            worldline=turn.turn_worldline,
            conversation_id=turn.conversation_id,
            provider_id=turn.turn_provider.provider_id,
            model_id=turn.turn_provider.model_id,
            base_url=getattr(turn.turn_provider.adapter, "base_url", None),
            fallback_deepseek_key=turn.turn_api_key if turn.turn_provider.provider_id == "deepseek" else None,
            current_user_message_id=int(turn.user_message_id) if isinstance(turn.user_message_id, int) and turn.user_message_id > 0 else None,
            current_attachment_ids=attachment_ids,
            on_ocr_start=lambda: report_tool("ocr"),
        )
        if prepared_attachments.vision_degraded:
            await send_queue.put((epoch, {
                "type": "status",
                "dsk": "thinking",
                "state": "thinking",
                "tts": "idle",
                "notice": VISION_DEGRADED_NOTICE,
                "reason": "vision_degraded",
            }))
        model_history = prepared_attachments.history

        request_builder = provider_message_builder(turn.turn_provider.adapter)
        turn_input_budget, _ = effective_request_budget(turn.turn_provider)

        def second_round_builder(history, summary, system):
            return request_builder([*history, turn_tail_message(session, history)], summary, system)

        turn_record = TurnExecutionRecord(
            snapshot=snapshot_from_session(session, turn.turn_provider),
            injected_fact_ids=getattr(session, "turn_injected_fact_ids", ()),
        )
        session.turn_execution = turn_record
        outbound = TurnOutbound(user_msg, execute_tool_call)
        outbound_blocked_by_attachment = prepared_attachments.has_external_data or (
            bool(turn.conversation_id) and await attachments.conversation_has_bound(turn.turn_worldline, turn.conversation_id)
        )
        if outbound_blocked_by_attachment:
            outbound.close()
        idle = not should_route_retrieval(user_msg)
        search_on = search_service.is_enabled() and not outbound_blocked_by_attachment
        forced_search = should_force_search(without_links(user_msg))
        direct_lookup = search_on and not idle and (forced_search or bool(outbound.asked_links))
        tool_plan = plan_first_round_tools(
            force_search=direct_lookup,
            provider_id=turn.turn_provider.provider_id,
            adapter_kind=type(turn.turn_provider.adapter).__name__,
            web=search_on,
        )
        turn_record.tool_plan_status = tool_plan.status
        turn_record.tool_plan_reason = tool_plan.reason
        native = (
            tool_plan.status != "unsupported"
            and turn.turn_provider.reasoning_effort not in {"none", "disabled"}
            and model_catalog.uses_native_reasoning(
                turn.turn_provider.provider_id, turn.turn_provider.model_id,
                getattr(turn.turn_provider.adapter, "base_url", None),
            )
        )
        tools_to_use = tool_choice_to_use = None
        can_search = can_recall = False
        if native:
            can_search = outbound.can_search()
            can_recall = turn.compiled_prompt is not None and not turn.compiled_prompt.resident_complete
        else:
            if tool_plan.status == "unsupported":
                notice = apply_unsupported_combo(
                    turn_record, reason=tool_plan.reason or "undeclared_combo"
                )
                model_history = unsupported_failsoft_history(model_history, notice)
                await send_queue.put((epoch, {
                    "type": "status",
                    "dsk": "thinking",
                    "state": "thinking",
                    "tts": "idle",
                    "notice": "Amadeus memory tools unsupported for this provider.",
                    "reason": notice.diagnostics.get("reason") or "undeclared_combo",
                }))
            elif not idle:
                tools_to_use = first_round_web_tools(
                    tool_plan.tools, search=outbound.can_search(), read=outbound.can_read_links()
                )
                tool_choice_to_use = "auto"

        reported = 0

        async def report_refusals(asked: bool) -> None:
            nonlocal reported
            for refusal in outbound.refusals[reported:]:
                if asked or refusal.reason not in REPORTED_ONLY_WHEN_ASKED:
                    await send_queue.put((epoch, refusal_status(refusal)))
            reported = len(outbound.refusals)

        async def web_call(name: str, arguments) -> str | None:
            body = await outbound.run(name, arguments)
            await report_refusals(asked=False)
            return body

        search_guard = (
            block_outbound_search("attachment_context")
            if outbound_blocked_by_attachment
            else nullcontext()
        )
        with search_guard:
            if direct_lookup:
                lookups = [("web_fetch", {"url": link}) for link in outbound.asked_links]
                if forced_search:
                    lookups.append(("web_search", {"query": user_msg}))
                for name, arguments in lookups:
                    await report_tool(name)
                    body = await outbound.run(name, arguments)
                    if body is not None:
                        turn_record.web_results.append((arguments.get("query") or arguments["url"], body))
                await report_refusals(asked=True)
                outbound.close()
                if turn_record.web_results:
                    model_history = build_v11_web_evidence_context(model_history, list(turn_record.web_results))
            direct_results = len(turn_record.web_results)

            async def generate(on_text_delta):
                text, emotion, calls, found = await get_clean_text_stream(
                    active_history=model_history,
                    memory_summary="",
                    session=session,
                    tools=tools_to_use,
                    tool_choice=tool_choice_to_use,
                    default_emotion=session.last_assistant_emotion,
                    on_text_delta=on_text_delta,
                    provider_snapshot=turn.turn_provider,
                    mode_state=TurnModeState() if native else turn_record.mode_state,
                )
                return text, emotion, calls if tools_to_use is not None else {}, found

            publish = delivery.submit_text_delta if session.protocol_version >= 2 else None
            route_search = can_search and not direct_lookup
            route_links = tuple(outbound.links) if native and not direct_lookup and outbound.can_read_links() else ()
            if native and (route_search or can_recall or route_links) and not idle:
                route = route_native_retrieval(
                    turn.turn_provider, turn.turn_api_key, user_msg, turn.active_history,
                    can_search=route_search, can_recall=can_recall, links=route_links,
                )
                generation = await generate_with_retrieval_router(route, generate, publish)
            else:
                generation = await generate(publish)
            final_text, final_emotion, merged_tool_calls, emo_tag_found = generation
            print(f"[DEBUG] processor_loop: final_emotion='{final_emotion}' has_tool_call={bool(merged_tool_calls)} emo_tag_found={emo_tag_found}", flush=True)

            if merged_tool_calls:
                calls = [
                    tc for tc in merged_tool_calls.values()
                    if not (
                        outbound_blocked_by_attachment
                        and str((tc.get("function") or {}).get("name") or "") in {"web_search", "web_fetch"}
                    )
                ]
                if not calls:
                    merged_tool_calls = {}
            if merged_tool_calls:
                call_names = []
                for tc in calls:
                    call_names.append(str((tc.get("function") or {}).get("name") or "unknown_tool"))
                shown = []
                for name in call_names:
                    if name in shown:
                        continue
                    shown.append(name)
                    await report_tool(name)

                turn_record.raw_calls = calls
                if turn_record.mode_state.late_tool_calls:
                    turn_record.late_tool_call = True
                outcome = await apply_v11_tool_batch(
                    record=turn_record,
                    session=session,
                    provider=turn.turn_provider,
                    calls=calls,
                    web_executor=web_call,
                    cancelled=bool(getattr(session, "erasure_pending", False)),
                )
                outbound.close()
                recall_result = outcome.recall_result
                extra_web = turn_record.web_results[direct_results:]
                if recall_result is not None:
                    payload = prepare_second_round_payload(
                        model_history,
                        recall_result,
                        extra_web or None,
                        system_prompt=_request_system_prompt(session, model_history, None, 0),
                        message_builder=second_round_builder,
                        input_budget=turn_input_budget,
                    )
                    turn_record.dropped_history_messages = max(
                        turn_record.dropped_history_messages, payload.dropped_history_messages,
                    )
                    if payload.result is not None:
                        turn_record.recall_result = payload.result
                        turn_record.ranked_items = list(payload.result.ranked_items or [])
                    tool_context = payload.history
                elif turn_record.web_results:
                    tool_context = build_v11_web_evidence_context(
                        model_history,
                        list(extra_web),
                    )
                else:
                    tool_context = build_tool_result_context(model_history)

                async def _refresh_candidate_history(_attempt: int):
                    if recall_result is None:
                        return None
                    refreshed = await refresh_candidates_for_send(
                        turn_record, session, turn.turn_provider
                    )
                    refreshed_payload = prepare_second_round_payload(
                        model_history,
                        refreshed,
                        extra_web or None,
                        system_prompt=_request_system_prompt(session, model_history, None, _attempt),
                        message_builder=second_round_builder,
                        input_budget=turn_input_budget,
                    )
                    turn_record.sent_recall_result = refreshed_payload.result
                    return refreshed_payload.history

                final_text, final_emotion, _, emo_tag_found = await get_clean_text_stream(
                    active_history=tool_context,
                    memory_summary="",
                    session=session,
                    tools=None,
                    tool_choice=None,
                    default_emotion=session.last_assistant_emotion,
                    on_text_delta=publish,
                    provider_snapshot=turn.turn_provider,
                    mode_state=TurnModeState(),
                    before_send=_refresh_candidate_history if recall_result is not None else None,
                )

        allowed = get_session_allowed_emotions(session)
        if emo_tag_found:
            session.consecutive_no_emo_tags = 0
            if final_emotion in allowed:
                session.last_assistant_emotion = final_emotion
        else:
            session.consecutive_no_emo_tags += 1
            if session.consecutive_no_emo_tags >= 2:
                session.last_assistant_emotion = "neutral"
            elif final_emotion in allowed:
                session.last_assistant_emotion = final_emotion

        await delivery.finish(session, send_queue, epoch, final_text, final_emotion,
                              user_msg, turn.turn_provider, turn.turn_identity_mode)
        if deadline_handle is not None:
            deadline_handle.cancel()
        await turn.persist(final_emotion, outbound, turn_record, turn_deadline, report_history_saved)
    except (asyncio.CancelledError, ProviderStallError) as exc:
        upstream_timeout = deadline_expired or isinstance(exc, ProviderStallError)
        if deadline_handle is not None:
            deadline_handle.cancel()
        if deadline_expired:
            processor_task.uncancel()
        if not turn.interrupted_history_settled and turn.user_row is not None and turn.conversation_id:
            turn.interrupted_history_settled = True
            await _await_despite_cancels(_schedule_background_task(session, settle_interrupted_history()))
        if delivery.segment_pipeline is not None:
            await delivery.segment_pipeline.cancel(reason=None)
        tts_manager.cancel_pending(session.tts_key)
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
            if deadline_handle is not None:
                deadline_handle.cancel()
            if not turn.interrupted_history_settled and turn.user_row is not None and turn.conversation_id:
                await settle_interrupted_history()
            if turn_failed and turn.user_message_id is None and session.turn is not None:
                session.turn.reason = "failed"
            if session.active_segment_pipeline is delivery.segment_pipeline:
                session.active_segment_pipeline = None
        finally:
            session.is_busy = False
