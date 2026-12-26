"""Local usage totals and catalogue-price estimates, without currency conversion."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import sqlite3

from app import db
from app.services.model_catalog import model_catalog

_PLAN = "chatgpt"
_PLAN_PURPOSES = ("chat", "translation", "memory", "title", "diary", "compression", "other")


def _price_at(price: dict | None, time_utc: str) -> dict | None:
    if price is None or not price.get("schedule"):
        return price
    try:
        instant = datetime.fromisoformat(time_utc)
    except (TypeError, ValueError):
        return None
    if instant.tzinfo is None:
        return None
    instant = instant.astimezone(timezone.utc)
    minute = instant.hour * 60 + instant.minute
    schedule = price["schedule"]
    peak = instant.weekday() in schedule["weekdays"] and any(
        start <= minute < end for start, end in schedule["utc_windows"]
    )
    return {**price, **schedule["peak" if peak else "off_peak"]}


def _rate(pricing: dict | None, name: str) -> Decimal | None:
    value = pricing.get(name) if isinstance(pricing, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return Decimal(str(value))


def _currency(pricing: dict | None) -> str | None:
    code = pricing.get("currency") if isinstance(pricing, dict) else None
    return code.strip() if isinstance(code, str) and code.strip() else None


def _unit_cost(purpose: str, pricing: dict | None, row) -> Decimal | None:
    if purpose == "ocr":
        rate, quantity = _rate(pricing, "per_page"), row["pages"]
    elif (rate := _rate(pricing, "per_second")) is not None:
        quantity = row["duration_seconds"]
    else:
        rate, quantity = _rate(pricing, "per_call"), 1
    if rate is None or quantity is None:
        return None
    return Decimal(str(quantity)) * rate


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
    groups, plan, totals, unpriced = {}, {}, {}, []
    with closing(sqlite3.connect(db._resolve_path("steins_gate", "control"))) as conn:
        conn.row_factory = sqlite3.Row
        # One cursor = one consistent SQLite read snapshot. Iterate, don't load history.
        for row in conn.execute("SELECT * FROM model_usage" + where, params):
            if row["provider_id"] == _PLAN:
                purpose = row["source"] if row["source"] in _PLAN_PURPOSES else "other"
                sent = plan.setdefault(purpose, {"purpose": purpose, "calls": 0, "input_tokens": None, "output_tokens": None})
                sent["calls"] += 1
                for name in ("input_tokens", "output_tokens"):
                    if row[name] is not None:
                        sent[name] = (sent[name] or 0) + row[name]
                continue
            key = row["provider_id"], row["model_id"], row["purpose"], row["billing_tier"]
            free = key[3] == "free_pool"
            if key not in groups:
                pricing = None if free else model_catalog.pricing_for(*key[:2])
                groups[key] = {
                    "provider_id": key[0], "model_id": key[1], "purpose": key[2], "billing_tier": key[3],
                    "calls": 0, "input_tokens": None, "output_tokens": None, "cached_tokens": None,
                    "pages": None, "duration_seconds": None,
                    "unreported_calls": 0, "unestimated_calls": 0,
                    "pricing": pricing, "estimated_cost": None,
                }
                if pricing is None and not free and {"provider_id": key[0], "model_id": key[1]} not in unpriced:
                    unpriced.append({"provider_id": key[0], "model_id": key[1]})
            group = groups[key]
            group["calls"] += 1
            group["unreported_calls"] += not row["reported"]
            for name in ("input_tokens", "output_tokens", "cached_tokens", "pages", "duration_seconds"):
                if row[name] is not None:
                    group[name] = (group[name] or 0) + row[name]
            if free:
                continue
            if group["purpose"] in ("ocr", "asr"):
                amount = _unit_cost(group["purpose"], group["pricing"], row)
                currency = _currency(group["pricing"])
                if amount is None or currency is None:
                    group["unestimated_calls"] += 1
                    continue
                group["estimated_cost"] = (group["estimated_cost"] or Decimal(0)) + amount
                totals[currency] = totals.get(currency, Decimal(0)) + amount
                continue
            price = _price_at(group["pricing"], row["time_utc"])
            currency = _currency(price)
            limit = price.get("max_input_tokens") if price else None
            if not price or currency is None or not row["reported"] or (limit is not None and row["input_tokens"] > limit):
                group["unestimated_calls"] += 1
                continue
            cached = min(row["cached_tokens"] or 0, row["input_tokens"])
            amount = sum((
                Decimal(row["input_tokens"] - cached) * Decimal(str(price["input"])),
                Decimal(row["output_tokens"]) * Decimal(str(price["output"])),
                Decimal(cached) * Decimal(str(price["cached_input"])),
            )) / Decimal(1_000_000)
            group["estimated_cost"] = (group["estimated_cost"] or Decimal(0)) + amount
            totals[currency] = totals.get(currency, Decimal(0)) + amount
    result = sorted(groups.values(), key=lambda g: (g["provider_id"], g["model_id"], g["purpose"], g["billing_tier"]))
    for group in result:
        if group["estimated_cost"] is not None:
            group["estimated_cost"] = float(group["estimated_cost"])
    return {"estimate": True, "range": period, "tz": tz, "groups": result,
            "plan": [plan[purpose] for purpose in _PLAN_PURPOSES if purpose in plan],
            "totals_by_currency": {k: float(v) for k, v in sorted(totals.items())},
            "unreported_calls": sum(g["unreported_calls"] for g in result),
            "unpriced_models": unpriced}
