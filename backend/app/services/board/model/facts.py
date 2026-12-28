"""Convert quoted quantities to integer base units. Only the desktop solves the scene."""

from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import from_json

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")]
Label = Annotated[str, Field(min_length=1, max_length=48, pattern=r"^[^\x00-\x1f<>\x7f]+$")]


class Facts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Step(Facts):
    id: Key
    name: Label
    duration: str | None
    after: list[Key] = Field(default_factory=list, max_length=24)


class Travel(Facts):
    event: Label
    deadline: str
    start: str | None = None
    lead: str = ""
    steps: list[Step] = Field(min_length=1, max_length=24)


class Item(Facts):
    id: Key
    name: Label
    amount: str | None
    count: str = ""
    fixed: bool = False


class Packing(Facts):
    limit: str
    items: list[Item] = Field(min_length=1, max_length=24)
    total: str = ""
    people: str = ""


def validate_plan(plan: object) -> bool:
    """Check the stored shape before a plan reaches a client renderer."""
    if not isinstance(plan, dict) or plan.get("kind") not in {"time", "load"}:
        return False
    if plan["kind"] == "time":
        steps = plan.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 24:
            return False
        if not _valid_integer(plan.get("deadline"), 2879) or not _valid_integer(plan.get("lead", 0), 1440):
            return False
        if "start" in plan and not _valid_integer(plan.get("start"), 2879):
            return False
        if not isinstance(plan.get("event"), str) or not plan["event"].strip():
            return False
        ids: set[str] = set()
        for step in steps:
            if not isinstance(step, dict) or not _valid_part(step, ids):
                return False
            if step.get("minutes") is not None and not _valid_integer(step["minutes"], 1440):
                return False
            after = step.get("after", [])
            if not isinstance(after, list) or any(not isinstance(item, str) for item in after):
                return False
            if len(after) != len(set(after)):
                return False
        known = {step["id"] for step in steps}
        if any(item not in known for step in steps for item in step.get("after", [])):
            return False
        return not _has_cycle(steps)
    items = plan.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 24:
        return False
    if plan.get("unit") not in {"g", "fen", "ml"} or not _valid_integer(plan.get("limit"), 10**9):
        return False
    if "people" in plan and not _valid_integer(plan.get("people"), 100, minimum=1):
        return False
    ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not _valid_part(item, ids):
            return False
        if item.get("amount") is not None and not _valid_integer(item["amount"], 10**9):
            return False
        if "count" in item and not _valid_integer(item["count"], 10000, minimum=1):
            return False
        if "fixed" in item and not isinstance(item["fixed"], bool):
            return False
        if "outside" in item and not isinstance(item["outside"], bool):
            return False
    return True


def _valid_integer(value: object, maximum: int, *, minimum: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


def _valid_part(part: dict, ids: set[str]) -> bool:
    ident, name = part.get("id"), part.get("name")
    if not isinstance(ident, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", ident):
        return False
    if ident in ids or not isinstance(name, str) or not 1 <= len(name.strip()) <= 48:
        return False
    ids.add(ident)
    return True


def _has_cycle(steps: list[dict]) -> bool:
    edges = {step["id"]: set(step.get("after", [])) for step in steps}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(ident: str) -> bool:
        if ident in visiting:
            return True
        if ident in visited:
            return False
        visiting.add(ident)
        if any(visit(parent) for parent in edges[ident]):
            return True
        visiting.remove(ident)
        visited.add(ident)
        return False

    return any(visit(ident) for ident in edges)


def tool() -> dict:
    travel, packing = Travel.model_json_schema(), Packing.model_json_schema()
    definitions = {**travel.pop("$defs"), **packing.pop("$defs")}
    return {"type": "function", "function": {
        "name": "try_conditions",
        "description": (
            "条件を動かすと判断が変わる時だけ。時刻は出発から締切まで、または締切から逆算。"
            "荷物・予算・容量は上限と内訳。数と単位は相手の発言からそのまま抜き出す。"
            "日をまたぐ場合は翌日の明記が必要。各手順の after は直前に必要な id の配列、"
            "同時に始められるものは空配列。不明な所要時間と量は null。"
            "lead は締切より前に必要な余裕。total は明示された合計だけ。"
        ),
        "parameters": {"type": "object", "$defs": definitions, "minProperties": 1, "maxProperties": 1,
                       "properties": {
            "travel": travel, "packing": packing,
        }, "additionalProperties": False},
    }}


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _quote(raw: str, source: str) -> str:
    q = _compact(raw)
    edge = r"[\d.零一二两三四五六七八九十]"
    suffix = r"(?!公斤|千克|克|kg|g|毫升|升|ml|l|元|分|时|時間|小时|点|:)" if re.fullmatch(_NUM, q) else ""
    pattern = r"(?<![\-−负:])(?<!" + edge + ")" + re.escape(q) + "(?!" + edge + ")" + suffix
    if not q or len(q) > 32 or not re.search(pattern, source, re.IGNORECASE):
        raise ValueError("unquoted")
    return q


_DIGITS = "零一二三四五六七八九"
_NUM = r"(?:\d{1,9}(?:\.\d{1,3})?|[零一二两三四五六七八九十]{1,3})"


def _number(raw: str) -> Decimal:
    raw = raw.replace("两", "二")
    if "十" in raw:
        left, right = raw.split("十")
        if len(left) > 1 or len(right) > 1:
            raise ValueError("digits")
        return Decimal((10 * _DIGITS.index(left or "一")) + _DIGITS.index(right or "零"))
    if len(raw) == 1 and raw in _DIGITS:
        return Decimal(_DIGITS.index(raw))
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,3})?", raw):
        raise ValueError("digits")
    return Decimal(raw)


