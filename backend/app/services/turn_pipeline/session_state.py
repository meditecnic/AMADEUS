import asyncio
import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app import config
from app import models
from app.services.chat_turn_queue import ChatTurn, ChatTurnQueue


class SessionState:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self.conversation_id = None
        self._history = []
        self.memory_summary = ""
        self.lock = asyncio.Lock()
        self.runtime_lock = asyncio.Lock()
        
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
        self.slot_entry = None
        self.turn_provider = None
        self.history_epoch = 0
        self.content_epoch = 0
        self.erasure_pending = False
        self.last_assistant_emotion = "neutral"
        self.consecutive_no_emo_tags = 0
        # M2: core extraction rhythm counter
        self.turns_since_last_core = 0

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


FOREGROUND_FIELDS = (
    "worldline", "conversation_id", "conversation_mode", "identity_mode", "reasoning_effort",
    "current_epoch", "revision", "generation",
)
CONNECTION_SETTINGS = (
    "temperature", "base_system_prompt", "sovits_url", "enable_tts", "default_identity_mode",
    "self_name", "client_type", "protocol_version",
)


class ChatSession:
    """A session's chat state, shared by its connections.

    The foreground fields are read-only views of the foreground manager's
    current value; only its commits change them. Turns run on their own
    ``SessionState`` built by ``turn_state``.
    """

    def __init__(self, session_id: str):
        from app.services.foreground import ForegroundManager

        self.session_id = session_id
        self.foreground = ForegroundManager(session_id)
        self.runtime_lock = asyncio.Lock()
        self.lock = asyncio.Lock()
        self.temperature = 0.75
        self.base_system_prompt = None
        self.sovits_url = None
        self.enable_tts = True
        self.default_identity_mode = "okabe"
        self.self_name = ""
        self.client_type = "mobile"
        self.protocol_version = 1
        # tts_debug runs one task per session, tied to the generation it started in.
        self.active_task = None
        self.active_task_connection_id: str | None = None
        self.active_task_generation: int | None = None
        self.active_task_state = None
        self.background_tasks = set()
        self.turn_queue = ChatTurnQueue(self)

    @property
    def current(self):
        return self.foreground.current

    @property
    def worldline(self) -> str:
        return self.current.worldline

    @property
    def conversation_id(self) -> str | None:
        return self.current.conversation_id

    @property
    def conversation_mode(self) -> str:
        return self.current.mode

    @property
    def identity_mode(self) -> str:
        return self.current.identity_mode

    @property
    def reasoning_effort(self) -> str | None:
        return self.current.reasoning_effort

    @property
    def generation(self) -> int:
        return self.current.generation

    @property
    def current_epoch(self) -> int:
        return self.current.generation

    @property
    def revision(self) -> int:
        return self.current.generation

    @property
    def is_busy(self) -> bool:
        return self.active_task is not None and not self.active_task.done()

    @property
    def system_prompt(self) -> str:
        return render_system_prompt(self.base_system_prompt, self.worldline, self.client_type, self.identity_mode)


def render_system_prompt(base: str | None, worldline: str, client_type: str, identity_mode: str) -> str:
    from app.security.prompt import SYSTEM_PROMPT_BASE, get_rendered_system_prompt

    return get_rendered_system_prompt(base or SYSTEM_PROMPT_BASE, worldline, client_type, identity_mode=identity_mode)


def turn_state(chat: "ChatSession | None", session_id: str) -> SessionState:
    """A private state for one turn, carrying the connection settings of ``chat``."""
    state = SessionState(session_id)
    if chat is not None:
        for name in CONNECTION_SETTINGS:
            setattr(state, name, getattr(chat, name))
        state.background_tasks = chat.background_tasks
    return state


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
