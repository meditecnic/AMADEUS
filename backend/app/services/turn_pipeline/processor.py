import asyncio
import base64
from datetime import datetime, timezone
from functools import partial
from uuid import uuid4

from app import models
from app.db import get_db
from app.domain.language_publication import is_neutral_data_fragment
from app.domain.segments import (
    AudioErrorCode,
    IncrementalJapaneseSegmenter,
    Segment,
    SegmentPipeline,
    TransientSegmentError,
    TurnIdentity,
    prepare_tts_text,
)
from app.services import one_page, sheets, trial_options
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import history_erasure_cursor
from app.services.conversation_slots import registry
from app.services.diagnostics import diagnostic_runtime
from app.services.memory_v11.recall import MemoryScope
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.prompt_compiler import compile_for_session
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.provider_runtime import deepseek_service, provider_registry
from app.services.reply_cut import LastReply, ReplyCut, Started
from app.services.reply_ending import ReplyCutOff, ReplyEnding
from app.services.search import search_service
from app.services.sheets import RECALLED
from app.services.tts_queue import TTSServiceError, tts_manager, tts_speech_surface
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.lifecycle import TurnLifecycle
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.requests import TurnRequests
from app.services.turn_pipeline.routing import execute_tool_call
from app.services.turn_pipeline.session_state import (
    SessionState,
    TurnSendQueue,
    _TERMINAL_TYPES,
    get_session_allowed_emotions,
)
from app.services.web_outbound import Lookup
from app.services.turn_pipeline.translation import (
    _build_translation_context,
    finish_subtitles,
    repair_turn_translation,
    supports_batch_translation,
    translate_batch_with_provider,
    translate_with_provider,
)

# Normal turns finish far sooner; one provider read already allows 120 seconds.
TURN_TIMEOUT_SECONDS = 300.0



async def _previous_user_interaction(session: SessionState, before_id=None) -> datetime | None:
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
        await db.close()


async def _bind_turn_conversation(session: SessionState) -> None:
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
            )
            session.identity_mode = normalize_identity_mode(owned.get("identity_mode"))
        except ConversationNotFound:
            session.identity_mode = normalize_identity_mode(session.identity_mode)


