"""Trial branch only, never for main: what the person can switch between in the complete trial copy.

One small file in the data directory, read at the start of every turn, so a switch holds from the next line on. It also
keeps when each change was made: a line can then be told to have been said with this or that.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Literal, TypedDict

from app.db import get_data_root


class Options(TypedDict):
    persona: Literal["grounded", "usual"]
    old_talk: bool
    pacing: bool


RECOMMENDED: Options = {"persona": "grounded", "old_talk": True, "pacing": True}
# A checkout is not a trial copy: there she is who she is on main.
ELSEWHERE: Options = {"persona": "usual", "old_talk": True, "pacing": True}


def available() -> bool:
    return bool(os.environ.get("AMADEUS_TRIAL"))


def _path() -> Path:
    return get_data_root() / "trial-options.json"


def _read() -> dict:
    try:
        kept = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def current() -> Options:
    if not available():
        return ELSEWHERE
    now = _read().get("now")
    now = now if isinstance(now, dict) else {}
    return {key: now[key] if type(now.get(key)) is type(value) else value for key, value in RECOMMENDED.items()}  # type: ignore[return-value]


def change(**options) -> Options:
    now: Options = {**current(), **options}  # type: ignore[typeddict-item]
    changes = [*_read().get("changes", []), {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **now}]
    path = _path()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"now": now, "changes": changes}, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)
    return now
