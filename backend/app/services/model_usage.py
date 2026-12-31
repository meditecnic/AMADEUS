"""Content-free, best-effort accounting at each paid HTTP request boundary."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import logging
import sqlite3

from app import db
from app.services.usage_report import resolve_price_snapshot

logger = logging.getLogger(__name__)
# (worldline, conversation_id, category, source, purpose)
_context: ContextVar[tuple[db.Worldline | None, str | None, str, str, str]] = ContextVar(
    "model_usage_context", default=(None, None, "background", "unspecified", "background"),
)


@dataclass(frozen=True, slots=True)
class RequestReceiptMeta:
    turn_id: str | None = None
    attempt_no: int | None = None
    context_window: int | None = None
    estimated_input_tokens: int | None = None
    tool_definition_tokens: int | None = None
    history_tokens: int | None = None
    memory_tokens: int | None = None
    sheet_tokens: int | None = None
    attachment_tokens: int | None = None
    compressed_before_send: bool | None = None
    dropped_history_messages: int | None = None


_EMPTY_RECEIPT_META = RequestReceiptMeta()
_receipt_meta: ContextVar[RequestReceiptMeta | None] = ContextVar(
    "model_usage_receipt_meta", default=None,
)


def _current_receipt_meta() -> RequestReceiptMeta:
    return _receipt_meta.get() or _EMPTY_RECEIPT_META


def current_conversation_id() -> str | None:
    return _context.get()[1]


def in_background() -> bool:
    """Whether this request belongs to work that nobody pressed a button for: a subtitle, a memory, a title, a diary."""
    category, source = _context.get()[2], _context.get()[3]
    return category == "background" and source != "unspecified"


def set_chat_context(worldline: str, conversation_id: str | None, *, turn_id: str | None = None) -> None:
    # Called inside the dedicated turn task after its conversation is fixed.
    # Child translation/render tasks inherit this immutable snapshot.
    _context.set((db.normalize_worldline(worldline), conversation_id, "chat", "chat", "chat"))
    _receipt_meta.set(RequestReceiptMeta(turn_id=turn_id))


def _normalize_purpose(source: str, purpose: str | None) -> str:
    candidate = (purpose if purpose is not None else source).strip()
    if not candidate or candidate == "unspecified":
        return "background"
    return candidate


@contextmanager
def usage_scope(
    *,
    source: str,
    purpose: str | None = None,
    worldline: str | None = None,
    conversation_id: str | None = None,
    context_window: int | None = None,
    attempt_no: int | None = None,
):
    previous = _context.get()
    prev_meta = _current_receipt_meta()
    resolved_purpose = _normalize_purpose(source, purpose)
    ctx_token = _context.set((
        db.normalize_worldline(worldline) if worldline else previous[0],
        conversation_id if conversation_id is not None else previous[1],
        "background", source, resolved_purpose,
    ))
    meta_token = _receipt_meta.set(RequestReceiptMeta(
        turn_id=prev_meta.turn_id,
        attempt_no=attempt_no,
        context_window=context_window,
    ))
    try:
        yield
    finally:
        _receipt_meta.reset(meta_token)
        _context.reset(ctx_token)


@contextmanager
def usage_receipt_context(**fields):
    current = _current_receipt_meta()
    updates = {k: v for k, v in fields.items() if k in RequestReceiptMeta.__dataclass_fields__}
    token = _receipt_meta.set(replace(current, **updates))
    try:
        yield
    finally:
        _receipt_meta.reset(token)


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def save_asr_usage(provider_id: str, model_id: str, duration_seconds: float) -> None:
    worldline = _context.get()[0]
    now_iso = datetime.now(timezone.utc).isoformat()
    duration = max(0.0, float(duration_seconds))
    price_version, unit_snapshot, cost_snapshot, currency = resolve_price_snapshot(
        provider_id=provider_id,
        model_id=model_id,
        purpose="asr",
        billing_tier="paid",
        time_utc=now_iso,
        reported=True,
        duration_seconds=duration,
    )
    try:
        with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
            conn.execute(
                """INSERT INTO model_usage
                (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                 input_tokens,output_tokens,cached_tokens,reported,purpose,billing_tier,duration_seconds,
                 attempt_no,price_version,unit_price_snapshot_json,estimated_cost_snapshot,currency)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (now_iso, worldline, None, "chat", "asr", provider_id, model_id,
                 None, None, None, 1, "asr", "paid", duration,
                 1, price_version, unit_snapshot, cost_snapshot, currency),
            )
            conn.commit()
    except Exception:
        logger.warning("model_usage_write_failed")


