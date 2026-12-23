"""Process-local admission for conversation turns and history changes."""

import asyncio
from weakref import WeakValueDictionary

from app.db import normalize_worldline

_locks = WeakValueDictionary()


def conversation_admission(worldline: str, session_id: str, conversation_id: str | None) -> asyncio.Lock:
    key = (normalize_worldline(worldline), session_id, conversation_id)
    return _locks.setdefault(key, asyncio.Lock())
