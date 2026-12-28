"""Boards, lookup sources and provenance stored with each reply."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.db import get_db, normalize_worldline

# Not a sheet to look at: it stays with a reply that was given with old lines about a file or a page at hand.
RECALLED = {"kind": "recalled"}


def new_id() -> str:
    return uuid.uuid4().hex


async def last_number(worldline: str, conversation_id: str) -> int:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        return await _last_number(db, conversation_id, "board")
    finally:
        await db.close()


async def _last_number(db, conversation_id: str, kind: str) -> int:
    row = await (await db.execute(
        "SELECT COALESCE(MAX(no), 0) FROM message_sheets WHERE conversation_id=? AND kind=?", (conversation_id, kind),
    )).fetchone()
    return int(row[0])


async def insert_sheets(db, session_id, conversation_id, message_id, sheets):
    """Store them with their message; returns those that are shown."""
    numbers = {sheet["kind"]: await _last_number(db, conversation_id, sheet["kind"]) for sheet in sheets}
    stored = []
    for sheet in sheets:
        numbers[sheet["kind"]] = number = numbers[sheet["kind"]] + 1
        item = {"id": new_id(), **sheet, "no": number}
        await db.execute(
            "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
            "VALUES(?,?,?,?,?,?,?)",
            (item["id"], session_id, conversation_id, int(message_id), number, item["kind"],
             json.dumps(item, ensure_ascii=False)),
        )
        if item["kind"] != RECALLED["kind"]:
            stored.append(item)
    return stored


async def for_conversation(worldline: str, conversation_id: str) -> dict[int, list[dict[str, Any]]]:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute(
            "SELECT message_id, payload FROM message_sheets WHERE conversation_id=? AND kind IN ('sources', 'board') ORDER BY no",
            (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["message_id"]), []).append(json.loads(row["payload"]))
    return grouped
