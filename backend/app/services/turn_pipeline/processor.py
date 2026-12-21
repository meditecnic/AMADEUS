import asyncio
import base64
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
from app.services import sheets
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import history_erasure_cursor
from app.services.diagnostics import diagnostic_runtime
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.prompt_compiler import bind_turn_prep_dbs, compile_for_session
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.provider_runtime import deepseek_service, provider_registry
from app.services.search import search_service
from app.services.tts_queue import TTSServiceError, tts_manager, tts_speech_surface
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.language_gate import (
    _LEAK_FALLBACK,
    _is_publishable_japanese,
)
from app.services.turn_pipeline.lifecycle import TurnLifecycle
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.requests import TurnRequests
from app.services.turn_pipeline.routing import execute_tool_call, should_force_search
from app.services.turn_pipeline.session_state import (
    SessionState,
    get_session_allowed_emotions,
)
from app.services.turn_pipeline.translation import (
    _build_translation_context,
    repair_turn_translation,
    translate_with_provider,
)
from app.services.turn_pipeline.tts_delivery import (
    _dispatch_streaming_voice_tts,
    _dispatch_tts_sentences,
)
from app.services.turn_tool_orchestrator import effective_request_budget

# Normal turns finish far sooner; one provider read already allows 120 seconds.
TURN_TIMEOUT_SECONDS = 300.0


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


