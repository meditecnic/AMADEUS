"""Content-free, best-effort accounting at each paid HTTP request boundary."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
import sqlite3

from app import db

logger = logging.getLogger(__name__)
_context: ContextVar[tuple[db.Worldline | None, str | None, str, str]] = ContextVar(
    "model_usage_context", default=(None, None, "background", "unspecified"),
)


def current_conversation_id() -> str | None:
    return _context.get()[1]


def set_chat_context(worldline: str, conversation_id: str | None) -> None:
    # Called inside the dedicated turn task after its conversation is fixed.
    # Child translation/render tasks inherit this immutable snapshot.
    _context.set((db.normalize_worldline(worldline), conversation_id, "chat", "chat"))


@contextmanager
def usage_scope(*, source: str, worldline: str | None = None, conversation_id: str | None = None):
    previous = _context.get()
    token = _context.set((
        db.normalize_worldline(worldline) if worldline else previous[0],
        conversation_id if conversation_id is not None else previous[1],
        "background", source,
    ))
    try:
        yield
    finally:
        _context.reset(token)


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def save_asr_usage(provider_id: str, model_id: str, duration_seconds: float) -> None:
    worldline = _context.get()[0]
    try:
        with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
            conn.execute(
                """INSERT INTO model_usage
                (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                 input_tokens,output_tokens,cached_tokens,reported,purpose,billing_tier,duration_seconds)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (datetime.now(timezone.utc).isoformat(), worldline, None, "chat", "asr", provider_id, model_id,
                 None, None, None, 1, "asr", "paid", max(0.0, float(duration_seconds))),
            )
            conn.commit()
    except Exception:
        logger.warning("model_usage_write_failed")


class Usage:
    def __init__(self, provider_id, model_id):
        self.provider_id, self.model_id = provider_id, model_id
        self.context = _context.get()
        self.time = datetime.now(timezone.utc).isoformat()
        self.input = self.output = self.cached = None
        self.invalid = False
        self.started = False

    def observe(self, payload):
        if self.invalid:
            return
        try:
            self._observe(payload)
        except Exception:
            # Provider accounting metadata is untrusted. A malformed report must
            # never interrupt the reply or leave partially parsed token counts.
            self.input = self.output = self.cached = None
            self.invalid = True

    def _observe(self, payload):
        if not isinstance(payload, dict):
            return
        usage = payload.get("usage") or payload.get("usageMetadata")
        if not isinstance(usage, dict):
            return
        # Streaming reports are cumulative: keep the final report, never sum chunks.
        if "promptTokenCount" in usage:
            self.input = _count(usage.get("promptTokenCount"))
            output = _count(usage.get("candidatesTokenCount"))
            thoughts = _count(usage.get("thoughtsTokenCount"))
            self.output = (output or 0) + (thoughts or 0) if output is not None else None
            self.cached = _count(usage.get("cachedContentTokenCount"))
        else:
            self.input = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
            self.output = _count(usage.get("completion_tokens", usage.get("output_tokens")))
            details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
            self.cached = _count(usage.get("prompt_cache_hit_tokens", details.get("cached_tokens")))

    def save(self):
        # No request/response content, URLs, credentials or exception text is retained.
        try:
            with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
                conn.execute(
                    """INSERT INTO model_usage
                    (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                     input_tokens,output_tokens,cached_tokens,reported,purpose)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (self.time, *self.context, self.provider_id, self.model_id,
                     self.input, self.output, self.cached,
                     int(self.input is not None and self.output is not None), self.context[2]),
                )
                conn.commit()
        except Exception:
            logger.warning("model_usage_write_failed")


@asynccontextmanager
async def usage_call(provider_id: str, model_id: str):
    usage = Usage(provider_id, model_id)
    try:
        yield usage
    finally:
        # Rejected/unconnected requests are not billable. After a successful
        # response starts, retain the attempt even on cancellation or truncation.
        if usage.started:
            await asyncio.shield(asyncio.to_thread(usage.save))


async def record_lookup(provider_id: str, model_id: str, purpose: str, billing_tier: str) -> None:
    """One answered search or page read, counted per service in 06 用量; no query, link or text is kept."""
    worldline, conversation_id, category, _source = _context.get()

    def save() -> None:
        try:
            with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
                conn.execute(
                    """INSERT INTO model_usage
                    (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                     reported,purpose,billing_tier)
                    VALUES (?,?,?,?,?,?,?,1,?,?)""",
                    (datetime.now(timezone.utc).isoformat(), worldline, conversation_id, category, "web",
                     provider_id, model_id, purpose, billing_tier),
                )
                conn.commit()
        except Exception:
            logger.warning("lookup_usage_write_failed")

    await asyncio.shield(asyncio.to_thread(save))


def _save_ocr_usage_sync(
    *,
    time_utc: str,
    worldline: str | None,
    conversation_id: str | None,
    provider_id: str,
    model_id: str,
    pages: int,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    try:
        with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
            conn.execute(
                """INSERT INTO model_usage
                (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                 input_tokens,output_tokens,cached_tokens,reported,purpose,billing_tier,pages)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    time_utc,
                    db.normalize_worldline(worldline) if worldline else None,
                    conversation_id,
                    "chat",
                    "ocr",
                    provider_id,
                    model_id,
                    _count(input_tokens),
                    _count(output_tokens),
                    None,
                    1,
                    "ocr",
                    "paid",
                    max(0, int(pages)),
                ),
            )
            conn.commit()
    except Exception:
        logger.warning("model_usage_write_failed")


async def record_ocr_usage(
    *,
    worldline: str | None,
    conversation_id: str | None,
    pages: int,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    provider_id: str = "deepseek",
    model_id: str = "deepseek-ocr",
) -> None:
    await asyncio.shield(
        asyncio.to_thread(
            _save_ocr_usage_sync,
            time_utc=datetime.now(timezone.utc).isoformat(),
            worldline=worldline,
            conversation_id=conversation_id,
            provider_id=provider_id,
            model_id=model_id,
            pages=pages,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    )
