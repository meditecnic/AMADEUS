"""Local usage totals and catalogue-price estimates, without currency conversion."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import math
import sqlite3

from app import db
from app.services.model_catalog import model_catalog

_PLAN = "chatgpt"
_PLAN_PURPOSES = ("chat", "translation", "memory", "title", "diary", "compression", "other")
_SNAPSHOT_PRICE_KEYS = (
    "currency", "as_of", "input", "output", "cached_input", "cache_write",
    "per_page", "per_second", "per_call", "max_input_tokens",
)


def _resolve_scheduled_price(price: dict | None, time_utc: str) -> tuple[dict | None, str | None]:
    if price is None or not price.get("schedule"):
        return price, None
    try:
        instant = datetime.fromisoformat(time_utc)
    except (TypeError, ValueError):
        return None, None
    if instant.tzinfo is None:
        return None, None
    instant = instant.astimezone(timezone.utc)
    minute = instant.hour * 60 + instant.minute
    schedule = price["schedule"]
    tier = "peak" if (
        instant.weekday() in schedule["weekdays"]
        and any(start <= minute < end for start, end in schedule["utc_windows"])
    ) else "off_peak"
    return {**price, **schedule[tier]}, tier


def _price_at(price: dict | None, time_utc: str) -> dict | None:
    resolved, _tier = _resolve_scheduled_price(price, time_utc)
    return resolved


def _rate(pricing: dict | None, name: str) -> Decimal | None:
    value = pricing.get(name) if isinstance(pricing, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return Decimal(str(value))


def _currency(pricing: dict | None) -> str | None:
    code = pricing.get("currency") if isinstance(pricing, dict) else None
    return code.strip() if isinstance(code, str) and code.strip() else None


def _unit_cost_values(
    purpose: str, pricing: dict | None, pages: int | None, duration_seconds: float | None,
) -> Decimal | None:
    if purpose == "ocr":
        rate, quantity = _rate(pricing, "per_page"), pages
    elif (rate := _rate(pricing, "per_second")) is not None:
        quantity = duration_seconds
    else:
        rate, quantity = _rate(pricing, "per_call"), 1
    if rate is None or quantity is None:
        return None
    return Decimal(str(quantity)) * rate


def _token_cost(
    price: dict,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int | None,
    thinking_tokens: int | None,
    cache_write_tokens: int | None,
    thinking_included_in_output: bool,
) -> Decimal | None:
    input_rate = _rate(price, "input")
    output_rate = _rate(price, "output")
    cached_rate = _rate(price, "cached_input")
    if input_rate is None or output_rate is None or cached_rate is None:
        return None
    cached = min(cached_tokens or 0, input_tokens)
    billable_output = output_tokens + (0 if thinking_included_in_output else (thinking_tokens or 0))
    total_millionths = (
        Decimal(input_tokens - cached) * input_rate
        + Decimal(billable_output) * output_rate
        + Decimal(cached) * cached_rate
    )
    if cache_write_tokens:
        cache_write_rate = _rate(price, "cache_write")
        if cache_write_rate is not None:
            total_millionths += Decimal(cache_write_tokens) * cache_write_rate
    return total_millionths / Decimal(1_000_000)


def resolve_price_snapshot(
    *,
    provider_id: str,
    model_id: str,
    purpose: str,
    billing_tier: str,
    time_utc: str,
    reported: bool,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    thinking_tokens: int | None = None,
    cached_tokens: int | None = None,
    cache_write_tokens: int | None = None,
    pages: int | None = None,
    duration_seconds: float | None = None,
    thinking_included_in_output: bool = True,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Freeze catalog version, unit rates, currency, and exact Decimal cost at write time."""
    if provider_id == _PLAN or billing_tier == "free_pool":
        return None, None, None, None
    base_pricing = model_catalog.pricing_for(provider_id, model_id)
    if base_pricing is None:
        return None, None, None, None
    as_of = base_pricing.get("as_of")
    stamp = as_of if isinstance(as_of, str) and as_of else model_catalog.verified_at
    price_version = f"v{model_catalog.version}:{stamp}"
    effective_price, window_tier = _resolve_scheduled_price(base_pricing, time_utc)
    if effective_price is None:
        return price_version, None, None, None
    currency = _currency(effective_price)
    unit_snapshot = {k: effective_price[k] for k in _SNAPSHOT_PRICE_KEYS if k in effective_price}
    if window_tier is not None:
        unit_snapshot["window_tier"] = window_tier
    unit_price_snapshot_json = json.dumps(unit_snapshot, sort_keys=True, separators=(",", ":"))
    if not reported or currency is None:
        return price_version, unit_price_snapshot_json, None, currency
    if purpose in ("ocr", "asr"):
        amount = _unit_cost_values(purpose, effective_price, pages, duration_seconds)
        return price_version, unit_price_snapshot_json, (str(amount) if amount is not None else None), currency
    if input_tokens is None or output_tokens is None:
        return price_version, unit_price_snapshot_json, None, currency
    limit = effective_price.get("max_input_tokens")
    if limit is not None and input_tokens > limit:
        return price_version, unit_price_snapshot_json, None, currency
    amount = _token_cost(
        effective_price,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        thinking_tokens=thinking_tokens,
        cache_write_tokens=cache_write_tokens,
        thinking_included_in_output=thinking_included_in_output,
    )
    return price_version, unit_price_snapshot_json, (str(amount) if amount is not None else None), currency


