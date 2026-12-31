"""Compatibility repository API backed by physically isolated history databases."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
import sqlite3
from typing import Any

from app.db import get_db, normalize_identity_mode, normalize_worldline
from app.services.reply_ending import ReplyEnding
from app.services.working_summary import decode_working_summary, encode_working_summary


class AttachmentBindError(RuntimeError):
    """Raised when one or more queued attachments disappeared before binding."""


def _cut_json(cut: dict | None) -> str | None:
    return json.dumps(cut, ensure_ascii=False) if cut else None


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
    cut: dict | None = None,
    sheets: list[dict] | None = None,
):
    """Store one message. ``sheets`` go in with it or neither does, and come back in the list as they were stored."""
    from app.services.sheets import insert_sheets

    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        if attachment_ids:
            await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """INSERT INTO messages(
                   session_id,conversation_id,role,content,translation,turn_id,revision,ending,cut
                 ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (session_id, cid, role, content, translation, turn_id, revision,
             ending.as_json() if ending else None, _cut_json(cut)),
        )
        message_id = cur.lastrowid
        assert message_id is not None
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
                     AND message_id IS NOT NULL AND id IN (SELECT value FROM json_each(?))""",
                (session_id, cid, json.dumps(delivered_image_ids)),
            )
        stored = await insert_sheets(db, session_id, cid, message_id, sheets) if sheets else []
        await db.commit()
        if sheets:
            sheets[:] = stored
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


async def find_turn_conversation(
    session_id: str,
    turn_id: str,
    role: str,
    worldline: str = "steins_gate",
) -> str | None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        row = await (await db.execute(
            """SELECT conversation_id FROM messages
               WHERE session_id=? AND turn_id=? AND role=?
               ORDER BY id LIMIT 1""",
            (session_id, turn_id, role),
        )).fetchone()
        return str(row[0]) if row else None
    finally:
        await db.close()


async def set_reply_ending(message_id: int, worldline: str, ending: ReplyEnding) -> None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        await db.execute("UPDATE messages SET ending=? WHERE id=? AND role='assistant'", (ending.as_json(), message_id))
        await db.commit()
    finally:
        await db.close()


async def cut_reply(
    message_id: int, worldline: str, *, content: str, translation: str | None, ending: ReplyEnding | None, cut: dict | None,
) -> bool:
    """A stored reply ends where the person broke into it: the words after that were never said."""
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        updated = await db.execute(
            "UPDATE messages SET content=?,translation=?,ending=COALESCE(?,ending),cut=? WHERE id=? AND role='assistant'",
            (content, translation, ending.as_json() if ending else None, _cut_json(cut), message_id),
        )
        await db.commit()
        return updated.rowcount == 1
    finally:
        await db.close()


async def update_message_translation(
    message_id: int,
    session_id: str,
    conversation_id: str,
    translation: str,
    worldline: str = "steins_gate",
    *,
    cut_short: bool = False,
) -> bool:
    """Repair one assistant translation without crossing owner or conversation scope.

    A reply that was cut short takes one only from a caller that knows which words it still has.
    """
    wl = normalize_worldline(worldline)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """UPDATE messages SET translation=?
               WHERE id=? AND session_id=? AND conversation_id=? AND role='assistant'
                     AND (? OR cut IS NULL OR ending IS NULL)""",
            (translation, message_id, session_id, conversation_id, cut_short),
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
            """SELECT id,role,content,cut FROM messages
               WHERE session_id=? AND conversation_id=? AND id>? ORDER BY id""",
            (session_id, conversation_id, after_id),
        )
        return [
            {"id": int(row["id"]), "role": row["role"], "content": row["content"],
             **({"cut": json.loads(row["cut"])} if row["cut"] else {})}
            for row in await cur.fetchall()
        ]
    finally:
        await db.close()


async def user_message_times(session_id: str, worldline: str, conversation_id: str) -> dict[int, datetime]:
    """When each message of the user in this conversation was sent, in local time."""
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        cur = await db.execute(
            "SELECT id,created_at FROM messages WHERE session_id=? AND conversation_id=? AND role='user' ORDER BY id",
            (session_id, conversation_id),
        )
        rows = await cur.fetchall()
    finally:
        await db.close()
    times = {}
    for row in rows:
        try:
            at = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        times[int(row["id"])] = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone()
    return times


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
    through_message_id: int = 0,
    first_message_id: int | None = None,
    last_message_id: int | None = None,
    covered_message_count: int = 0,
    summary_source: str = "compression",
    summary_version: int | None = None,
    parent_summary_id: int | None = None,
) -> bool:
    """Persist a working summary (D38) with traceable compression lineage.

    Accepts decoded/runtime PLAIN text and encodes internally before INSERT so
    the storage marker can never escape through this API. Callers never encode
    DB strings manually. A stale generated result returns False without writing.
    `through_message_id` / `last_message_id` is the last message the summary stands for.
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
        prev = await (await db.execute(
            """SELECT id, first_message_id, covered_message_count, summary_version
                 FROM memory_summaries
                WHERE session_id=? AND conversation_id=?
                ORDER BY id DESC LIMIT 1""",
            (session_id, cid),
        )).fetchone()
        effective_last = int(last_message_id) if last_message_id is not None else int(through_message_id)
        effective_source = str(summary_source or "compression")
        effective_parent = (
            parent_summary_id
            if parent_summary_id is not None
            else (int(prev["id"]) if prev is not None else None)
        )
        effective_version = (
            int(summary_version)
            if summary_version is not None
            else ((int(prev["summary_version"]) + 1) if prev is not None else 1)
        )
        raw_first = int(first_message_id) if first_message_id is not None else 0
        if effective_source == "rebuild":
            effective_first = raw_first
            effective_count = max(0, int(covered_message_count))
        else:
            prev_first = int(prev["first_message_id"]) if prev is not None else 0
            if prev_first > 0 and raw_first > 0:
                effective_first = min(prev_first, raw_first)
            else:
                effective_first = raw_first or prev_first
            prev_count = int(prev["covered_message_count"]) if prev is not None else 0
            effective_count = prev_count + max(0, int(covered_message_count))
        await db.execute(
            """INSERT INTO memory_summaries(
                   session_id, conversation_id, summary, through_message_id,
                   first_message_id, last_message_id, covered_message_count,
                   summary_version, summary_source, parent_summary_id
               ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                session_id,
                cid,
                encode_working_summary(summary),
                effective_last,
                effective_first,
                effective_last,
                effective_count,
                effective_version,
                effective_source,
                effective_parent,
            ),
        )
        await db.commit()
        return True
    finally:
        await db.close()


async def get_latest_summary_lineage(
    session_id: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
) -> dict[str, Any] | None:
    """Read the newest working summary together with its compression lineage metadata."""
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT id, summary, through_message_id, first_message_id, last_message_id,
                      covered_message_count, summary_version, summary_source, parent_summary_id, created_at
                 FROM memory_summaries
                WHERE session_id=? AND conversation_id=?
                ORDER BY id DESC LIMIT 1""",
            (session_id, cid),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "summary": decode_working_summary(row["summary"]),
            "through_message_id": int(row["through_message_id"]),
            "first_message_id": int(row["first_message_id"]),
            "last_message_id": int(row["last_message_id"]),
            "covered_message_count": int(row["covered_message_count"]),
            "summary_version": int(row["summary_version"]),
            "summary_source": str(row["summary_source"]),
            "parent_summary_id": int(row["parent_summary_id"]) if row["parent_summary_id"] is not None else None,
            "created_at": str(row["created_at"]),
        }
    finally:
        await db.close()


async def get_latest_summary(
    session_id: str,
    worldline: str = "steins_gate",
    conversation_id: str | None = None,
) -> str:
    """Read the newest working summary as decoded PLAIN text (fail closed)."""
    return (await get_summary_and_reach(session_id, worldline, conversation_id))[0]


async def get_summary_and_reach(
    session_id: str, worldline: str, conversation_id: str | None,
) -> tuple[str, int]:
    """The newest working summary and the last message it stands for."""
    wl = normalize_worldline(worldline)
    cid = await _resolve_conversation_id(session_id, wl, conversation_id)
    db = await get_db(wl, "history")
    try:
        cur = await db.execute(
            """SELECT summary,through_message_id FROM memory_summaries
               WHERE session_id=? AND conversation_id=? ORDER BY id DESC LIMIT 1""",
            (session_id, cid),
        )
        row = await cur.fetchone()
        return (decode_working_summary(row["summary"]), int(row["through_message_id"])) if row else ("", 0)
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
