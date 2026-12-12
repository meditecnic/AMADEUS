"""Attachment files: stored by id under the worldline's folder, erased through tombstones."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import uuid

from app.db import get_data_root, get_db, normalize_worldline

EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
}
DRAFT_TTL = timedelta(hours=24)


def _folder(worldline: str) -> str:
    return "attachments/" + ("sg" if normalize_worldline(worldline) == "steins_gate" else "beta")


def _absolute(relative: str) -> Path:
    root = (get_data_root() / "attachments").resolve()
    path = (get_data_root() / relative).resolve()
    if root not in path.parents:
        raise ValueError("attachment path outside the attachments folder")
    return path


def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _write_part(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _part(path).open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _settle(path: Path) -> None:
    """Give a written file its real name once its row is committed."""
    if _part(path).exists():
        os.replace(_part(path), path)


def _available(row) -> bool:
    try:
        return _absolute(row["file_path"]).is_file()
    except ValueError:
        return False


def describe(row) -> dict:
    available = _available(row)
    item = {
        "id": row["id"], "kind": row["kind"], "name": row["name"], "mime": row["mime"], "size": row["size"],
        "thumbnail": bool(row["thumbnail_path"]) and available, "available": available,
    }
    if row["mime"] == "application/pdf":
        item["pages"] = row["pages"]
    if row["chars"] is not None:
        item["chars"] = row["chars"]
    return item


async def store(worldline: str, session_id: str, conversation_id: str, *, kind: str, name: str, mime: str,
                data: bytes, pages: int | None = None, chars: int | None = None,
                thumbnail: bytes | None = None) -> dict:
    """Write `.part` files, commit the row, then rename: a file with a real name always has a row behind it."""
    if mime not in EXTENSIONS:
        raise ValueError("unsupported attachment type")
    attachment_id = uuid.uuid4().hex
    file_path = f"{_folder(worldline)}/{attachment_id}{EXTENSIONS[mime]}"
    thumbnail_path = f"{_folder(worldline)}/{attachment_id}.thumb.webp" if thumbnail is not None else None
    written = [(_absolute(file_path), data)]
    if thumbnail_path:
        written.append((_absolute(thumbnail_path), thumbnail))
    for path, content in written:
        await asyncio.to_thread(_write_part, path, content)
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            """INSERT INTO attachments(id,session_id,conversation_id,kind,name,mime,size,pages,chars,
                                       file_path,thumbnail_path) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (attachment_id, session_id, conversation_id, kind, name, mime, len(data), pages, chars,
             file_path, thumbnail_path),
        )
        await db.commit()
        row = await (await db.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,))).fetchone()
    finally:
        await db.close()
    for path, _ in written:
        await asyncio.to_thread(_settle, path)
    return describe(row)


async def bind(worldline: str, session_id: str, conversation_id: str, attachment_ids: list[str],
               message_id: int) -> int:
    db = await get_db(worldline, "history")
    try:
        cursor = await db.execute(
            """UPDATE attachments SET message_id=?
               WHERE session_id=? AND conversation_id=? AND message_id IS NULL
                 AND id IN (SELECT value FROM json_each(?))""",
            (message_id, session_id, conversation_id, json.dumps(attachment_ids)),
        )
        await db.commit()
        return max(0, cursor.rowcount)
    finally:
        await db.close()


async def for_messages(worldline: str, conversation_id: str) -> dict[int, list[dict]]:
    db = await get_db(worldline, "history")
    try:
        rows = await (await db.execute(
            "SELECT * FROM attachments WHERE conversation_id=? AND message_id IS NOT NULL ORDER BY created_at, id",
            (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["message_id"], []).append(describe(row))
    return grouped


async def thumbnail_file(worldline: str, session_id: str, conversation_id: str, attachment_id: str) -> Path | None:
    db = await get_db(worldline, "history")
    try:
        row = await (await db.execute(
            "SELECT thumbnail_path FROM attachments WHERE id=? AND session_id=? AND conversation_id=?",
            (attachment_id, session_id, conversation_id),
        )).fetchone()
    finally:
        await db.close()
    if row is None or not row["thumbnail_path"]:
        return None
    path = _absolute(row["thumbnail_path"])
    return path if path.is_file() else None


async def discard(worldline: str, session_id: str, conversation_id: str, attachment_id: str) -> bool:
    """Withdraw a chip that was never sent."""
    db = await get_db(worldline, "history")
    try:
        cursor = await db.execute(
            "DELETE FROM attachments WHERE id=? AND session_id=? AND conversation_id=? AND message_id IS NULL",
            (attachment_id, session_id, conversation_id),
        )
        await db.commit()
        removed = cursor.rowcount > 0
    finally:
        await db.close()
    await sweep_pending_deletions(worldline)
    return removed


def _unlink(relative: str) -> bool:
    """Remove a file under either of its names; False keeps the tombstone for the next sweep."""
    try:
        path = _absolute(relative)
    except ValueError:
        return True
    try:
        _part(path).unlink(missing_ok=True)
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


async def sweep_pending_deletions(worldline: str) -> int:
    """Remove the files of erased rows; a file that cannot go yet keeps its tombstone for the next sweep."""
    db = await get_db(worldline, "history")
    try:
        paths = [row[0] for row in await (await db.execute("SELECT path FROM pending_file_deletions")).fetchall()]
        removed = [path for path in paths if await asyncio.to_thread(_unlink, path)]
        await db.executemany("DELETE FROM pending_file_deletions WHERE path=?", [(path,) for path in removed])
        await db.commit()
    finally:
        await db.close()
    return len(removed)


async def sweep_orphans(worldline: str, *, now: datetime | None = None) -> int:
    """Erase day-old unsent drafts and `.part` files, finish cut-short renames; never touch a named file,
    which may belong to a message a restore rollback brings back."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - DRAFT_TTL
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            "DELETE FROM attachments WHERE message_id IS NULL AND created_at < ?",
            (cutoff.isoformat(timespec="milliseconds").replace("+00:00", "Z"),),
        )
        await db.commit()
        known = {row[0] for row in await (await db.execute(
            "SELECT file_path FROM attachments UNION SELECT thumbnail_path FROM attachments "
            "WHERE thumbnail_path IS NOT NULL"
        )).fetchall()}
    finally:
        await db.close()
    folder = _folder(worldline)
    directory = get_data_root() / folder
    strays = 0
    for path in directory.glob("*.part") if directory.is_dir() else []:
        final = f"{folder}/{path.name.removesuffix('.part')}"
        if final in known:
            await asyncio.to_thread(_settle, _absolute(final))
        elif datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff and await asyncio.to_thread(
            _unlink, f"{folder}/{path.name}"
        ):
            strays += 1
    return strays + await sweep_pending_deletions(worldline)
