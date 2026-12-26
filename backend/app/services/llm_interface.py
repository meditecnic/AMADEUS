from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, AsyncGenerator, Optional

from app.db import DEFAULT_IDENTITY_MODE

# Header of the per-request reply reminder that chat appends after the last
# user message. It is never persisted; adapters find it by this header.
TAIL_REMINDER_HEADER = "【今の時刻と前回から】"
# In the trial her note can end with who she is instead of beginning with the hour.
TRIAL_PERSONA_HEADER = "【いまの私】"
SEARCH_EXECUTED_HEADER = "【今回のネット検索：実施（検索語："
# What a provider needs back, unchanged, on the message whose tool calls are being answered.
REPLAY_FIELDS = ("reasoning_content", "reasoning", "reasoning_details", "response_items", "gemini_parts")


def content_text(content: Any) -> str:
    """Return text parts of a string or multimodal content list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in {"text", "input_text"}
        )
    return str(content or "")


def _append_content_text(content: Any, suffix: str) -> Any:
    if isinstance(content, list):
        parts = [dict(part) if isinstance(part, dict) else part for part in content]
        parts.append({"type": "text", "text": suffix})
        return parts
    base = str(content or "")
    return f"{base}\n\n{suffix}" if base else suffix


def is_tail_reminder(message) -> bool:
    return (
        isinstance(message, dict)
        and message.get("role") == "system"
        and isinstance(message.get("content"), str)
        and (message["content"].startswith(TAIL_REMINDER_HEADER) or TRIAL_PERSONA_HEADER in message["content"])
    )


def is_web_evidence(message) -> bool:
    """True for a lookup's result: outside text that is only ever sent in the tool role."""
    return (
        isinstance(message, dict)
        and message.get("role") == "tool"
        and isinstance(message.get("content"), str)
        and message["content"].startswith(SEARCH_EXECUTED_HEADER)
    )


def fold_tail_reminder(messages: list[dict]) -> list[dict]:
    """Move the tail reminder into the last user message.

    For providers that hoist every system message to the front (or may reject
    a system message after a user turn), the reminder only stays next to the
    generation point when it travels inside the last user message. Without a
    user message the list is returned unchanged.
    """
    reminders = [str(message.get("content") or "") for message in messages if is_tail_reminder(message)]
    if not reminders:
        return messages
    folded = [dict(message) for message in messages if not is_tail_reminder(message)]
    reminder_text = "\n\n".join(reminders)
    for message in reversed(folded):
        if message.get("role") == "user":
            if isinstance(message.get("content"), list):
                message["content"] = _append_content_text(message["content"], reminder_text)
            else:
                message["content"] = "\n\n".join([str(message.get("content") or ""), *reminders])
            return folded
    return messages


def _only_what_was_said(messages: list[dict]) -> list[dict]:
    """Leave out replies that never came, and join the questions around them: some hosts want the roles to alternate."""
    joined: list[dict] = []
    for message in messages:
        role = message.get("role")
        if role == "assistant" and not message.get("content") and not message.get("tool_calls"):
            continue
        if role == "user" and joined:
            # Her notes for this moment may stand between the two.
            before = -2 if is_tail_reminder(joined[-1]) and len(joined) > 1 else -1
            if joined[before].get("role") == "user":
                unanswered = joined.pop(before)
                message = {**message, "content": _joined_content(unanswered.get("content"), message.get("content"))}
        joined.append(message)
    return joined


def _joined_content(first: Any, second: Any) -> Any:
    if isinstance(second, str):
        return _append_content_text(first, second)
    parts = first if isinstance(first, list) else [{"type": "text", "text": str(first or "")}]
    return [*parts, *(second or [])]


def build_stream_messages(
    message_builder: Callable[..., list[dict]],
    active_history: list,
    memory_summary: Optional[str],
    system_prompt: Optional[str],
    *,
    isolated: bool,
) -> list[dict]:
    """Build either the normal Persona envelope or an isolated request.

    Isolated calls are presentation-layer transforms. They must not inherit
    few-shot examples, Persona anchors, memory, or any other chat envelope
    supplied by ``message_builder``.
    """

    if not isolated:
        return _only_what_was_said(message_builder(active_history, memory_summary, system_prompt))
    messages: list[dict] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(dict(message) for message in active_history)
    return messages


class LLMInterface(ABC):
    """Abstract base class for LLM service providers."""

    # Whether a system message in the middle of the chat is read where it stands.
    reads_notes_in_place = False

    @abstractmethod
    async def get_chat_stream(
        self,
        active_history: list,
        memory_summary: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        tools: Optional[list] = None,
        tool_choice: Optional[str] = None,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        isolated: bool = False,
        max_output_tokens: Optional[int] = None,
    ) -> AsyncGenerator[dict, None]:
        """Yield chunks: visible `content`, `tool_calls` deltas, and `replay` (see REPLAY_FIELDS)."""
        ...

    @abstractmethod
    async def compress_history(
        self,
        history: list,
        api_key: Optional[str] = None,
        old_summary: str = "",
        model: Optional[str] = None,
        identity_mode: str = DEFAULT_IDENTITY_MODE,
    ) -> str:
        """Compress conversation history into a first-person working summary."""
        ...

    @abstractmethod
    async def translate_to_zh(
        self,
        text: str,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """Translate text (typically Japanese) to Chinese."""
        ...

    @abstractmethod
    async def complete_json(
        self,
        messages: list[dict],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.1,
        *,
        reasoning_effort: Optional[str] = None,
    ) -> dict:
        """Return one validated JSON object from a non-streaming completion."""
        ...

    @abstractmethod
    async def list_models(
        self,
        api_key: Optional[str] = None,
    ) -> list[str | dict]:
        """Return provider model identifiers and any safe discovery metadata."""
        ...
