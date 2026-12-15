from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, AsyncGenerator, Optional

from app.db import DEFAULT_IDENTITY_MODE

# Header of the per-request reply reminder that chat appends after the last
# user message. It is never persisted; adapters find it by this header.
TAIL_REMINDER_HEADER = "【今の時刻と前回から】"
# Header of the request-only web evidence block. The block is external,
# untrusted data: it travels in the user role and never as a system message.
SEARCH_EXECUTED_HEADER = "【今回のネット検索：実施（検索語："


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
        and message["content"].startswith(TAIL_REMINDER_HEADER)
    )


def is_web_evidence(message) -> bool:
    """True for the request-only web evidence block.

    The block uses the user role but is not the person's words, so code that
    looks for the person's latest message must skip it.
    """
    return (
        isinstance(message, dict)
        and message.get("role") == "user"
        and isinstance(message.get("content"), str)
        and message["content"].startswith(SEARCH_EXECUTED_HEADER)
    )


def fold_web_evidence(messages: list) -> list:
    """Attach each web evidence block to the user message it answers.

    The block keeps the user role. Folding it into the preceding user message
    avoids two user messages in a row, which some providers and chat templates
    reject. A block without a user message before it, or with an assistant
    reply in between, stays a separate user message.
    """
    folded: list = []
    owner: int | None = None
    for message in messages:
        if is_web_evidence(message) and owner is not None:
            target = folded[owner]
            folded[owner] = {
                **target,
                "content": _append_content_text(target.get("content"), message["content"]),
            }
            continue
        if isinstance(message, dict) and message.get("role") == "user" and not is_web_evidence(message):
            owner = len(folded)
        elif isinstance(message, dict) and message.get("role") == "assistant":
            owner = None
        folded.append(message)
    return folded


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
        return fold_web_evidence(message_builder(active_history, memory_summary, system_prompt))
    messages: list[dict] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(dict(message) for message in active_history)
    return messages


class LLMInterface(ABC):
    """Abstract base class for LLM service providers."""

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
        """Yield chunks from the LLM chat completion stream."""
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
