"""Session-owned, immutable voice snapshots within one worldline."""
import base64
from contextlib import asynccontextmanager
import io
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, HTTPException

from app import db
from app.services import attachments, voice_cache
from app.services.data_relocation import run_in_thread

router = APIRouter(prefix="/api/saved-voices", tags=["saved voices"])


@asynccontextmanager
async def _history(wl):
    conn = await db.get_db(wl, "history")
    try:
        yield conn
    finally:
        await conn.close()


def _describe(row, worldline):
    item = dict(row)
    del item["session_id"], item["file_path"]
    item["worldline"] = worldline
    item["ja"] = voice_cache.spoken_text(item["ja"])
    return item


@router.get("")
async def list_voices(session_id: str, worldline: str = "steins_gate", conversation_id: str | None = None,
                      message_id: int | None = None):
    wl = db.normalize_worldline(worldline)
    async with _history(wl) as conn:
        rows = await (await conn.execute(
            """SELECT * FROM saved_voices WHERE session_id=? AND (? IS NULL OR conversation_id=?)
               AND (? IS NULL OR message_id=?) ORDER BY saved_at DESC, id""",
            (session_id, conversation_id, conversation_id, message_id, message_id),
        )).fetchall()
    items = [_describe(row, wl) for row in rows]
    return {"count": len(items), "items": items}


def _pack(segments):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for index, segment in enumerate(segments):
            archive.writestr(f"{index}.wav", base64.b64decode(segment, validate=True))
    return data.getvalue()


@router.post("")
async def save_voice(session_id: str, conversation_id: str, message_id: int, worldline: str = "steins_gate"):
    wl = db.normalize_worldline(worldline)
    existing = await list_voices(session_id, wl, conversation_id, message_id)
    if existing["items"]:
        return existing["items"][0]
    try:
        audio = await voice_cache.replay_message_audio(
            worldline=wl, session_id=session_id, conversation_id=conversation_id, message_id=message_id,
        )
    except voice_cache.ReplayError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "reason": exc.reason}) from exc
    key = uuid4().hex
    relative = f"{attachments.saved_voice_folder(wl)}/{key}.zip"
    await attachments.stage_saved_voice(relative, await run_in_thread(_pack, audio["segments"]))
    async with _history(wl) as conn:
        # Snapshot the text and its provenance only if the same message still exists after synthesis.
        await conn.execute(
            """INSERT INTO saved_voices(id,session_id,conversation_id,conversation_title,message_id,
                      identity_mode,ja,zh,spoken_at,source,file_path)
               SELECT ?,m.session_id,c.id,c.title,m.id,c.identity_mode,m.content,coalesce(m.translation,''),m.created_at,?,?
               FROM messages m JOIN conversations c ON c.id=m.conversation_id AND c.session_id=m.session_id
               WHERE m.session_id=? AND m.conversation_id=? AND m.id=? AND m.role='assistant'
               ON CONFLICT(session_id,conversation_id,message_id) DO NOTHING""",
            (key, audio["source"], relative, session_id, conversation_id, message_id),
        )
        row = await (await conn.execute(
            "SELECT * FROM saved_voices WHERE session_id=? AND conversation_id=? AND message_id=?",
            (session_id, conversation_id, message_id),
        )).fetchone()
        await conn.commit()
    await attachments.finish_saved_voice(relative, committed=row is not None and row["id"] == key)
    if row is None:
        raise HTTPException(409, {"code": "message_erased"})
    return _describe(row, wl)


def _read(path):
    with ZipFile(path) as archive:
        return [base64.b64encode(archive.read(item)).decode("ascii") for item in archive.infolist()]


@router.get("/{voice_id}/audio")
async def play_voice(voice_id: str, session_id: str, worldline: str = "steins_gate"):
    wl = db.normalize_worldline(worldline)
    async with _history(wl) as conn:
        row = await (await conn.execute(
            "SELECT file_path FROM saved_voices WHERE session_id=? AND id=?", (session_id, voice_id),
        )).fetchone()
    if not row or row[0] != f"{attachments.saved_voice_folder(wl)}/{voice_id}.zip":
        raise HTTPException(404, {"code": "saved_voice_not_found"})
    try:
        return {"segments": await run_in_thread(_read, db.get_data_root() / row[0])}
    except (OSError, BadZipFile) as exc:
        raise HTTPException(404, {"code": "saved_voice_missing"}) from exc


@router.delete("/{voice_id}")
async def delete_voice(voice_id: str, session_id: str, worldline: str = "steins_gate"):
    wl = db.normalize_worldline(worldline)
    async with _history(wl) as conn:
        cursor = await conn.execute("DELETE FROM saved_voices WHERE session_id=? AND id=?", (session_id, voice_id))
        if not cursor.rowcount:
            raise HTTPException(404, {"code": "saved_voice_not_found"})
        await conn.commit()
    await attachments.sweep_pending_deletions(wl)
    await db.checkpoint_erased(wl, "history")
    return {"deleted": True}
