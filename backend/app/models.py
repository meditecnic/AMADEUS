"""Compatibility repository API backed by physically isolated history databases."""

from __future__ import annotations

from collections.abc import Sequence
import json
import sqlite3

from app.db import get_db, normalize_identity_mode, normalize_worldline
from app.services.reply_ending import ReplyEnding
from app.services.working_summary import decode_working_summary, encode_working_summary


class AttachmentBindError(RuntimeError):
    """Raised when one or more queued attachments disappeared before binding."""


async def _resolve_conversation_id(
    session_id: str,
    worldline: str,
    conversation_id: str | None,
) -> str:
    from app.services.conversations import conversation_service

    if session_id is None:
        raise sqlite3.IntegrityError("NOT NULL constraint failed: messages.session_id")
    if conversation_id:
        await conversation_service.require_owned(conversation_id, session_id, worldline)
        return conversation_id
    default = await conversation_service.get_or_create_default(session_id, worldline)
    return str(default["id"])


async def save_message(
    session_id: str,
    role: str,
    content: str,
    worldline: str = "steins_gate",
    turn_id: str | None = None,
    revision: int = 0,
    conversation_id: str | None = None,
    translation: str | None = None,
    attachment_ids: Sequence[str] = (),
    delivered_image_ids: Sequence[str] = (),
    ending: ReplyEnding | None = None,
):
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        if attachment_ids:
            await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """INSERT INTO messages(
                   session_id,conversation_id,role,content,translation,turn_id,revision,ending
                 ) VALUES(?,?,?,?,?,?,?,?)""",
            (session_id, cid, role, content, translation, turn_id, revision, ending.as_json() if ending else None),
        )
        message_id = cur.lastrowid
        if attachment_ids:
            unique_ids = list(dict.fromkeys(attachment_ids))
            bound = await db.execute(
                """UPDATE attachments SET message_id=?, delivered=0
                   WHERE session_id=? AND conversation_id=? AND message_id IS NULL
                     AND id IN (SELECT value FROM json_each(?))""",
                (message_id, session_id, cid, json.dumps(unique_ids)),
            )
            if bound.rowcount != len(unique_ids):
                await db.rollback()
                raise AttachmentBindError("attachment_missing_on_bind")
        if delivered_image_ids:
            await db.execute(
                """UPDATE attachments SET delivered=1
                   WHERE session_id=? AND conversation_id=? AND kind='image'
                     AND message_id IN (SELECT id FROM messages WHERE turn_id=? AND role='user')
                     AND id IN (SELECT value FROM json_each(?))""",
                (session_id, cid, turn_id, json.dumps(delivered_image_ids)),
            )
        await db.commit()
        return message_id
    finally:
        await db.close()


async def find_turn_message(
    session_id: str,
    conversation_id: str,
    turn_id: str,
    role: str,
    worldline: str = "steins_gate",
) -> int | None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        row = await (await db.execute(
            """SELECT id FROM messages
               WHERE session_id=? AND conversation_id=? AND turn_id=? AND role=?
               ORDER BY id LIMIT 1""",
            (session_id, conversation_id, turn_id, role),
        )).fetchone()
        return int(row[0]) if row else None
    finally:
        await db.close()


async def set_reply_ending(message_id: int, worldline: str, ending: ReplyEnding) -> None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        await db.execute("UPDATE messages SET ending=? WHERE id=? AND role='assistant'", (ending.as_json(), message_id))
        await db.commit()
    finally:
        await db.close()


async def update_message_translation(
    message_id: int,
    session_id: str,
    conversation_id: str,
    translation: str,
    worldline: str = "steins_gate",
) -> bool:
    """Repair one assistant translation without crossing owner or conversation scope."""
    wl = normalize_worldline(worldline)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """UPDATE messages SET translation=?
               WHERE id=? AND session_id=? AND conversation_id=? AND role='assistant'""",
            (translation, message_id, session_id, conversation_id),
        )
        await db.commit()
        return cur.rowcount == 1
    finally:
        await db.close()


async def get_recent_messages(
    session_id: str,
    limit: int = 6,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
):
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT id,role,content FROM messages
               WHERE session_id=? AND conversation_id=? ORDER BY id DESC LIMIT ?""",
            (session_id, cid, limit),
        )
        rows = list(await cur.fetchall())
        # Include message id for Memory Ingest v2 provenance windows.
        return [
            {"id": int(row["id"]), "role": row["role"], "content": row["content"]}
            for row in reversed(rows)
        ]
    finally:
        await db.close()


async def has_replaced_reply(session_id: str, worldline: str, conversation_id: str) -> bool:
    db = await get_db(worldline, "memory")
    try:
        return await (await db.execute(
            "SELECT 1 FROM conversation_erasure_requests WHERE session_id=? AND conversation_id=? "
            "AND action='regenerate' LIMIT 1", (session_id, conversation_id),
        )).fetchone() is not None
    finally:
        await db.close()


async def get_messages_after(
    session_id: str,
    worldline: str,
    conversation_id: str,
    after_id: int,
):
    wl = normalize_worldline(worldline)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT id,role,content FROM messages
               WHERE session_id=? AND conversation_id=? AND id>? ORDER BY id""",
            (session_id, conversation_id, after_id),
        )
        return [
            {"id": int(row["id"]), "role": row["role"], "content": row["content"]}
            for row in await cur.fetchall()
        ]
    finally:
        await db.close()


