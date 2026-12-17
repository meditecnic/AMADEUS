"""Sheets handed over with a reply: kept beside its message, numbered through the conversation, erased with it."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.db import get_db, normalize_worldline


async def store(worldline: str, session_id: str, conversation_id: str, message_id: int,
                sheets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not sheets:
        return []
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        stored = await insert_sheets(db, session_id, conversation_id, message_id, sheets)
        await db.commit()
        return stored
    finally:
        await db.close()


async def insert_sheets(db, session_id, conversation_id, message_id, sheets):
    row = await (await db.execute(
        "SELECT COALESCE(MAX(no), 0) FROM message_sheets WHERE conversation_id=?", (conversation_id,),
    )).fetchone()
    number = int(row[0])
    stored = []
    for sheet in sheets:
        number += 1
        item = {"id": uuid.uuid4().hex, "no": number, **sheet}
        await db.execute(
            "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
            "VALUES(?,?,?,?,?,?,?)",
            (item["id"], session_id, conversation_id, int(message_id), number, item["kind"],
             json.dumps(item, ensure_ascii=False)),
        )
        stored.append(item)
    return stored


async def for_conversation(worldline: str, conversation_id: str) -> dict[int, list[dict[str, Any]]]:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute(
            "SELECT message_id, payload FROM message_sheets WHERE conversation_id=? ORDER BY no",
            (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["message_id"]), []).append(json.loads(row["payload"]))
    return grouped