class Usage:
    def __init__(self, provider_id, model_id):
        self.provider_id, self.model_id = provider_id, model_id
        self.context = _context.get()
        self.meta = _current_receipt_meta()
        self.time = datetime.now(timezone.utc).isoformat()
        self.input = self.output = self.thinking = self.cached = self.cache_write = None
        self._thinking_included_in_output = True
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
            self.input = self.output = self.thinking = self.cached = self.cache_write = None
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
            self.output = _count(usage.get("candidatesTokenCount"))
            self.thinking = _count(usage.get("thoughtsTokenCount"))
            self.cached = _count(usage.get("cachedContentTokenCount"))
            self.cache_write = None
            self._thinking_included_in_output = False
        else:
            self.input = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
            self.output = _count(usage.get("completion_tokens", usage.get("output_tokens")))
            prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
            cached_raw = usage.get(
                "prompt_cache_hit_tokens",
                usage.get("cache_read_input_tokens", prompt_details.get("cached_tokens")),
            )
            self.cached = _count(cached_raw)
            cache_write_raw = usage.get(
                "cache_creation_input_tokens",
                prompt_details.get("cache_creation_input_tokens"),
            )
            self.cache_write = _count(cache_write_raw)
            completion_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
            self.thinking = _count(completion_details.get("reasoning_tokens"))
            self._thinking_included_in_output = True

    def save(self):
        # No request/response content, URLs, credentials or exception text is retained.
        worldline, conversation_id, category, source, purpose = self.context
        input_tokens = self.input
        output_tokens = self.output
        thinking_tokens = self.thinking
        cached_tokens = self.cached
        cache_write_tokens = self.cache_write
        anomalies: list[str] = []
        if (
            input_tokens == 0
            and output_tokens == 0
            and not (cached_tokens or 0)
            and not (thinking_tokens or 0)
            and not (cache_write_tokens or 0)
        ):
            anomalies.append("zero_tokens_on_ok")
            input_tokens = None
            output_tokens = None
            if cached_tokens == 0:
                cached_tokens = None
            if thinking_tokens == 0:
                thinking_tokens = None
            if cache_write_tokens == 0:
                cache_write_tokens = None

        reported = int(input_tokens is not None and output_tokens is not None)
        anomaly_flags = json.dumps(anomalies) if anomalies else None
        price_version, unit_snapshot, cost_snapshot, currency = resolve_price_snapshot(
            provider_id=self.provider_id,
            model_id=self.model_id,
            purpose=purpose,
            billing_tier="unknown",
            time_utc=self.time,
            reported=bool(reported),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cached_tokens=cached_tokens,
            cache_write_tokens=cache_write_tokens,
            thinking_included_in_output=self._thinking_included_in_output,
        )
        meta = self.meta
        attempt_no = meta.attempt_no if meta.attempt_no is not None else 1
        compressed = None if meta.compressed_before_send is None else int(meta.compressed_before_send)
        try:
            with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
                conn.execute(
                    """INSERT INTO model_usage
                    (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                     input_tokens,output_tokens,cached_tokens,reported,purpose,
                     turn_id,attempt_no,context_window,estimated_input_tokens,
                     thinking_tokens,cache_write_tokens,tool_definition_tokens,
                     history_tokens,memory_tokens,sheet_tokens,attachment_tokens,
                     compressed_before_send,dropped_history_messages,
                     price_version,unit_price_snapshot_json,estimated_cost_snapshot,currency,anomaly_flags)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (self.time, worldline, conversation_id, category, source, self.provider_id, self.model_id,
                     input_tokens, output_tokens, cached_tokens, reported, purpose,
                     meta.turn_id, attempt_no, meta.context_window, meta.estimated_input_tokens,
                     thinking_tokens, cache_write_tokens, meta.tool_definition_tokens,
                     meta.history_tokens, meta.memory_tokens, meta.sheet_tokens, meta.attachment_tokens,
                     compressed, meta.dropped_history_messages,
                     price_version, unit_snapshot, cost_snapshot, currency, anomaly_flags),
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
    worldline, conversation_id, category, _source, _purpose = _context.get()
    turn_id = _current_receipt_meta().turn_id
    now_iso = datetime.now(timezone.utc).isoformat()
    price_version, unit_snapshot, cost_snapshot, currency = resolve_price_snapshot(
        provider_id=provider_id,
        model_id=model_id,
        purpose=purpose,
        billing_tier=billing_tier,
        time_utc=now_iso,
        reported=True,
    )

    def save() -> None:
        try:
            with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"), timeout=1)) as conn:
                conn.execute(
                    """INSERT INTO model_usage
                    (time_utc,worldline,conversation_id,category,source,provider_id,model_id,
                     reported,purpose,billing_tier,turn_id,attempt_no,
                     price_version,unit_price_snapshot_json,estimated_cost_snapshot,currency)
                    VALUES (?,?,?,?,?,?,?,1,?,?,?,1,?,?,?,?)""",
                    (now_iso, worldline, conversation_id, category, "web",
                     provider_id, model_id, purpose, billing_tier, turn_id,
                     price_version, unit_snapshot, cost_snapshot, currency),
                )
                conn.commit()
        except Exception:
            logger.warning("lookup_usage_write_failed")

    await asyncio.shield(asyncio.to_thread(save))
