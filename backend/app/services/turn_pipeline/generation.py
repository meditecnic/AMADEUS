"""One reply: ask, let sentences out as they come, and ask once more when nothing came that can be shown."""

import asyncio
from contextlib import aclosing

from app.services.llm_interface import REPLAY_FIELDS
from app.services.model_usage import usage_receipt_context
from app.services.provider_registry import ProviderSnapshot
from app.services.provider_runtime import deepseek_service
from app.services.turn_events import ToolCallAssembler
from app.services.turn_pipeline.japanese_rewrite import rewrite_in_japanese
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.model_request import fit_request, open_stream
from app.services.turn_pipeline.sentence_gate import SentenceGate, japanese_only
from app.services.turn_pipeline.session_state import SessionState, get_session_allowed_emotions

ATTEMPTS = 2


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
    Get one reply, publishing its text as it comes.
    Returns: (final_text, final_emotion, merged_tool_calls, emo_tag_found). The text is empty when
    nothing came that can be shown.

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

    async def rewrite(text: str, partial: bool) -> str | None:
        return await rewrite_in_japanese(
            text, provider=provider, provider_snapshot=provider_snapshot, session=session, partial=partial,
        )

    source_history = active_history
    for attempt in range(ATTEMPTS):
        if before_send is not None and (replacement := await _call(before_send, attempt)) is not None:
            source_history = replacement
        system_prompt, messages = await fit_request(
            session, japanese_only(source_history), memory_summary, tools, attempt,
            provider=provider, snapshot=provider_snapshot,
        )
        gate = SentenceGate(
            emit if on_text_delta is not None else None,
            rewrite,
            emotion=default_emotion if default_emotion in allowed else "neutral",
            allowed=allowed,
            tools=tools,
            picky=attempt == 0,
        )
        receipt_meta = getattr(session, "turn_receipt_meta", None) or {}
        with usage_receipt_context(
            turn_id=getattr(session, "active_turn_id", None),
            attempt_no=attempt + 1,
            **receipt_meta,
        ):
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
            try:
                calls, message = await _read(stream, session, gate, tools, on_tool_calls)
                # Words before a call are part of the reply. In another language they are mostly a remark
                # about looking something up, which nobody misses.
                await gate.settle(keep_foreign=not calls)
            except Exception:
                # The service broke off. What had come from it by then is still hers.
                await gate.settle(keep_foreign=True)
                raise
            finally:
                gate.abandon()
        logger.debug("Reply attempt=%d chars=%d stopped=%s calls=%d", attempt + 1, len(gate.said), gate.stopped, len(calls))
        if calls and reply_message is not None:
            reply_message.update(message)
        if calls or gate.said:
            break
        if session.turn is not None and session.turn.replacement is not None and not gate.stopped:
            break
    return gate.said, gate.emotion if gate.said or calls else "disappointed", calls, gate.tag_found
