import asyncio
import copy
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from app import config
from app.domain.segments import SegmentPipeline
from app.services.chat_turn_queue import ChatTurn, ChatTurnQueue
from app.services.history_window import stored

if TYPE_CHECKING:
    from app.services.conversation_slots import SlotEntry
    from app.services.prompt_compiler import CompiledPrompt
    from app.services.provider_registry import ProviderSnapshot
    from app.services.turn_tool_orchestrator import TurnExecutionRecord


class TurnSendQueue(Protocol):
    async def put(self, item: tuple[int, dict], /) -> object: ...


class _HasClientType(Protocol):
    client_type: str


_DELIVERY_TYPES = frozenset(
    {
        "turn.started",
        "segment.ready",
        "segment.translated",
        "segment.audio",
        "segment.audio_error",
        "turn.translation_repaired",
        "turn.completed",
        "memory.referenced",
        "turn.cancelled",
    }
)


_TERMINAL_TYPES = frozenset({"turn.completed", "turn.cancelled"})


class SessionState:
    """What one turn works with; the queue makes a new one for every turn."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.conversation_id: str | None = None
        self._history = []
        self.memory_summary = ""

        self.temperature = 0.75
        self.provider_id = "deepseek"
        self.model = config.DEEPSEEK_MODEL
        self.reasoning_effort: str | None = None
        self.system_prompt: str | None = None
        self.base_system_prompt: str | None = None
        self.api_key: str | None = None
        self.sovits_url: str | None = None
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
        self.conversation_mode = "history"
        
        self.active_task: asyncio.Task[None] | None = None
        self.is_busy = False
        
        self.current_epoch = 0
        self.revision = 0
        self.active_turn_id: str | None = None
        self.voice_stopped_turn_id: str | None = None
        self.active_streams = set()
        self.active_segment_pipeline: SegmentPipeline | None = None
        self.background_tasks = set()
        self.turn: ChatTurn | None = None
        self.slot_entry: SlotEntry | None = None
        self.turn_provider: ProviderSnapshot | None = None
        self.turn_now_local: datetime | None = None
        self.turn_previous_user_at: datetime | None = None
        self.turn_message_times: dict[int, datetime] = {}
        self.turn_compiled_prompt: CompiledPrompt | None = None
        self.turn_execution: TurnExecutionRecord | None = None
        self.turn_receipt_meta: dict[str, int | bool | None] | None = None
        self.turn_injected_fact_ids: tuple[str, ...] = ()
        # What she has beside the person's new line, for this turn only (one_page.py).
        self.turn_page = ""
        self.content_epoch = 0
        self.erasure_pending = False
        self.trimming_told: set[str | None] = set()
        self.last_assistant_emotion = "neutral"
        self.consecutive_no_emo_tags = 0

    def _sync_emotion_from_history(self) -> None:
        self.last_assistant_emotion = _extract_last_assistant_emotion(
            self._history,
            get_session_allowed_emotions(self),
        )
        self.consecutive_no_emo_tags = 0

    async def reload_history(self):
        self._history, self.memory_summary = await stored(self.session_id, self.worldline, self.conversation_id)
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

    async def stop_voice(self) -> None:
        self.voice_stopped_turn_id = self.active_turn_id
        if self.active_segment_pipeline is not None:
            await self.active_segment_pipeline.stop_voice()


FOREGROUND_FIELDS = (
    "worldline", "conversation_id", "conversation_mode", "identity_mode", "reasoning_effort",
    "current_epoch", "revision", "generation",
)
CONNECTION_SETTINGS = (
    "temperature", "base_system_prompt", "sovits_url", "enable_tts", "default_identity_mode",
    "self_name", "client_type",
)


class ChatSession:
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
    def system_prompt(self) -> str:
        return render_system_prompt(self.base_system_prompt, self.worldline, self.client_type, self.identity_mode)


def render_system_prompt(base: str | None, worldline: str, client_type: str, identity_mode: str) -> str:
    from app.security.prompt import SYSTEM_PROMPT_BASE, get_rendered_system_prompt

    return get_rendered_system_prompt(base or SYSTEM_PROMPT_BASE, worldline, client_type, identity_mode=identity_mode)


def turn_state(chat: "ChatSession | None", session_id: str) -> SessionState:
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


def get_session_allowed_emotions(session: _HasClientType) -> set[str]:
    if session.client_type in ("desktop", "voice"):
        return DESKTOP_ALLOWED_EMOTIONS
    return MOBILE_ALLOWED_EMOTIONS


def _extract_last_assistant_emotion(
    history: Sequence[Mapping[str, Any]],
    allowed: set[str],
) -> str:
    for msg in reversed(history):
        content = str(msg.get("content") or "").lstrip()
        if msg.get("role") != "assistant" or not content:
            continue
        match = EMO_TAG_PATTERN.match(content)
        if not match:
            return "neutral"
        emotion = match.group(1).lower()
        return emotion if emotion in allowed else "neutral"
    return "neutral"
