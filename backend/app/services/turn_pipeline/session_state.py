import asyncio
import copy
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from app import config
from app import models
from app.db import init_db
from app.services.chat_turn_queue import ChatTurn, ChatTurnQueue
from app.services.credentials import credential_store


class SessionState:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self.conversation_id = None
        self._history = []
        self.memory_summary = ""
        self.lock = asyncio.Lock()
        self.runtime_lock = asyncio.Lock()
        self.foreground_locks = defaultdict(asyncio.Lock)
        self.compressing = False
        # Audit #11: consecutive history-compression failures and the number
        # of eligible turns still to skip before the next attempt.
        self.compression_failures = 0
        self.compression_skip_turns = 0
        
        self.temperature = 0.75
        self.provider_id = "deepseek"
        self.model = config.DEEPSEEK_MODEL
        self.reasoning_effort = None
        self.system_prompt = None
        self.base_system_prompt = None
        self.api_key = None
        self.sovits_url = None
        self.enable_tts = True
        self.worldline = "steins_gate"
        # Q20-A / Q21: conversation-scoped; never inferred. Default okabe until load.
        self.identity_mode = "okabe"
        # Preference for draft materialize / new conversation (from client settings).
        self.default_identity_mode = "okabe"
        # Slice B: app-level self-mode call name (client config; in-memory only,
        # re-sent on every auth). Sanitized fail-closed at ingestion.
        self.self_name = ""
        self.client_type = "mobile"
        self.protocol_version = 1
        self.conversation_mode = "history"
        
        self.active_task = None
        self.active_task_connection_id: str | None = None
        self.is_busy = False
        
        self.current_epoch = 0
        self.revision = 0
        self.active_turn_id = None
        self.voice_stopped_turn_id = None
        self.active_streams = set()
        self.active_segment_pipeline = None
        self.background_tasks = set()
        self.turn_queue = ChatTurnQueue(self)
        self.turn: ChatTurn | None = None
        self.history_epoch = 0
        self.content_epoch = 0
        self.erasure_pending = False
        self.last_assistant_emotion = "neutral"
        self.consecutive_no_emo_tags = 0
        # M2: core extraction rhythm counter
        self.turns_since_last_core = 0

    @asynccontextmanager
    async def foreground(self, *targets: str):
        while True:
            worldlines = sorted({self.worldline, *targets})
            async with AsyncExitStack() as stack:
                for worldline in worldlines:
                    await stack.enter_async_context(self.foreground_locks[worldline])
                if self.worldline in worldlines:
                    yield
                    return

    def _set_provider_credentials(self, provider_id: str, api_key: str | None) -> None:
        if (self.provider_id, self.api_key or "") != (provider_id, api_key or ""):
            self.compression_failures = 0
            self.compression_skip_turns = 0
        self.provider_id = provider_id
        self.api_key = api_key

    def _set_reasoning_effort(self, effort: str | None) -> None:
        self.reasoning_effort = effort
        for turn in self.turn_queue.turns(self.worldline):
            if turn.task is None and turn.conversation_id == self.conversation_id:
                turn.reasoning_effort = effort

    async def load_from_db(self):
        await init_db()
        from app.db import normalize_identity_mode
        from app.services.conversations import conversation_service

        selected = await conversation_service.get_selected(self.session_id, self.worldline)
        if selected is None:
            await self.enter_draft()
            return
        self.conversation_id = str(selected["id"])
        self.conversation_mode = "history"
        provider_id = str(selected.get("provider_id") or "deepseek")
        self._set_provider_credentials(provider_id, credential_store.get(provider_id))
        self.model = str(selected.get("model_id") or self.model)
        self.identity_mode = normalize_identity_mode(selected.get("identity_mode"))
        self.content_epoch = await models.get_conversation_content_epoch(
            self.session_id, worldline=self.worldline, conversation_id=self.conversation_id,
        )
        await self.reload_history()
        if self.client_type == "voice":
            from app.services.soul_engine import soul_engine
            await soul_engine.restore_emotion(
                self.session_id,
                self.worldline,
                identity_mode=self.identity_mode,
            )

    def _reset_emotion(self) -> None:
        self.last_assistant_emotion = "neutral"
        self.consecutive_no_emo_tags = 0

    def _sync_emotion_from_history(self) -> None:
        self.last_assistant_emotion = _extract_last_assistant_emotion(
            self._history,
            get_session_allowed_emotions(self),
        )
        self.consecutive_no_emo_tags = 0

    async def reload_history(self):
        self._history = await models.get_recent_messages(
            self.session_id,
            limit=config.HISTORY_RAW_KEEP_MESSAGES,
            worldline=self.worldline,
            conversation_id=self.conversation_id,
        )
        self.memory_summary = await models.get_latest_summary(
            self.session_id,
            worldline=self.worldline,
            conversation_id=self.conversation_id,
        )
        self._sync_emotion_from_history()

    async def enter_draft(self):
        """Load runtime defaults without activating any persisted conversation."""
        await init_db()
        from app.db import normalize_identity_mode
        from app.services.conversations import conversation_service

        selected = await conversation_service.get_selected(self.session_id, self.worldline)
        provider_id = str((selected or {}).get("provider_id") or self.provider_id)
        self._set_provider_credentials(provider_id, credential_store.get(provider_id))
        self.model = str((selected or {}).get("model_id") or self.model)
        self.conversation_id = None
        self.conversation_mode = "draft"
        # Draft materialize will stamp this mode (client settings default; never infer).
        self.identity_mode = normalize_identity_mode(
            getattr(self, "default_identity_mode", None)
        )
        self._history = []
        self.memory_summary = ""
        self.content_epoch = 0
        self._reset_emotion()
        if self.client_type == "voice":
            from app.services.soul_engine import soul_engine
            await soul_engine.restore_emotion(
                self.session_id,
                self.worldline,
                identity_mode=self.identity_mode,
            )

    @property
    def history(self):
        return copy.deepcopy(self._history)

    @history.setter
    def history(self, value):
        self._history = copy.deepcopy(value)

    def append_message(self, message: dict):
        """Append a history row. Optional ``id`` is the durable messages.id."""
        row = copy.deepcopy(message)
        if "id" not in row:
            row["id"] = None
        self._history.append(row)

    def set_last_message_id(self, role: str, message_id: int) -> None:
        """Backfill DB id onto the newest matching role row without id."""
        if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
            return
        for msg in reversed(self._history):
            if msg.get("role") == role and msg.get("id") in (None, 0):
                msg["id"] = int(message_id)
                return

    @property
    def tts_key(self) -> str:
        return f"{self.session_id}:{self.worldline}:{self.conversation_id or 'default'}:{self.revision}"