def _parse_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def usage_report(period: str, conversation_id: str | None, tz: int, *, now=None) -> dict:
    clauses, params = [], []
    if period == "conversation":
        clauses.append("conversation_id=?")
        params.append(conversation_id)
    elif period == "month":
        local = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(minutes=tz)))
        start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        clauses.extend(["time_utc>=?", "time_utc<?"])
        params.extend([start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat()])
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    groups: dict[tuple[str, str, str, str], dict] = {}
    group_has_snapshot: dict[tuple[str, str, str, str], bool] = {}
    catalog_cache: dict[tuple[str, str], dict | None] = {}
    plan: dict[str, dict] = {}
    totals: dict[str, Decimal] = {}
    unpriced: list[dict[str, str]] = []
    unpriced_seen: set[tuple[str, str]] = set()
    with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"))) as conn:
        # One cursor = one consistent SQLite read snapshot. Iterate, don't load history.
        cursor = conn.execute("SELECT * FROM model_usage" + where, params)
        cols = {desc[0]: i for i, desc in enumerate(cursor.description or ())}
        i_time = cols["time_utc"]
        i_source = cols["source"]
        i_provider = cols["provider_id"]
        i_model = cols["model_id"]
        i_input = cols["input_tokens"]
        i_output = cols["output_tokens"]
        i_cached = cols["cached_tokens"]
        i_reported = cols["reported"]
        i_purpose = cols["purpose"]
        i_tier = cols["billing_tier"]
        i_pages = cols["pages"]
        i_duration = cols["duration_seconds"]
        i_thinking = cols.get("thinking_tokens")
        i_cache_write = cols.get("cache_write_tokens")
        i_price_version = cols.get("price_version")
        i_unit_snapshot = cols.get("unit_price_snapshot_json")
        i_cost_snapshot = cols.get("estimated_cost_snapshot")
        i_currency = cols.get("currency")

        for row in cursor:
            provider_id = row[i_provider]
            model_id = row[i_model]
            purpose = row[i_purpose]
            if provider_id == _PLAN:
                source = row[i_source]
                plan_purpose = purpose if purpose in _PLAN_PURPOSES else (source if source in _PLAN_PURPOSES else "other")
                sent = plan.get(plan_purpose)
                if sent is None:
                    sent = {"purpose": plan_purpose, "calls": 0, "input_tokens": None, "output_tokens": None}
                    plan[plan_purpose] = sent
                sent["calls"] += 1
                in_tok = row[i_input]
                if in_tok is not None:
                    sent["input_tokens"] = (sent["input_tokens"] or 0) + in_tok
                out_tok = row[i_output]
                if out_tok is not None:
                    sent["output_tokens"] = (sent["output_tokens"] or 0) + out_tok
                continue

            tier = row[i_tier]
            key = (provider_id, model_id, purpose, tier)
            free = tier == "free_pool"
            group = groups.get(key)
            if group is None:
                if free:
                    pricing = None
                else:
                    pm_key = (provider_id, model_id)
                    if pm_key not in catalog_cache:
                        catalog_cache[pm_key] = model_catalog.pricing_for(provider_id, model_id)
                    pricing = catalog_cache[pm_key]
                group = {
                    "provider_id": provider_id, "model_id": model_id, "purpose": purpose, "billing_tier": tier,
                    "calls": 0, "input_tokens": None, "output_tokens": None, "cached_tokens": None,
                    "pages": None, "duration_seconds": None,
                    "unreported_calls": 0, "unestimated_calls": 0,
                    "pricing": pricing, "estimated_cost": None,
                }
                groups[key] = group

            group["calls"] += 1
            reported = bool(row[i_reported])
            if not reported:
                group["unreported_calls"] += 1
            in_tok = row[i_input]
            if in_tok is not None:
                group["input_tokens"] = (group["input_tokens"] or 0) + in_tok
            out_tok = row[i_output]
            if out_tok is not None:
                group["output_tokens"] = (group["output_tokens"] or 0) + out_tok
            cached_tok = row[i_cached]
            if cached_tok is not None:
                group["cached_tokens"] = (group["cached_tokens"] or 0) + cached_tok
            pages = row[i_pages]
            if pages is not None:
                group["pages"] = (group["pages"] or 0) + pages
            duration = row[i_duration]
            if duration is not None:
                group["duration_seconds"] = (group["duration_seconds"] or 0) + duration

            if free:
                continue

            snapshot_cost_raw = row[i_cost_snapshot] if i_cost_snapshot is not None else None
            snapshot_currency = row[i_currency] if i_currency is not None else None
            if snapshot_cost_raw is not None and isinstance(snapshot_currency, str) and snapshot_currency.strip():
                snapshot_amount = _parse_decimal(snapshot_cost_raw)
                if snapshot_amount is not None:
                    cur = snapshot_currency.strip()
                    group["estimated_cost"] = (group["estimated_cost"] or Decimal(0)) + snapshot_amount
                    totals[cur] = totals.get(cur, Decimal(0)) + snapshot_amount
                    group_has_snapshot[key] = True
                    continue

            if not reported:
                group["unestimated_calls"] += 1
                continue

            has_write_snapshot = (
                (i_price_version is not None and row[i_price_version] is not None)
                or (i_unit_snapshot is not None and row[i_unit_snapshot] is not None)
            )
            if has_write_snapshot:
                group["unestimated_calls"] += 1
                continue

            # Legacy pre-snapshot row: fall back to live catalog lookup.
            if purpose in ("ocr", "asr"):
                amount = _unit_cost_values(purpose, group["pricing"], pages, duration)
                currency = _currency(group["pricing"])
                if amount is None or currency is None:
                    group["unestimated_calls"] += 1
                    continue
                group["estimated_cost"] = (group["estimated_cost"] or Decimal(0)) + amount
                totals[currency] = totals.get(currency, Decimal(0)) + amount
                continue

            price = _price_at(group["pricing"], row[i_time])
            currency = _currency(price)
            limit = price.get("max_input_tokens") if price else None
            if not price or currency is None or in_tok is None or out_tok is None or (limit is not None and in_tok > limit):
                group["unestimated_calls"] += 1
                continue
            thinking_tok = row[i_thinking] if i_thinking is not None else None
            cache_write_tok = row[i_cache_write] if i_cache_write is not None else None
            amount = _token_cost(
                price,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_tokens=cached_tok,
                thinking_tokens=thinking_tok,
                cache_write_tokens=cache_write_tok,
                thinking_included_in_output=(provider_id != "gemini"),
            )
            if amount is None:
                group["unestimated_calls"] += 1
                continue
            group["estimated_cost"] = (group["estimated_cost"] or Decimal(0)) + amount
            totals[currency] = totals.get(currency, Decimal(0)) + amount

    result = sorted(groups.values(), key=lambda g: (g["provider_id"], g["model_id"], g["purpose"], g["billing_tier"]))
    for group in result:
        key = (group["provider_id"], group["model_id"], group["purpose"], group["billing_tier"])
        if group["pricing"] is None and group["billing_tier"] != "free_pool" and not group_has_snapshot.get(key):
            pm_key = (group["provider_id"], group["model_id"])
            if pm_key not in unpriced_seen:
                unpriced_seen.add(pm_key)
                unpriced.append({"provider_id": group["provider_id"], "model_id": group["model_id"]})
        if group["estimated_cost"] is not None:
            group["estimated_cost"] = float(group["estimated_cost"])
    return {
        "estimate": True, "range": period, "tz": tz, "groups": result,
        "plan": [plan[purpose] for purpose in _PLAN_PURPOSES if purpose in plan],
        "totals_by_currency": {k: float(v) for k, v in sorted(totals.items())},
        "unreported_calls": sum(g["unreported_calls"] for g in result),
        "unpriced_models": unpriced,
    }
