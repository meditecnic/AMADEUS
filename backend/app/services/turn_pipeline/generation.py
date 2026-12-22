"""One reply: ask, let good sentences out as they come, and mend or retry what is not fit to show."""

import asyncio
from contextlib import aclosing

from app.domain.segments import is_ignorable_non_speech_segment
from app.services.llm_interface import REPLAY_FIELDS
from app.services.provider_registry import ProviderSnapshot
from app.services.provider_runtime import deepseek_service
from app.services.turn_events import ToolCallAssembler
from app.services.turn_pipeline.language_gate import (
    _LANGUAGE_FALLBACK,
    _LEAK_FALLBACK,
    _history_has_external_evidence,
    _language_safe_prompt_history,
    _render_foreign_speech_to_japanese,
)
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.model_request import fit_request, open_stream
from app.services.turn_pipeline.sentence_gate import SentenceGate
from app.services.turn_pipeline.session_state import SessionState, get_session_allowed_emotions

MAX_ATTEMPTS = 3


async def _call(callback, *args):
    result = callback(*args)
    return await result if asyncio.iscoroutine(result) else result


async def _read(stream_gen, session, gate: SentenceGate, tools, on_tool_calls) -> tuple[dict, dict]:
    """Feed the gate from the stream. Returns the tool calls and the message that carries them."""
    calls: dict = {}
    replay: dict = {}
    raw: list[str] = []
    assembler = ToolCallAssembler()
    session.active_streams.add(stream_gen)
    try:
        async with aclosing(stream_gen) as stream:
            seq = 0
            async for chunk in stream:
                seq += 1
                for name, value in (chunk.get("replay") or {}).items():
                    if name in REPLAY_FIELDS:
                        replay[name] = replay[name] + value if name in replay else value
                if chunk.get("tool_calls") and tools is not None:
                    calls = assembler.ingest(list(chunk["tool_calls"]), seq=seq)
                    if on_tool_calls is not None:
                        await on_tool_calls(calls)
                if content := chunk.get("content"):
                    raw.append(content)
                    await gate.feed(content)
        await gate.finish()
    finally:
        session.active_streams.discard(stream_gen)
    return calls, {**replay, "role": "assistant", "content": "".join(raw) or None, "tool_calls": list(calls.values())}


async def _mend(gate: SentenceGate, session, provider, snapshot) -> str | None:
    """Rewrite the foreign part of a reply in Japanese and let the rest out around it."""
    foreign, rest = gate.foreign_span()
    rendered = await _render_foreign_speech_to_japanese(
        provider=provider, provider_snapshot=snapshot, session=session,
        source_text=foreign, partial=bool(gate.released or rest),
    )
    if not rendered:
        return None
    await gate.flush()
    await gate.say(rendered, gate.emotion)
    for segment in rest:
        await gate.say(segment.text, segment.emotion)
    logger.debug("[LanguageRenderer] published source_len=%d rendered_len=%d prefix=%d",
                 len(foreign), len(rendered), len(gate.released))
    return gate.released_text + rendered + "".join(segment.text for segment in rest)


async def get_clean_text_stream(
    active_history: list,
    memory_summary: str,
    session: SessionState,
    tools: list | None = None,
    tool_choice: str | None = None,
    default_emotion: str = "neutral",
    on_text_delta=None,
    provider_snapshot: ProviderSnapshot | None = None,
    before_send=None,
    reply_message: dict | None = None,
    on_tool_calls=None,
):
    """
    Get one reply with leak retries, publishing its text as it comes.
    Returns: (final_text, final_emotion, merged_tool_calls, emo_tag_found)

    When the model calls tools, `reply_message` becomes the assistant message
    to send back in front of their results.
    """
    provider = provider_snapshot.adapter if provider_snapshot is not None else deepseek_service
    model, temperature, effort = session.model, session.temperature, session.reasoning_effort
    if provider_snapshot is not None:
        model = provider_snapshot.model_id
        if provider_snapshot.temperature is not None:
            temperature = provider_snapshot.temperature
        if provider_snapshot.reasoning_effort is not None:
            effort = provider_snapshot.reasoning_effort
    allowed = get_session_allowed_emotions(session)

    async def emit(text: str, emotion: str) -> None:
        await _call(on_text_delta, text, emotion)

    source_history = active_history
    leak_retried = False
    for attempt in range(MAX_ATTEMPTS):
        if before_send is not None and (replacement := await _call(before_send, attempt)) is not None:
            source_history = replacement
        history = _language_safe_prompt_history(source_history)
        system_prompt, messages = await fit_request(
            session, history, source_history, memory_summary, tools, attempt,
            provider=provider, snapshot=provider_snapshot,
        )
        gate = SentenceGate(
            emit if on_text_delta is not None else None,
            emotion=default_emotion if default_emotion in allowed else "neutral",
            allowed=allowed,
            tools=tools,
            # With search or attachment text in the history, a foreign body after a short Japanese
            # opening can still be retried only while nothing of it is on screen.
            held=_history_has_external_evidence(history),
        )
        stream = open_stream(provider, {
            "active_history": messages,
            "memory_summary": memory_summary,
            "api_key": session.api_key,
            "system_prompt": system_prompt,
            "temperature": temperature,
            "tools": tools,
            "tool_choice": tool_choice,
            "model": model,
            "reasoning_effort": effort,
        })
        calls, message = await _read(stream, session, gate, tools, on_tool_calls)

        if calls:
            # Words before a call are part of the reply; whatever failed the gate (often a remark
            # in another language about looking something up) is dropped, not translated or retried.
            await gate.flush()
            if reply_message is not None:
                reply_message.update(message)
            return gate.released_text, gate.emotion, calls, gate.tag_found
        replacing = session.turn is not None and session.turn.replacement is not None
        if replacing and not gate.released and is_ignorable_non_speech_segment(gate.text):
            return "", "neutral", {}, False

        reason = gate.verdict()
        if reason is None:
            await gate.flush()
            logger.debug("Generated reply chars=%d emo_tag_found=%s", len(gate.released_text), gate.tag_found)
            return gate.released_text, gate.emotion, calls, gate.tag_found
        logger.debug("[Guard] attempt %d/%d rejected as %s chars=%d held=%s published=%d",
                     attempt + 1, MAX_ATTEMPTS, reason, len(gate.text), gate.held, len(gate.released))

        if reason == "language":
            mended = await _mend(gate, session, provider, provider_snapshot)
            if mended:
                return mended, gate.emotion, {}, gate.tag_found
        elif gate.shown:
            # What she already said stands; the unsafe rest is cut off.
            return gate.released_text, gate.released[-1][1], {}, gate.tag_found
        elif attempt < MAX_ATTEMPTS - 1 and (reason == "collapse" or not leak_retried):
            leak_retried = leak_retried or reason == "leak"
            continue

        if replacing and not gate.released:
            return "", "neutral", {}, False
        fallback, emotion = (
            (_LEAK_FALLBACK, "neutral") if reason == "leak" else (_LANGUAGE_FALLBACK, "disappointed")
        )
        await gate.say(fallback, emotion)
        return ("" if gate.held else gate.released_text) + fallback, emotion, {}, False
