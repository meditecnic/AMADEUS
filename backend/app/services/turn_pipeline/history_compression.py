from __future__ import annotations

import hashlib
import sqlite3
from typing import TYPE_CHECKING

from app import config, models
from app.db import get_db
from app.services.llm_interface import SEARCH_EXECUTED_HEADER, content_text, is_web_evidence
from app.services.memory_v11.material import material_start, said_with_material
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.turn_pipeline.attachments_context import ATTACHMENT_DATA_MARKER
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.language_gate import _language_safe_prompt_history
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.translation import _supported_kwargs
from app.services.turn_tool_orchestrator import WEB_EVIDENCE_MARKER

if TYPE_CHECKING:
    from app.services.conversation_slots import ContentCache, ConversationSlot

_EXTERNAL_DATA_MARKERS = (
    SEARCH_EXECUTED_HEADER,
    WEB_EVIDENCE_MARKER,
    ATTACHMENT_DATA_MARKER,
)


class _UnsetType:
    pass


_MATERIAL_UNSET = _UnsetType()


async def _conversation_material_start(worldline: str, conversation_id: str) -> int | None:
    db = await get_db(worldline, "history")
    try:
        return await material_start(db, conversation_id)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    finally:
        await db.close()


def _strip_inline_external_data(message: dict) -> tuple[str, bool]:
    raw_content = message.get("content")
    has_external = isinstance(raw_content, list)
    text = content_text(raw_content)
    cut = len(text)
    for marker in _EXTERNAL_DATA_MARKERS:
        idx = text.find(marker)
        if idx != -1:
            has_external = True
            cut = min(cut, idx)
    return text[:cut].strip(), has_external


def _external_material_safe_history(
    messages: list,
    material_from: int | None,
) -> list:
    safe: list = []
    inline_material_seen = False
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "user":
            if is_web_evidence(message):
                inline_material_seen = True
                continue
            cleaned, has_external = _strip_inline_external_data(message)
            if has_external:
                inline_material_seen = True
                if not cleaned:
                    continue
                updated = dict(message)
                updated["content"] = cleaned
                safe.append(updated)
            else:
                safe.append(dict(message))
        elif role == "assistant":
            if inline_material_seen:
                continue
            if material_from is not None:
                raw_id = message.get("id")
                if (
                    not isinstance(raw_id, int)
                    or isinstance(raw_id, bool)
                    or said_with_material(material_from, raw_id)
                ):
                    continue
            safe.append(dict(message))
        elif role == "tool":
            inline_material_seen = True
    return safe


# Audit #11: history-compression backoff. A failed compression used to be
# re-requested on every following turn. After each consecutive failure the
# next attempt waits BASE * 2**(failures - 1) eligible turns (1, 2, 4, 8, 16,
# 16, ...). Counted in turns, not seconds: the trigger only runs once per turn.
_COMPRESSION_BACKOFF_BASE_TURNS = 1


_COMPRESSION_BACKOFF_MAX_TURNS = 16


def _compression_backoff_turns(failures: int) -> int:
    if failures <= 0:
        return 0
    exponent = min(failures - 1, 16)
    return min(
        _COMPRESSION_BACKOFF_BASE_TURNS * (2 ** exponent),
        _COMPRESSION_BACKOFF_MAX_TURNS,
    )


def _record_compression_outcome(cache: "ContentCache", succeeded: bool, label: str) -> None:
    if succeeded:
        cache.compression_failures = 0
        cache.compression_skip_turns = 0
        return
    cache.compression_failures += 1
    cache.compression_skip_turns = _compression_backoff_turns(cache.compression_failures)
    logger.warning(
        "[History Compression] Session %s: %d consecutive failure(s); "
        "next attempt after %d eligible turn(s)",
        label,
        cache.compression_failures,
        cache.compression_skip_turns,
    )


def _compression_trigger_messages() -> int:
    """Count a full exchange beyond the threshold for the backoff cap."""
    return 2 * (config.HISTORY_COMPRESS_THRESHOLD + 1)


def _cap_history_during_compression_backoff(cache: "ContentCache", label: str) -> None:
    keep = _compression_trigger_messages()
    if cache.compressing or len(cache.history) <= 2 * keep:
        return
    dropped = len(cache.history) - keep
    del cache.history[:dropped]
    logger.warning(
        "[History Compression] Session %s: backoff active; dropped %d oldest "
        "cached messages (durable history untouched)",
        label,
        dropped,
    )