async def process_queued_turn(
    session: SessionState,
    user_msg: str,
    send_queue: TurnSendQueue,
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
        self.streaming_splitter = None
        self.streamed_segments = []
        self.referenced_items = []
        self.turn_sheets = []
        self.pending_neutral_tts: list[str] = []
        self.full_ja_text = ""
        self.history_content = ""
        self.ending: ReplyEnding | None = None

    async def start(self, session, send_queue, epoch, turn_id, conversation_id,
                    user_msg, turn_provider, turn_identity_mode, start_turn_deadline):
        from app.services.voice_cache import TurnAudioRecorder

        turn_audio = TurnAudioRecorder(foreground=session.turn is None or session.turn.audible)
        self.turn_audio = turn_audio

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
                payload["sheets"] = [sheets.outward(sheet) for sheet in self.turn_sheets]
            if payload.get("type") == "turn.completed" and self.ending is not None:
                payload["ending"] = self.ending.as_dict()
            delivered = await send_queue.put((epoch, payload))
            if payload["type"] == "turn.completed":
                self.completion_delivered = delivered is not False
            if delivered is not False or payload["type"] == "segment.audio_error":
                turn_audio.on_event(event)
            elif payload["type"] in _TERMINAL_TYPES:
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

        async def translate_segment_batch(segments: list[Segment]) -> dict[int, str]:
            first_id = segments[0].id
            prior_ja = (
                [item.text for item in self.streamed_segments[:first_id]]
                if first_id > 0
                else None
            )
            emotions = {item.emotion for item in segments}
            shared_emotion = next(iter(emotions)) if len(emotions) == 1 else None
            context = _build_translation_context(
                emotion_tag=shared_emotion,
                identity_mode=turn_identity_mode,
                user_turn=user_msg,
                prior_ja=prior_ja,
            )
            items = [
                (item.id, item.text, None if shared_emotion is not None else item.emotion)
                for item in segments
            ]
            return await translate_batch_with_provider(
                turn_provider,
                items,
                session.api_key,
                context=context or None,
            )

        async def synthesize_segment(text: str, emotion: str) -> bytes:
            if session.turn is not None and not session.turn.audible:
                raise TTSServiceError(AudioErrorCode.DISPLAY_ONLY)
            if not session.enable_tts:
                raise TTSServiceError(AudioErrorCode.USER_DISABLED)
            prepared = prepare_tts_text(text)
            if prepared.error is AudioErrorCode.INVALID_LANGUAGE:
                raise TTSServiceError(AudioErrorCode.DISPLAY_ONLY)
            if prepared.error is not None:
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
            translate_batch=(
                translate_segment_batch
                if supports_batch_translation(turn_provider)
                else None
            ),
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

    async def submit_text_delta(self, delta: str, emotion: str):
        if self.streaming_splitter is not None:
            self._submit(self.streaming_splitter.feed(delta, emotion=emotion), emotion)

    def _submit(self, segments, emotion):
        for segment in segments:
            error = prepare_tts_text(segment.text).error
            if error in {AudioErrorCode.EMPTY_TEXT, AudioErrorCode.ACTION_ONLY}:
                continue
            text = segment.text
            if error is not AudioErrorCode.INVALID_LANGUAGE:
                text = "".join(self.pending_neutral_tts) + text
                self.pending_neutral_tts.clear()
            elif is_neutral_data_fragment(text):
                # A bare name or code is read together with the sentence after it.
                self.pending_neutral_tts.append(text)
                continue
            else:
                self._deliver_labels(emotion)
            self._deliver(text, segment.emotion)

    def _deliver(self, text, emotion):
        assert self.segment_pipeline is not None
        segment = Segment(len(self.streamed_segments), text, emotion)
        self.streamed_segments.append(segment)
        self.segment_pipeline.submit(segment)

    def _deliver_labels(self, emotion):
        while self.pending_neutral_tts:
            self._deliver(self.pending_neutral_tts.pop(0), emotion)

    def last_said(self) -> Segment | None:
        """The end of what she has said, once nothing more comes."""
        assert self.streaming_splitter is not None
        self._submit(self.streaming_splitter.finish(), "neutral")
        return self.streamed_segments[-1] if self.streamed_segments else None

    @property
    def rest(self) -> str:
        """Words that came from the model and are not a whole sentence yet."""
        return "".join(self.pending_neutral_tts) + (self.streaming_splitter.pending if self.streaming_splitter else "")

    async def finish(self, final_emotion, *, with_subtitles=False):
        assert self.segment_pipeline is not None and self.streaming_splitter is not None
        self._submit(self.streaming_splitter.finish(), final_emotion)
        self._deliver_labels(final_emotion)
        self.segment_count = len(self.streamed_segments)
        await self.segment_pipeline.finish(segment_count=self.segment_count, emit_completed=False)
        if with_subtitles:
            await self.segment_pipeline.translated()
        self.full_ja_text = "".join(segment.text for segment in self.streamed_segments)
        self.history_translation = self.segment_pipeline.translation_text

        self.history_content = f"[EMO:{final_emotion}] {self.full_ja_text}" if self.full_ja_text.strip() else self.full_ja_text


class TurnState:
    def __init__(self, session, user_msg, send_queue, epoch, attachment_ids):
        self.session = session
        self.user_msg = user_msg
        self.send_queue = send_queue
        self.epoch = epoch
        self.attachment_ids = attachment_ids
        self.offered_image_ids: list[str] = []
        self.delivery = TurnDelivery()
        self.conversation_id: str | None = None
        self.expected_erasure = 0
        self.turn_worldline = session.worldline
        self.user_message_id: int | None = None
        self.user_row = None
        self.assistant_message_id: int | None = None
        self.interrupted_history_settled = False
        self.turn_provider: ProviderSnapshot | None = None
        self.turn_id: str | None = None
        self.turn_api_key: str | None = None
        self.turn_identity_mode: str | None = None
        self.active_history = []
        self.drawn: list[dict] = []
        self.sources: list[dict] = []
        # She was shown old lines that may repeat a file or a page, so what she says now may repeat it too.
        self.borrowed = False
        self.page: asyncio.Task[one_page.Page | None] | None = None
        self.reply: LastReply | None = None
        self.started: list[Started] = []
        self.lookups: list[Lookup] = []
        self.compiled_prompt = None
        self.pending_user = None

    def origins(self) -> list[dict]:
        """Where the words of the reply may come from, when they are not only hers."""
        return [*self.sources, *([RECALLED] if self.borrowed else [])]

    def look_for_page(self) -> None:
        """Look for the one thing from before that belongs beside this line while the prompt is written."""
        session = self.session
        self.page = asyncio.create_task(one_page.find(
            MemoryScope(session.session_id, self.turn_worldline, session.identity_mode), self.user_msg,
            conversation_id=self.conversation_id or "",
            in_view_from=min((row["id"] for row in self.active_history if row.get("id")), default=None),
            just_before=one_page.just_before(self.active_history),
            provider=self.turn_provider, api_key=self.turn_api_key,
        ))

    @property
    def cut(self) -> ReplyCut | None:
        return self.session.turn.cut if self.session.turn is not None else None

    def reply_so_far(self) -> LastReply:
        delivery, pipeline = self.delivery, self.delivery.segment_pipeline
        return LastReply(
            turn_id=str(self.turn_id),
            sentences=list(delivery.streamed_segments),
            pipeline=pipeline,
            whole=delivery.segment_count > 0,
            shown=pipeline.shown if pipeline is not None else 0,
            rest=delivery.rest,
            started=self.started,
            lookups=self.lookups,
        )

    def keep_reply(self, reply: LastReply, cut: ReplyCut | None = None) -> None:
        """The person can still break into this reply, or has: the next turn hears of it."""
        reply.message_id, reply.cut = self.assistant_message_id, cut
        self.reply = reply
        registry.slot(self.turn_worldline, self.session.session_id, str(self.conversation_id)).last_reply = reply

    async def receive(self, start_turn_deadline) -> bool:
        session, send_queue, epoch = self.session, self.send_queue, self.epoch
        if session.erasure_pending:
            await send_queue.put((epoch, {'type': 'error', 'message': '正在清空会话，请稍后再试。'}))
            return False
        self.turn_id = session.active_turn_id or str(uuid4())
        session.active_turn_id = self.turn_id
        if session.turn is None:
            await _bind_turn_conversation(session)
        conversation_id = session.conversation_id
        if conversation_id is None:
            return False
        self.conversation_id = conversation_id
        from app.services.model_usage import set_chat_context

        set_chat_context(self.turn_worldline, conversation_id)
        self.turn_api_key = session.api_key
        self.turn_identity_mode = session.identity_mode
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
            session.session_id, self.turn_worldline, conversation_id,
        )
        if content_epoch != session.content_epoch:
            if session.turn and session.turn.replacement:
                return False
            await session.reload_history()
            if self.pending_user is not None:
                session.append_message(self.pending_user)
                self.pending_user = session._history[-1]
            session.content_epoch = content_epoch
        self.expected_erasure = await history_erasure_cursor(self.turn_worldline, session.session_id, conversation_id)
        self.active_history = session.history
        await self.delivery.start(
            session, send_queue, epoch, self.turn_id, conversation_id,
            self.user_msg, self.turn_provider, self.turn_identity_mode, start_turn_deadline,
        )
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
        target = session.turn.replacement if session.turn else None
        session.turn_previous_user_at = await _previous_user_interaction(session, target.user_id if target else None)
        session.turn_compiled_prompt = None
        session.turn_page = ""
        if self.cut is None:
            if trial_options.current()["old_talk"]:
                self.look_for_page()
            session.system_prompt = await compile_for_session(
                session, user_msg, provider=self.turn_provider, with_files=bool(self.attachment_ids),
            )
        self.compiled_prompt = session.turn_compiled_prompt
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
        if session.turn is not None:
            session.turn.question_stored = True
        if self.user_message_id is not None:
            # The running message knows its number everywhere, so that looking back stops before it.
            current = next((row for row in reversed(self.active_history) if row.get("role") == "user"), None)
            for row in (self.pending_user, current):
                if row is not None:
                    row["id"] = int(self.user_message_id)

    def requests(self) -> TurnRequests:
        return TurnRequests(
            self, execute_tool_call=execute_tool_call, get_clean_text_stream=get_clean_text_stream,
            search_service=search_service,
        )

    async def enqueue_memory(self, identity_mode):
        session, user_msg = self.session, self.user_msg
        from app.services.memory_v11.jobs import enqueue_memory_job
        if (
            user_msg.strip()
            and not (session.turn and session.turn.replacement)
            and self.conversation_id is not None
            and self.user_message_id is not None
        ):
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
        await self.sync_diary_windows(identity_mode)

    async def sync_diary_windows(self, identity_mode):
        if self.conversation_id is None:
            return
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
                and self.conversation_id is not None and self.assistant_message_id is not None
                and (session.turn is None or session.turn.visible_generation is not None)):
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

    async def persist(self, final_emotion, handed_over, turn_record, turn_deadline, report_history_saved):
        session, user_msg = self.session, self.user_msg
        send_queue, epoch, delivery = self.send_queue, self.epoch, self.delivery
        if self.conversation_id is not None and session.conversation_id == self.conversation_id:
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
                        translation=delivery.history_translation or None, ending=delivery.ending,
                        delivered_image_ids=self.offered_image_ids, sheets=handed_over,
                    )
                    delivery.turn_sheets = handed_over
                    if self.assistant_message_id is not None:
                        reply = self.reply_so_far()
                        reply.emotion = final_emotion
                        self.keep_reply(reply)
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
                _schedule_background_task(session, self.enqueue_memory(turn_record.snapshot.identity_mode))

            from app.services.conversations import conversation_service

            if self.conversation_id is not None:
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
            self.reply is not None
            and self.assistant_message_id is not None
            and self.conversation_id is not None
            and self.turn_id is not None
            and self.turn_provider is not None
            and delivery.full_ja_text.strip()
        ):
            turn_provider = self.turn_provider

            async def translate_whole_turn(text: str) -> str:
                return await translate_with_provider(
                    turn_provider,
                    text,
                    self.turn_api_key,
                    context=_build_translation_context(
                        emotion_tag=final_emotion,
                        identity_mode=self.turn_identity_mode,
                        user_turn=user_msg,
                    ) or None,
                )

            _schedule_background_task(session, finish_subtitles(
                session,
                self.reply,
                conversation_id=self.conversation_id,
                worldline=self.turn_worldline,
                stored=delivery.history_translation,
                repair=partial(
                    repair_turn_translation,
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
            ), droppable=True)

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
    send_queue: TurnSendQueue,
    epoch: int,
    *,
    attachment_ids: tuple[str, ...] = (),
):
    turn = TurnState(session, user_msg, send_queue, epoch, attachment_ids)
    lifecycle = TurnLifecycle(turn, TURN_TIMEOUT_SECONDS)
    async with lifecycle.run():
        if not await turn.receive(lifecycle.start_turn_deadline):
            return
        try:
            await turn.prepare_context()
            if turn.cut is not None:
                # The next line came before this one was stored. Now it is, and the next one is answered.
                raise asyncio.CancelledError
            requests = turn.requests()
            await requests.prepare()
        finally:
            if turn.page is not None:
                turn.page.cancel()
        _, final_emotion, emo_tag_found = await requests.generate()
        ending = turn.delivery.ending = requests.ending
        # With nobody looking, the reply is not held up by its subtitles: it is stored with them.
        unwatched = session.turn is not None and (session.turn.replacement is not None or session.turn.hidden)
        await turn.delivery.finish(final_emotion, with_subtitles=unwatched)
        if not turn.delivery.full_ja_text.strip() and not turn.drawn:
            raise ReplyCutOff(ending or ReplyEnding("empty"))
        replacement = session.turn.replacement if session.turn else None
        if replacement and replacement.had_reply and ending is not None and ending.reason != "length":
            # A whole reply is not given up for a piece of one.
            raise ReplyCutOff(ending)
        _update_emotion(session, final_emotion, emo_tag_found)
        lifecycle.stop_deadline()
        if replacement:
            from app.services.erasure_runs import commit_replacement

            await commit_replacement(turn, requests.handed_over(), lifecycle.report_history_saved)
            if turn.assistant_message_id:
                turn.keep_reply(turn.reply_so_far())
                await turn.archive_voice()
            return
        await turn.persist(
            final_emotion, requests.handed_over(), requests.turn_record,
            lifecycle.turn_deadline, lifecycle.report_history_saved,
        )
