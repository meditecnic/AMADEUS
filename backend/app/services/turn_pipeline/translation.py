import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from app import models
from app.domain.subtitle_glossary_rewrite import apply_subtitle_glossary_rewrites
from app.services.conversation_admission import conversation_admission
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.reply_cut import LastReply
from app.services.turn_pipeline.session_state import SessionState, TurnSendQueue


def _supported_kwargs(callable_obj, values: dict) -> dict:
    import inspect

    signature = inspect.signature(callable_obj)
    if any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    ):
        return values
    return {name: value for name, value in values.items() if name in signature.parameters}


def _build_translation_context(
    *,
    emotion_tag: str | None = None,
    identity_mode: str | None = None,
    user_turn: str | None = None,
    prior_ja: Sequence[str] | None = None,
) -> dict[str, Any]:
    context: dict[str, Any] = {}
    if isinstance(emotion_tag, str) and emotion_tag.strip():
        context["emotion_tag"] = emotion_tag.strip()
    if isinstance(identity_mode, str) and identity_mode.strip():
        context["identity_mode"] = identity_mode.strip()
    if isinstance(user_turn, str) and user_turn.strip():
        context["user_turn"] = user_turn.strip()
    if prior_ja:
        items = [
            item.strip()
            for item in prior_ja
            if isinstance(item, str) and item.strip()
        ]
        if items:
            context["prior_ja"] = items[-2:]
    return context


def supports_batch_translation(provider_snapshot: ProviderSnapshot) -> bool:
    return callable(getattr(provider_snapshot.adapter, "translate_batch_to_zh", None))


async def translate_batch_with_provider(
    provider_snapshot: ProviderSnapshot,
    items: Sequence[tuple[int, str, str | None]],
    api_key: str | None,
    *,
    context: Mapping[str, Any] | None = None,
) -> dict[int, str]:
    provider_snapshot.require(ProviderTask.TRANSLATION)
    method = getattr(provider_snapshot.adapter, "translate_batch_to_zh", None)
    if not callable(method):
        return {}
    batch_call: Callable[..., Awaitable[Any]] = method  # type: ignore[assignment]
    values: dict[str, Any] = {
        "items": list(items),
        "api_key": api_key,
        "model": provider_snapshot.model_id,
    }
    if context:
        values["context"] = context
    kwargs = _supported_kwargs(batch_call, values)
    from app.services.model_usage import usage_scope

    with usage_scope(source="translation"):
        raw_map = await batch_call(**kwargs)
    if not isinstance(raw_map, Mapping):
        return {}
    sources = {item_id: text for item_id, text, _ in items}
    normalized: dict[int, str] = {}
    for item_id, raw in raw_map.items():
        if item_id in sources and isinstance(raw, str) and raw.strip():
            normalized[item_id] = apply_subtitle_glossary_rewrites(raw, source=sources[item_id])
    return normalized


async def translate_with_provider(
    provider_snapshot: ProviderSnapshot,
    text: str,
    api_key: str | None,
    *,
    context: Mapping[str, Any] | None = None,
) -> str:
    provider_snapshot.require(ProviderTask.TRANSLATION)
    method = provider_snapshot.adapter.translate_to_zh
    values: dict[str, Any] = {
        "text": text,
        "api_key": api_key,
        "model": provider_snapshot.model_id,
    }
    if context:
        values["context"] = context
    kwargs = _supported_kwargs(method, values)
    # Q87 (P-NORM-1): normalize Chinese subtitle after successful translation,
    # before WS emit and persistence. Pass original Japanese `text` as source
    # so R07 can gate on アトラクタフィールド (R01–R06 ignore source).
    from app.services.model_usage import usage_scope

    with usage_scope(source="translation"):
        raw = await method(**kwargs)
    if not raw:
        return raw
    return apply_subtitle_glossary_rewrites(raw, source=text)


async def finish_subtitles(
    session: SessionState,
    reply: LastReply,
    *,
    conversation_id: str,
    worldline: str,
    stored: str,
    repair: Callable[[], Awaitable[object]] | None = None,
) -> None:
    """The reply is stored; the subtitles that were still on their way are added to it when they are there.

    The person may have broken into it by then: it gets those of the sentences she had said.
    """
    pipeline, message_id = reply.pipeline, reply.message_id
    if pipeline is None or message_id is None:
        return
    try:
        await pipeline.translated()
    except asyncio.CancelledError:
        pipeline.drop_subtitles()
        raise
    async with conversation_admission(worldline, session.session_id, conversation_id):
        _, text = reply.words(reply.cut)
        if text and (text != stored or reply.cut is not None):
            await models.update_message_translation(
                message_id, session.session_id, conversation_id, text, worldline=worldline, cut_short=True,
            )
    if repair is not None and reply.cut is None and pipeline.has_translation_errors:
        await repair()


async def repair_turn_translation(
    session: SessionState,
    *,
    text: str,
    message_id: int,
    conversation_id: str,
    worldline: str,
    turn_id: str,
    generation: int,
    send_queue: TurnSendQueue,
    translate: Callable[[str], Awaitable[str]],
    timeout: float = 15.0,
    deadline: float | None = None,
) -> str | None:
    """Retry a failed bilingual turn once and reject stale UI delivery."""
    try:
        # This existing post-completion repair shares the original turn budget.
        async with asyncio.timeout_at(deadline):
            repaired = await asyncio.wait_for(translate(text), timeout=timeout)
            repaired = repaired.strip() if repaired else ""
            if not repaired:
                return None
            updated = await models.update_message_translation(
                message_id,
                session.session_id,
                conversation_id,
                repaired,
                worldline=worldline,
            )
            if not updated:
                return None
            if (
                session.current_epoch == generation
                and session.conversation_id == conversation_id
            ):
                await send_queue.put(
                    (
                        generation,
                        {
                            "type": "turn.translation_repaired",
                            "conversation_id": conversation_id,
                            "turn_id": turn_id,
                            "generation": generation,
                            "content": repaired,
                        },
                    )
                )
            return repaired
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Broad on purpose: best-effort background repair (provider + DB); the
        # turn already completed, so any failure only skips the repair.
        print(
            f"[Translation Repair] {type(exc).__name__} for turn {turn_id}",
            flush=True,
        )
        return None