async def compress_and_update_history(
    slot: "ConversationSlot",
    cache: "ContentCache",
    provider_snapshot: ProviderSnapshot,
    *,
    api_key: str | None,
    identity_mode: str,
    material_from: int | None | _UnsetType = _MATERIAL_UNSET,
) -> None:
    worldline, session_id, conversation_id = slot.key
    request_epoch = cache.content_epoch
    keep_count = config.HISTORY_RAW_KEEP_MESSAGES
    to_compress = cache.history[:-keep_count] if len(cache.history) > keep_count else []
    first_id = to_compress[0].get("id") if to_compress else None
    count = len(to_compress)

    def current() -> bool:
        return slot.cache is cache and cache.content_epoch == request_epoch and not slot.sealed

    def trim() -> None:
        if current() and cache.history[:1] and cache.history[0].get("id") == first_id:
            del cache.history[:count]

    compression_succeeded = None
    try:
        if not to_compress or not current():
            return
        resolved_material_from: int | None = (
            await _conversation_material_start(worldline, conversation_id)
            if isinstance(material_from, _UnsetType)
            else material_from
        )
        prompt_history = _language_safe_prompt_history(
            _external_material_safe_history(to_compress, resolved_material_from)
        )
        if not prompt_history:
            trim()
            return
        print(f"[History Compression] Session {session_id}: Compressing {count} messages...")
        provider_snapshot.require(ProviderTask.COMPRESSION)
        method = provider_snapshot.adapter.compress_history
        kwargs = _supported_kwargs(
            method,
            {
                "history": prompt_history,
                "api_key": api_key,
                "old_summary": cache.memory_summary,
                "model": provider_snapshot.model_id,
                # D38: compression is identity-aware; never inferred.
                "identity_mode": identity_mode,
            },
        )
        from app.services.model_usage import usage_scope
        from app.services.working_summary import normalize_generated_working_summary

        with usage_scope(source="compression", worldline=worldline, conversation_id=conversation_id):
            raw = await method(**kwargs)
        success, summary = normalize_generated_working_summary(raw)
        compression_succeeded = bool(success)
        if not success:
            print(
                f"[History Compression] Session {session_id}: "
                "no working context (no save / no trim)",
                flush=True,
            )
            return
        persisted = await models.save_memory_summary(
            session_id,
            summary,
            worldline=worldline,
            conversation_id=conversation_id,
            expected_epoch=request_epoch,
        )
        if persisted and current():
            cache.memory_summary = summary
            trim()
            print(
                f"[History Compression] Session {session_id}: "
                f"compression successful ({len(summary)} chars)"
            )
    except Exception as e:
        # Broad on purpose: background task; any provider/DB failure must stay
        # contained here and is counted by the compression backoff (#11).
        compression_succeeded = False
        # Type only: provider error text can echo request or chat content.
        logger.warning(
            "[History Compression] Session %s: compression failed (%s)",
            session_id,
            type(e).__name__,
        )
    finally:
        cache.compressing = False
        if compression_succeeded is not None:
            if current():
                _record_compression_outcome(cache, compression_succeeded, session_id)
            else:
                logger.info(
                    "[History Compression] Session %s: conversation changed "
                    "during the request; outcome not counted for backoff",
                    session_id,
                )


async def schedule_history_compression(
    slot: "ConversationSlot", provider: ProviderSnapshot, turn_state: SessionState,
) -> None:
    from app.services.conversation_slots import refresh_cache

    if slot.sealed:
        return
    await refresh_cache(*slot.key)
    cache = slot.cache
    if cache is None or cache.compressing:
        return
    if len(cache.history) <= 2 * config.HISTORY_COMPRESS_THRESHOLD:
        return
    credential = hashlib.sha256(f"{provider.provider_id}\0{turn_state.api_key or ''}".encode()).hexdigest()
    if cache.compression_credential != credential:
        cache.compression_credential = credential
        cache.compression_failures = cache.compression_skip_turns = 0
    if cache.compression_skip_turns > 0:
        cache.compression_skip_turns -= 1
        _cap_history_during_compression_backoff(cache, slot.key[1])
        return
    worldline, session_id, conversation_id = slot.key
    try:
        material_from = await _conversation_material_start(worldline, conversation_id)
    except Exception as exc:
        logger.warning(
            "[History Compression] Session %s: compression failed (%s)",
            session_id,
            type(exc).__name__,
        )
        if slot.cache is cache and not slot.sealed:
            _record_compression_outcome(cache, False, session_id)
        return
    if slot.sealed or slot.cache is not cache or cache.compressing:
        return
    cache.compressing = True
    _schedule_background_task(
        turn_state,
        compress_and_update_history(
            slot, cache, provider,
            api_key=turn_state.api_key,
            identity_mode=turn_state.identity_mode,
            material_from=material_from,
        ),
    )
