from app import config, models
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.provider_runtime import deepseek_service, provider_registry
from app.services.turn_pipeline.background_tasks import _schedule_background_task
from app.services.turn_pipeline.language_gate import _language_safe_prompt_history
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.translation import _supported_kwargs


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


def _record_compression_outcome(session: "SessionState", succeeded: bool) -> None:
    """Update the backoff state; the caller holds ``session.lock``."""
    if succeeded:
        session.compression_failures = 0
        session.compression_skip_turns = 0
        return
    session.compression_failures += 1
    session.compression_skip_turns = _compression_backoff_turns(
        session.compression_failures
    )
    logger.warning(
        "[History Compression] Session %s: %d consecutive failure(s); "
        "next attempt after %d eligible turn(s)",
        session.session_id,
        session.compression_failures,
        session.compression_skip_turns,
    )


def _compression_trigger_messages() -> int:
    """Count a full exchange beyond the threshold for the backoff cap."""
    return 2 * (config.HISTORY_COMPRESS_THRESHOLD + 1)


def _compression_outcome_is_current(
    session: "SessionState",
    request_session: "SessionState | None",
    worldline: str,
    revision: int,
    conversation_id: str | None,
    request_epoch: int | None,
) -> bool:
    """True when the session still matches what the request was issued for.

    A compression result that arrives after a conversation/worldline switch,
    a reconnect (new revision) or an erasure (new content epoch) describes a
    state that no longer exists, so it must not move the backoff counters.
    The caller holds ``session.lock``.
    """
    return (
        session is request_session
        and request_epoch is not None
        and session.worldline == worldline
        and session.revision == revision
        and getattr(session, "conversation_id", None) == conversation_id
        and session.content_epoch == request_epoch
    )


async def _cap_history_during_compression_backoff(session: "SessionState") -> None:
    """Keep the prompt window bounded while compression is backing off.

    Once history exceeds twice the trigger length, drop the oldest in-memory
    rows back to the trigger length with the same front slice a compression
    applies. Durable history and the stored summary are untouched. Never runs
    while a compression task is in flight, whose own slice assumes the rows it
    snapshotted are still at the front.
    """
    keep = _compression_trigger_messages()
    async with session.lock:
        if session.compressing:
            return
        history = session.history
        if len(history) <= 2 * keep:
            return
        dropped = len(history) - keep
        session.history = history[dropped:]
    logger.warning(
        "[History Compression] Session %s: backoff active; dropped %d oldest "
        "in-memory messages (durable history untouched)",
        session.session_id,
        dropped,
    )


