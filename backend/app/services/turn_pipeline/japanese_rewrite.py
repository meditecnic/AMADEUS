"""Say a foreign part of a reply in Japanese, through a separate call that sees nothing else of the chat."""

import asyncio
import hashlib
from contextlib import aclosing

from app.domain.japanese_response_renderer import (
    JAPANESE_RENDERER_SYSTEM_PROMPT,
    build_japanese_renderer_history,
    is_valid_rendered_japanese,
    normalize_rendered_japanese,
)
from app.security.guard import exposes_prompt
from app.services.model_catalog import model_catalog
from app.services.provider_registry import ProviderSnapshot
from app.services.turn_pipeline.model_request import open_stream
from app.services.turn_pipeline.session_state import SessionState

# What follows in the reply waits for the rewrite, so a stalled one is given up early.
_TIMEOUT_SECONDS = 30.0


def _renderer_register(session: SessionState) -> str:
    """Match Kurisu's turn register (plain vs polite) without adding session state."""
    compiled = getattr(session, "turn_compiled_prompt", None)
    inputs = getattr(compiled, "inputs", None)
    identity_mode = getattr(inputs, "identity_mode", None) or getattr(
        session, "identity_mode", "okabe"
    )
    if identity_mode != "self":
        return "plain"
    familiarity = getattr(inputs, "familiarity", None)
    return "polite" if familiarity in (None, "initial") else "plain"


def _renderer_reasoning_effort(control) -> str | None:
    """Use low reasoning when offered so voice/register holds; else protocol minimum."""
    if control is None:
        return None
    if "low" in control.values:
        return "low"
    return control.options[0][0]


async def rewrite_in_japanese(
    text: str,
    *,
    provider,
    provider_snapshot: ProviderSnapshot | None,
    session: SessionState,
    partial: bool,
) -> str | None:
    """The same words in her Japanese, or None.

    The call gets neither history, persona prompt, memory nor tool results: those already shaped the
    draft, and carrying them along made DeepSeek answer in the language of the chat again.
    """
    provider_id = provider_snapshot.provider_id if provider_snapshot is not None else session.provider_id
    model_id = provider_snapshot.model_id if provider_snapshot is not None else session.model
    control = model_catalog.control_for(provider_id, model_id, getattr(provider, "base_url", None))
    parts: list[str] = []
    stream_gen = None
    outcome = "ok"
    try:
        stream_gen = open_stream(provider, {
            "active_history": build_japanese_renderer_history(
                text, register=_renderer_register(session), partial=partial,
            ),
            "memory_summary": "",
            "api_key": session.api_key,
            "system_prompt": JAPANESE_RENDERER_SYSTEM_PROMPT,
            "temperature": 0.0,
            "tools": None,
            "tool_choice": None,
            "model": model_id,
            "reasoning_effort": _renderer_reasoning_effort(control),
            "isolated": True,
        })
        session.active_streams.add(stream_gen)
        async with asyncio.timeout(_TIMEOUT_SECONDS), aclosing(stream_gen) as stream:
            async for chunk in stream:
                parts.append(str(chunk.get("content") or ""))
    except Exception as exc:
        # Provider adapters raise arbitrary types; whatever it was, the draft is shown instead.
        outcome = f"provider_error={type(exc).__name__}"
    finally:
        if stream_gen is not None:
            session.active_streams.discard(stream_gen)
    rewritten = normalize_rendered_japanese("".join(parts))
    if outcome == "ok" and (exposes_prompt(rewritten) or not is_valid_rendered_japanese(rewritten)):
        outcome = f"rejected len={len(rewritten)}"
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]
    print(f"[LanguageRenderer] {outcome} source_sha256={digest}", flush=True)
    return rewritten if outcome == "ok" else None
