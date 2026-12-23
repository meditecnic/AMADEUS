"""The memories a person can see in the memory space, and the time rules that decide it."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from app.services.memory_v11.contracts import MemoryValidationError


class InvalidTime(MemoryValidationError):
    """A time in a request that is not RFC 3339."""


_UNAVAILABLE_SQLITE_PRIMARY = frozenset(
    {
        int(getattr(sqlite3, "SQLITE_CANTOPEN", 14)),
        int(getattr(sqlite3, "SQLITE_BUSY", 5)),
        int(getattr(sqlite3, "SQLITE_LOCKED", 6)),
        int(getattr(sqlite3, "SQLITE_IOERR", 10)),
    }
)
_UNAVAILABLE_SQLITE_PRIMARY_NAMES = frozenset(
    {"CANTOPEN", "BUSY", "LOCKED", "IOERR"}
)
_UNAVAILABLE_MESSAGE_MARKERS = (
    "unable to open",
    "disk i/o",
    "database is locked",
    "database is busy",
)


def _is_unavailable_store_error(exc: BaseException) -> bool:
    # Open-boundary permission only. FileNotFoundError stays out: init may
    # create a missing file, and missing-file is not a G1 fixture.
    if isinstance(exc, PermissionError):
        return True
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 0xFF) in _UNAVAILABLE_SQLITE_PRIMARY
    name = getattr(exc, "sqlite_errorname", None)
    if isinstance(name, str) and name.startswith("SQLITE_"):
        parts = name.split("_")
        if len(parts) >= 2:
            return parts[1] in _UNAVAILABLE_SQLITE_PRIMARY_NAMES
    text = str(exc).casefold()
    return any(marker in text for marker in _UNAVAILABLE_MESSAGE_MARKERS)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _parse_rfc3339(raw: str, field: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InvalidTime(f"invalid_{field}", f"{field} must be RFC3339 UTC") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_row_time(raw: Any) -> datetime:
    if raw is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    text = str(raw)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_expired(status: Any, expires_at: Any, now: datetime) -> bool:
    if str(status or "") == "expired":
        return True
    if expires_at is None:
        return False
    try:
        return _parse_row_time(expires_at) <= now
    except (TypeError, ValueError):
        return False


async def load_visible_memory_rows(db, session_id: str, identity_mode: str):
    """Caller owns the read transaction."""
    fact_rows = await (
        await db.execute(
            """SELECT f.fact_id, f.topic_id, f.is_pinned, f.created_at, f.updated_at,
                      v.display_text
                 FROM stable_facts f
                 JOIN stable_fact_versions v
                   ON v.fact_id = f.fact_id
                  AND v.version_no = f.active_version
                  AND v.invalid_at IS NULL
                WHERE f.session_id=? AND f.identity_mode=? AND f.state='active'
                  AND NOT EXISTS (
                        SELECT 1 FROM memory_tombstones t
                         WHERE t.fact_id = f.fact_id
                           AND t.session_id = f.session_id
                           AND t.identity_mode = f.identity_mode
                  )""",
            (session_id, identity_mode),
        )
    ).fetchall()
    exp_columns = {
        str(row[1])
        for row in await (await db.execute("PRAGMA table_info(experiences)")).fetchall()
    }
    pin_sql = "e.is_pinned" if "is_pinned" in exp_columns else "0 AS is_pinned"
    exp_rows = await (
        await db.execute(
            f"""SELECT e.experience_id, e.conversation_id, e.display_text,
                       e.status, e.expires_at, e.created_at, e.updated_at,
                       {pin_sql}
                  FROM experiences e
                 WHERE e.session_id=? AND e.identity_mode=?
                   AND e.status='active'""",
            (session_id, identity_mode),
        )
    ).fetchall()
    topic_rows = await (
        await db.execute(
            """SELECT topic_id, display_label, created_at
                 FROM memory_topics
                WHERE session_id=? AND identity_mode=?""",
            (session_id, identity_mode),
        )
    ).fetchall()
    return fact_rows, exp_rows, topic_rows