# Regex patterns
EMO_TAG_PATTERN = re.compile(r'^\[(?:E?MO)[:=]([^\]\r\n]{1,24})\]\s*', re.IGNORECASE)


# SOFT-02: final language fail may flush goods when enough JP segments exist.
MOBILE_ALLOWED_EMOTIONS = {"neutral", "tsundere", "embarrassed", "intellectual"}


DESKTOP_ALLOWED_EMOTIONS = {
    "neutral", "tsundere", "embarrassed", "intellectual",
    "happy", "surprised", "annoyed", "disappointed", "sad"
}


ALLOWED_EMOTIONS = DESKTOP_ALLOWED_EMOTIONS


def get_session_allowed_emotions(session: "SessionState") -> set:
    if session.client_type in ("desktop", "voice"):
        return DESKTOP_ALLOWED_EMOTIONS
    return MOBILE_ALLOWED_EMOTIONS


def _extract_last_assistant_emotion(
    history: Sequence[Mapping[str, Any]],
    allowed: set[str],
) -> str:
    for msg in reversed(history):
        if msg.get("role") != "assistant":
            continue
        content = str(msg.get("content") or "").lstrip()
        match = EMO_TAG_PATTERN.match(content)
        if not match:
            return "neutral"
        emotion = match.group(1).lower()
        return emotion if emotion in allowed else "neutral"
    return "neutral"