async def _previous_user_interaction(session: SessionState, before_id=None, *, db=None) -> datetime | None:
    owns_connection = db is None
    if db is None:
        db = await get_db(session.worldline, "history")
    try:
        cursor = await db.execute(
            """SELECT m.created_at FROM messages AS m
               JOIN conversations AS c ON c.id = m.conversation_id
               WHERE m.session_id = ? AND c.identity_mode = ?
                     AND m.role = 'user' AND (? IS NULL OR m.id < ?)
               ORDER BY m.id DESC LIMIT 1""",
            (session.session_id, session.identity_mode, before_id, before_id),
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
        if owns_connection:
            await db.close()


async def _bind_turn_conversation(session: SessionState, *, history_db=None) -> None:
    from app.db import normalize_identity_mode
    from app.services.conversations import ConversationNotFound, conversation_service

    if session.conversation_id is None:
        draft_mode = normalize_identity_mode(
            session.default_identity_mode or session.identity_mode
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
                db=history_db,
            )
            session.identity_mode = normalize_identity_mode(owned.get("identity_mode"))
        except ConversationNotFound:
            session.identity_mode = normalize_identity_mode(session.identity_mode)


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
        self.pending_neutral_tts: list[str] = []
        self.full_ja_text = ""
        self.history_content = ""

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
                else session.last_assistant_emotion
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

        self.pending_neutral_tts.clear()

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
            if not self.streamed_segments and session.turn and session.turn.replacement:
                session.turn.reason = "failed"
                await self.segment_pipeline.cancel(reason=None)
                return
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
        self.current_image_ids = []
        self.delivery = TurnDelivery()
        self.conversation_id = None
        self.expected_erasure = 0
        self.turn_worldline = session.worldline
        self.user_message_id = None
        self.user_row = None
        self.assistant_message_id = None
        self.interrupted_history_settled = False
        self.turn_provider = None
        self.turn_id = None
        self.turn_api_key = None
        self.turn_identity_mode = None
        self.active_history = []
        self.compiled_prompt = None
        self.pending_user = None
        self._prep_history_db = None
        self._prep_memory_db = None

    async def _ensure_prep_dbs(self) -> tuple:
        if self._prep_history_db is None and self._prep_memory_db is None:
            results = await asyncio.gather(
                get_db(self.turn_worldline, "history"),
                get_db(self.turn_worldline, "memory"),
                return_exceptions=True,
            )
            if not isinstance(results[0], BaseException):
                self._prep_history_db = results[0]
            if not isinstance(results[1], BaseException):
                self._prep_memory_db = results[1]
            for res in results:
                if isinstance(res, BaseException):
                    await self.close_prep_dbs()
                    raise res
        else:
            if self._prep_history_db is None:
                self._prep_history_db = await get_db(self.turn_worldline, "history")
            if self._prep_memory_db is None:
                self._prep_memory_db = await get_db(self.turn_worldline, "memory")
        return self._prep_history_db, self._prep_memory_db

    async def close_prep_dbs(self) -> None:
        hdb, mdb = self._prep_history_db, self._prep_memory_db
        self._prep_history_db = None
        self._prep_memory_db = None
        try:
            if hdb is not None:
                await hdb.close()
        finally:
            if mdb is not None:
                await mdb.close()

    async def receive(self, start_turn_deadline) -> bool:
        session, send_queue, epoch = self.session, self.send_queue, self.epoch
        if session.erasure_pending:
            await send_queue.put((epoch, {'type': 'error', 'message': '正在清空会话，请稍后再试。'}))
            return False
        self.turn_id = session.active_turn_id or str(uuid4())
        session.active_turn_id = self.turn_id
        history_db, memory_db = await self._ensure_prep_dbs()
        try:
            if session.turn is None:
                await _bind_turn_conversation(session, history_db=history_db)
            self.conversation_id = session.conversation_id
            from app.services.model_usage import set_chat_context

            set_chat_context(self.turn_worldline, self.conversation_id)
            self.turn_api_key = session.api_key
            self.turn_identity_mode = session.identity_mode
            try:
                registered_provider = provider_registry.snapshot(
                    session.provider_id,
                    session.model,
                )
            except (KeyError, ModelUnavailableError):
                await self.close_prep_dbs()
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
            content_epoch, erasure_cursor = await asyncio.gather(
                models.get_conversation_content_epoch(
                    session.session_id,
                    self.turn_worldline,
                    self.conversation_id,
                    db=history_db,
                ),
                history_erasure_cursor(
                    self.turn_worldline,
                    session.session_id,
                    self.conversation_id,
                    db=memory_db,
                ),
            )
            if content_epoch != session.content_epoch:
                if session.turn and session.turn.replacement:
                    await self.close_prep_dbs()
                    return False
                await session.reload_history()
                if self.pending_user is not None:
                    session.append_message(self.pending_user)
                    self.pending_user = session._history[-1]
                session.content_epoch = content_epoch
            self.expected_erasure = erasure_cursor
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
        except BaseException:
            await self.close_prep_dbs()
            raise

    async def prepare_context(self):
        session, user_msg = self.session, self.user_msg
        now = datetime.now()
        session.turn_now_local = now.astimezone() if now.tzinfo is None else now
        target = session.turn.replacement if session.turn else None
        history_db, memory_db = await self._ensure_prep_dbs()
        try:
            session.turn_previous_user_at = await _previous_user_interaction(
                session,
                target.user_id if target else None,
                db=history_db,
            )
            session.turn_compiled_prompt = None
            with bind_turn_prep_dbs(
                self.turn_worldline,
                memory_db=memory_db,
                history_db=history_db,
            ):
                session.system_prompt = await compile_for_session(
                    session,
                    user_msg,
                    provider=self.turn_provider,
                )
            self.compiled_prompt = session.turn_compiled_prompt
        finally:
            await self.close_prep_dbs()
        if target:
            self.user_message_id = target.user_id
            return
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

    def requests(self) -> TurnRequests:
        return TurnRequests(
            self, execute_tool_call=execute_tool_call, should_force_search=should_force_search,
            get_clean_text_stream=get_clean_text_stream, effective_request_budget=effective_request_budget,
            search_service=search_service, model_catalog=model_catalog,
        )

    async def enqueue_memory(self, turn_record):
        session, user_msg = self.session, self.user_msg
        from app.services.memory_v11.jobs import enqueue_memory_job
        if user_msg.strip() and not (session.turn and session.turn.replacement):
            try:
                provider_id = (
                    self.turn_provider.provider_id if self.turn_provider is not None else None
                ) or "deepseek"
                model_id = (
                    self.turn_provider.model_id if self.turn_provider is not None else None
                ) or ""
                await enqueue_memory_job(
                    session_id=session.session_id,
                    worldline=session.worldline,
                    conversation_id=self.conversation_id,
                    identity_mode=session.identity_mode,
                    source_message_id=int(self.user_message_id),
                    provider_id=str(provider_id),
                    model_id=str(model_id),
                )
            except Exception as exc:
                logger.warning(
                    "[MemoryV11] enqueue failed (%s); chat continues",
                    type(exc).__name__,
                )
        await self.sync_diary_windows(turn_record.snapshot.identity_mode)

    async def sync_diary_windows(self, identity_mode):
        try:
            from app.services.memory_v11.diary_generation import (
                sync_conversation_diary_windows,
            )

            await sync_conversation_diary_windows(
                session_id=self.session.session_id,
                identity_mode=identity_mode,
                worldline=self.turn_worldline,
                conversation_id=self.conversation_id,
                through_message_id=self.assistant_message_id,
            )
        except Exception as exc:
            logger.warning(
                "[MemoryV11] diary window sync failed (%s); chat continues",
                type(exc).__name__,
            )

    async def archive_voice(self):
        session, delivery = self.session, self.delivery
        if (delivery.turn_audio is not None and delivery.segment_pipeline is not None
                and (session.turn is None or not session.turn.hidden)):
            staged_segments = delivery.turn_audio.complete_segments(
                voice_stopped=bool(
                    delivery.segment_pipeline.voice_stopped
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
                            delivered_image_ids=self.current_image_ids,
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
                await self.archive_voice()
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


def _update_emotion(session, final_emotion, emo_tag_found):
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


async def processor_loop(
    session: SessionState,
    user_msg: str,
    send_queue: asyncio.Queue,
    epoch: int,
    *,
    attachment_ids: tuple[str, ...] = (),
):
    turn = TurnState(session, user_msg, send_queue, epoch, attachment_ids)
    lifecycle = TurnLifecycle(turn, TURN_TIMEOUT_SECONDS, tts_manager)
    async with lifecycle.run():
        try:
            if not await turn.receive(lifecycle.start_turn_deadline):
                return
            await turn.prepare_context()
        finally:
            await turn.close_prep_dbs()
        requests = turn.requests()
        await requests.prepare()
        final_text, final_emotion, emo_tag_found = await requests.generate()
        if session.turn and session.turn.replacement and not final_text.strip():
            await turn.delivery.segment_pipeline.cancel(reason=None)
            session.turn.reason = "failed"
            return
        _update_emotion(session, final_emotion, emo_tag_found)
        await turn.delivery.finish(
            session, send_queue, epoch, final_text, final_emotion,
            user_msg, turn.turn_provider, turn.turn_identity_mode,
        )
        lifecycle.stop_deadline()
        if session.turn and session.turn.replacement:
            from app.routers.conversations import commit_replacement

            if turn.delivery.full_ja_text.strip():
                await commit_replacement(turn, requests.outbound, lifecycle.report_history_saved)
                if turn.assistant_message_id:
                    await turn.archive_voice()
            return
        await turn.persist(
            final_emotion, requests.outbound, requests.turn_record,
            lifecycle.turn_deadline, lifecycle.report_history_saved,
        )