async def compress_and_update_history(
    session_id: str,
    current_history: list,
    worldline: str = "steins_gate",
    revision: int = 0,
    conversation_id: str | None = None,
    provider_snapshot: ProviderSnapshot | None = None,
    *,
    turn_state: SessionState | None = None,
):
    """
    Asynchronously compress older conversation history and update session state safely.
    Keeps the recent raw dialogue window.
    Preserves any new messages added during the compression network call.
    """
    from app.routers.chat_ws import sessions

    keep_count = config.HISTORY_RAW_KEEP_MESSAGES
    if len(current_history) <= keep_count:
        session_data = sessions.get(session_id)
        if session_data:
            async with session_data.lock:
                session_data.compressing = False
        return
        
    to_compress = current_history[:-keep_count]
    prompt_history = _language_safe_prompt_history(to_compress)
    N = len(to_compress)
    
    print(f"[History Compression] Session {session_id}: Compressing {N} messages...")
    new_summary = None
    # Audit #11: True/False feed the backoff; None (stale snapshot, nothing
    # promptable) leaves it unchanged.
    compression_succeeded = None
    # Session state the request is issued against; recorded before any await
    # so a late outcome can be checked against it in ``finally``.
    request_session = None
    request_epoch = None
    try:
        session_data = sessions.get(session_id)
        if session_data:
            if (session_data.worldline != worldline or session_data.revision != revision
                    or session_data.conversation_id != conversation_id or session_data.erasure_pending):
                return
            request_session = session_data
            request_epoch = session_data.content_epoch
            if not prompt_history:
                # Durable/API history stays untouched. Only the in-memory prompt
                # window discards old assistant output that never met the
                # Japanese publication contract.
                async with session_data.lock:
                    if (
                        session_data.worldline != worldline
                        or session_data.revision != revision
                        or getattr(session_data, "conversation_id", None) != conversation_id
                    ):
                        return
                    del session_data._history[:N]
                print(
                    f"[History Compression] Session {session_id}: "
                    f"discarded {N} non-promptable old messages",
                    flush=True,
                )
                return
            if provider_snapshot is None:
                registered = provider_registry.snapshot(
                    session_data.provider_id,
                    session_data.model,
                )
                provider_snapshot = ProviderSnapshot(
                    registered.provider_id,
                    registered.model_id,
                    registered.capabilities,
                    deepseek_service if registered.provider_id == "deepseek" else registered.adapter,
                    context_window=registered.context_window,
                    max_output_tokens=registered.max_output_tokens,
                )
            provider_snapshot.require(ProviderTask.COMPRESSION)
            method = provider_snapshot.adapter.compress_history
            kwargs = _supported_kwargs(
                method,
                {
                    "history": prompt_history,
                    "api_key": (turn_state or session_data).api_key,
                    "old_summary": session_data.memory_summary,
                    "model": provider_snapshot.model_id,
                    # D38: compression is identity-aware; never inferred.
                    "identity_mode": session_data.identity_mode,
                },
            )
            from app.services.working_summary import (
                normalize_generated_working_summary,
            )

            summary_epoch = session_data.content_epoch
            from app.services.model_usage import usage_scope

            with usage_scope(source="compression", worldline=worldline, conversation_id=conversation_id):
                raw = await method(**kwargs)
            success, summary = normalize_generated_working_summary(raw)
            compression_succeeded = bool(success)
            if not success:
                # Failure ('' / whitespace / provider error / reserved marker):
                # no save, no history trim; previous safe runtime summary stays.
                print(
                    f"[History Compression] Session {session_id}: "
                    "no working context (no save / no trim)",
                    flush=True,
                )
            else:
                persisted = await models.save_memory_summary(
                    session_id,
                    summary,
                    worldline=worldline,
                    conversation_id=conversation_id,
                    expected_epoch=summary_epoch,
                )
                if not persisted:
                    return
                async with session_data.lock:
                    if (
                        session_data.worldline != worldline
                        or session_data.revision != revision
                        or getattr(session_data, "conversation_id", None) != conversation_id
                        or session_data.content_epoch != summary_epoch
                    ):
                        return
                    session_data.memory_summary = summary
                    del session_data._history[:N]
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
        session_data = sessions.get(session_id)
        if session_data:
            async with session_data.lock:
                session_data.compressing = False
                if compression_succeeded is not None:
                    if _compression_outcome_is_current(
                        session_data,
                        request_session,
                        worldline,
                        revision,
                        conversation_id,
                        request_epoch,
                    ):
                        _record_compression_outcome(session_data, compression_succeeded)
                    else:
                        logger.info(
                            "[History Compression] Session %s: session changed "
                            "during the request; outcome not counted for backoff",
                            session_id,
                        )


async def schedule_history_compression(
    session: SessionState, provider: ProviderSnapshot, *, turn_state: SessionState | None = None,
) -> None:
    if len(session.history) <= 2 * config.HISTORY_COMPRESS_THRESHOLD or session.compressing:
        return
    if session.compression_skip_turns > 0:
        session.compression_skip_turns -= 1
        await _cap_history_during_compression_backoff(session)
        return
    session.compressing = True
    kwargs = {"turn_state": turn_state} if turn_state is not None else {}
    _schedule_background_task(
        session,
        compress_and_update_history(
            session.session_id, session.history, session.worldline, session.revision,
            session.conversation_id, provider, **kwargs,
        ),
    )