async def get_session_messages(
    session_id: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
):
    from app.services import attachments

    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT id,conversation_id,role,content,translation,created_at,turn_id,revision,ending
               FROM messages WHERE session_id=? AND conversation_id=? ORDER BY id""",
            (session_id, cid),
        )
        rows = [dict(row) for row in await cur.fetchall()]
    finally:
        await db.close()
    by_message = await attachments.for_messages(wl, cid)
    for row in rows:
        ending = row.pop("ending")
        if ending:
            row["ending"] = json.loads(ending)
        attached = by_message.get(int(row["id"]))
        if attached:
            row["attachments"] = attached
    return rows


async def get_conversation_content_epoch(
    session_id: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
) -> int:
    """Freeze the history generation before starting asynchronous summarization."""
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        row = await (await db.execute(
            "SELECT epoch FROM conversation_content_epochs WHERE session_id=? AND conversation_id=?",
            (session_id, cid),
        )).fetchone()
        return int(row["epoch"]) if row else 0
    finally:
        await db.close()


async def save_memory_summary(
    session_id: str,
    summary: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
    *,
    expected_epoch: int | None = None,
) -> bool:
    """Persist a working summary (D38).

    Accepts decoded/runtime PLAIN text and encodes internally before INSERT so
    the storage marker can never escape through this API. Callers never encode
    DB strings manually. A stale generated result returns False without writing.
    """
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        await db.execute("BEGIN IMMEDIATE")
        if expected_epoch is not None:
            row = await (await db.execute(
                "SELECT epoch FROM conversation_content_epochs WHERE session_id=? AND conversation_id=?",
                (session_id, cid),
            )).fetchone()
            current_epoch = int(row["epoch"]) if row else 0
            if current_epoch != expected_epoch:
                await db.rollback()
                return False
        await db.execute(
            "INSERT INTO memory_summaries(session_id,conversation_id,summary) VALUES(?,?,?)",
            (session_id, cid, encode_working_summary(summary)),
        )
        await db.commit()
        return True
    finally:
        await db.close()


async def get_latest_summary(
    session_id: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
) -> str:
    """Read the newest working summary as decoded PLAIN text (fail closed)."""
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT summary FROM memory_summaries
               WHERE session_id=? AND conversation_id=? ORDER BY id DESC LIMIT 1""",
            (session_id, cid),
        )
        row = await cur.fetchone()
        return decode_working_summary(row["summary"]) if row else ""
    finally:
        await db.close()


async def invalidate_memory_summaries(
    session_id: str, worldline: str, identity_mode: str | None = None,
) -> dict[str, int]:
    """Clear scoped continuity and advance generations before accepting new work."""
    wl = normalize_worldline(worldline)
    mode = normalize_identity_mode(identity_mode) if identity_mode is not None else None
    db = await get_db(wl, 'history')
    epochs: dict[str, int] = {}
    try:
        await db.execute('BEGIN IMMEDIATE')
        rows = await (await db.execute(
            '''SELECT id AS conversation_id FROM conversations
               WHERE session_id=? AND (? IS NULL OR identity_mode=?)
               UNION SELECT conversation_id FROM memory_summaries
               WHERE session_id=? AND ? IS NULL''',
            (session_id, mode, mode, session_id, mode),
        )).fetchall()
        for row in rows:
            cid = str(row['conversation_id'])
            await db.execute(
                '''INSERT INTO conversation_content_epochs(session_id,conversation_id,epoch)
                   VALUES(?,?,1) ON CONFLICT(session_id,conversation_id)
                   DO UPDATE SET epoch=epoch+1''', (session_id, cid),
            )
            await db.execute('DELETE FROM memory_summaries WHERE session_id=? AND conversation_id=?', (session_id, cid))
            epoch = await (await db.execute(
                'SELECT epoch FROM conversation_content_epochs WHERE session_id=? AND conversation_id=?',
                (session_id, cid),
            )).fetchone()
            assert epoch is not None
            epochs[cid] = int(epoch['epoch'])
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    finally:
        await db.close()
    return epochs


async def clear_session_data(session_id: str, worldline: str = "steins_gate", include_memories: bool = False):
    wl = normalize_worldline(worldline)
    db = await get_db(wl, "history")
    try:
        await db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        await db.execute("DELETE FROM memory_summaries WHERE session_id=?", (session_id,))
        await db.commit()
    finally:
        await db.close()
    if include_memories:
        memory = await get_db(wl, "memory")
        try:
            await memory.execute("DELETE FROM episodic_memories WHERE session_id=?", (session_id,))
            await memory.execute("DELETE FROM core_facts WHERE session_id=?", (session_id,))
            await memory.execute("DELETE FROM emotion_states WHERE session_id=?", (session_id,))
            await memory.commit()
        finally:
            await memory.close()