def _integer(n: Decimal, maximum: int) -> int:
    if n != int(n) or not 0 <= n <= maximum:
        raise ValueError("precision")
    return int(n)


def _clock(q: str) -> int:
    m = re.fullmatch(fr"(次日|翌日|明天)?({_NUM})(?::(\d\d)|[点時](?:(\d{{1,2}})分?)?)", q)
    if not m:
        raise ValueError("clock")
    day, hour, mm, minutes = m.groups()
    minute = int(mm or minutes or "0")
    if minute > 59:
        raise ValueError("minute")
    return (1440 if day else 0) + _integer(_number(hour), 23) * 60 + minute


def _duration(q: str) -> int:
    if q in {"半小时", "半小時", "半時間"}:
        return 30
    m = re.fullmatch(fr"({_NUM})(分钟|分鐘|分|小时|小時|時間)", q)
    if not m:
        raise ValueError("duration")
    return _integer(_number(m[1]) * (1 if m[2].startswith("分") else 60), 1440)


_UNITS = {
    "公斤": ("g", 1000), "千克": ("g", 1000), "kg": ("g", 1000), "克": ("g", 1), "g": ("g", 1),
    "元": ("fen", 100), "分": ("fen", 1), "升": ("ml", 1000), "l": ("ml", 1000),
    "毫升": ("ml", 1), "ml": ("ml", 1),
}


def _amount(q: str, default: str = "") -> tuple[str, str, int]:
    m = re.fullmatch(fr"({_NUM})(.*)", q.lower())
    if not m or (suffix := m[2] or default) not in _UNITS:
        raise ValueError("unit")
    unit, scale = _UNITS[suffix]
    return suffix, unit, _integer(_number(m[1]) * scale, 10**9)


def _travel(t: Travel, source: str) -> dict:
    deadline = _clock(_quote(t.deadline, source))
    plan = {"kind": "time", "deadline": deadline, "event": t.event,
            "lead": _duration(_quote(t.lead, source)) if t.lead else 0}
    if t.start is not None:
        plan["start"] = _clock(_quote(t.start, source))
    plan["steps"] = [
        {"id": s.id, "name": s.name, "after": s.after,
         "minutes": _duration(_quote(s.duration, source)) if s.duration is not None else None}
        for s in t.steps
    ]
    return plan


def _packing(p: Packing, source: str) -> dict:
    default, unit, limit = _amount(_quote(p.limit, source))

    def convert(raw: str) -> int:
        _, other, n = _amount(_quote(raw, source), default)
        if unit != other:
            raise ValueError("mixed units")
        return n

    items = [{"id": i.id, "name": i.name, "fixed": i.fixed,
              "amount": convert(i.amount) if i.amount is not None else None,
              "count": _integer(_number(_quote(i.count, source)), 10000) if i.count else 1}
             for i in p.items]
    if p.total and all(i["amount"] is not None for i in items):
        if sum(i["count"] * i["amount"] for i in items) != convert(p.total):
            raise ValueError("total")
    plan = {"kind": "load", "unit": unit, "items": items, "limit": limit}
    if p.people:
        plan["people"] = _integer(_number(_quote(p.people, source)), 100)
    return plan


def _unique(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def read_call(arguments: str, said: str, *, final: bool) -> dict | None:
    """Preview closed facts from a growing call. Final input is checked from scratch."""
    if len(arguments) > 16384:
        return None
    try:
        data = json.loads(arguments, object_pairs_hook=_unique) if final else from_json(arguments, allow_partial=True)
        if not isinstance(data, dict) or len(data) != 1:
            return None
        source = _compact(said)
        if "travel" in data:
            raw = data["travel"]
            if not final:
                event = raw["event"]
                if not isinstance(event, str) or not re.fullmatch(r"[^\x00-\x1f<>]{1,48}", event):
                    return None
                plan = {"kind": "time", "deadline": _clock(_quote(raw["deadline"], source)),
                        "event": event, "steps": []}
                if raw.get("start") is not None:
                    plan["start"] = _clock(_quote(raw["start"], source))
                return plan
            plan = _travel(Travel.model_validate(raw), source)
            return plan if validate_plan(plan) else None
        if "packing" in data:
            if not final:
                _, unit, limit = _amount(_quote(data["packing"]["limit"], source))
                return {"kind": "load", "unit": unit, "limit": limit, "items": []}
            plan = _packing(Packing.model_validate(data["packing"]), source)
            return plan if validate_plan(plan) else None
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return None
    return None
