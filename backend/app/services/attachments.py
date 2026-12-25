"""Attachment files: stored by id under the worldline's folder, erased through tombstones."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING
import uuid

from app.db import get_data_root, get_db, normalize_worldline
from app.services import documents, spreadsheets
from app.services.documents import DOCX_MIME, PDF_MIME, PPTX_MIME, AttachmentError

if TYPE_CHECKING:
    from PIL import Image

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})
# Models differ in taking these, so they are kept as PNG.
CONVERTED_MIMES = frozenset({"image/gif", "image/bmp"})
TEXT_MIMES = frozenset({
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
})
TEXT_CONTEXT_MIMES = TEXT_MIMES | frozenset({DOCX_MIME, XLSX_MIME})
EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    PDF_MIME: ".pdf",
    PPTX_MIME: ".pptx",
    DOCX_MIME: ".txt",
    XLSX_MIME: ".txt",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
}
UPLOAD_MIMES = EXTENSIONS.keys() | CONVERTED_MIMES
_PIL_FORMATS_BY_MIME = {
    "image/png": {"PNG"},
    # MPO: a JPEG with more pictures after it, as some phones save a photo.
    "image/jpeg": {"JPEG", "MPO"},
    "image/webp": {"WEBP"},
    "image/gif": {"GIF"},
    "image/bmp": {"BMP"},
}

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_ATTACHMENTS_PER_MESSAGE = 8
THUMBNAIL_MAX_EDGE = 512
MAX_IMAGE_PIXELS = 50_000_000
DRAFT_TTL = timedelta(hours=24)

_RESERVED: dict[tuple[str, str, str, str], str] = {}
_RESERVED_BY_TOKEN: dict[str, set[tuple[str, str, str, str]]] = {}


def reserve(
    worldline: str,
    session_id: str,
    conversation_id: str,
    attachment_ids: list[str] | tuple[str, ...],
    token: str,
) -> bool:
    wl = normalize_worldline(worldline)
    keys = [(wl, session_id, conversation_id, aid) for aid in attachment_ids]
    if any(key in _RESERVED for key in keys):
        return False
    bucket = _RESERVED_BY_TOKEN.setdefault(token, set())
    for key in keys:
        _RESERVED[key] = token
        bucket.add(key)
    return True


def release(token: str) -> None:
    keys = _RESERVED_BY_TOKEN.pop(token, None)
    if not keys:
        return
    for key in keys:
        if _RESERVED.get(key) == token:
            _RESERVED.pop(key, None)


def is_reserved(worldline: str, session_id: str, conversation_id: str, attachment_id: str) -> bool:
    return (normalize_worldline(worldline), session_id, conversation_id, attachment_id) in _RESERVED


@dataclass(slots=True)
class PreparedAttachment:
    kind: str
    name: str
    mime: str
    data: bytes
    pages: int | None
    chars: int | None
    thumbnail: bytes | None
    cut: Sequence[spreadsheets.Cut] = ()


def normalize_mime(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def max_bytes_for_mime(mime: str) -> int:
    if mime in TEXT_MIMES:
        return MAX_TEXT_BYTES
    if mime in IMAGE_MIMES:
        return MAX_IMAGE_BYTES
    return MAX_DOCUMENT_BYTES


def sanitize_name(raw_name: str | None) -> str:
    cleaned = (raw_name or "").replace("\x00", "").strip()
    if not cleaned:
        raise AttachmentError(422, "invalid_attachment_name", "附件文件名不能为空。")
    cleaned = cleaned.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not cleaned or cleaned in {".", ".."} or len(cleaned) > 255:
        raise AttachmentError(422, "invalid_attachment_name", "附件文件名无效。")
    return cleaned


def _read_picture(data: bytes, expected_mime: str) -> Image.Image:
    """The picture the right way up; the first frame of one that moves."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as raw:
            actual_format = (raw.format or "").upper()
            if actual_format not in _PIL_FORMATS_BY_MIME.get(expected_mime, ()):
                raise AttachmentError(422, "invalid_attachment_content", "图片内容与声明的类型不一致。")
            raw.load()
            return ImageOps.exif_transpose(raw).copy()
    except AttachmentError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise AttachmentError(422, "invalid_attachment_content", "无法读取图片内容。") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit


def _as_png(data: bytes, mime: str) -> bytes:
    out = io.BytesIO()
    _read_picture(data, mime).save(out, format="PNG")
    return out.getvalue()


def _make_webp_thumbnail(data: bytes, expected_mime: str) -> bytes:
    from PIL import Image

    thumb = _read_picture(data, expected_mime)
    thumb.thumbnail((THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE), Image.Resampling.LANCZOS)
    if thumb.mode in {"RGBA", "LA"} or (thumb.mode == "P" and "transparency" in thumb.info):
        thumb = thumb.convert("RGBA")
    elif thumb.mode != "RGB":
        thumb = thumb.convert("RGB")
    out = io.BytesIO()
    thumb.save(out, format="WEBP", quality=82, method=4)
    return out.getvalue()


def prepare_upload(
    mime: str,
    data: bytes,
    *,
    name: str,
    kind: str = "file",
) -> PreparedAttachment:
    normalized_mime = normalize_mime(mime)
    if normalized_mime not in UPLOAD_MIMES:
        raise AttachmentError(415, "unsupported_attachment", "暂不支持这种文件类型。")
    clean_name = sanitize_name(name)
    if not data:
        raise AttachmentError(422, "attachment_empty", "不能上传空文件。")
    limit = max_bytes_for_mime(normalized_mime)
    if len(data) > limit:
        raise AttachmentError(413, "attachment_too_large", "文件大小超过上限。")

    if normalized_mime in CONVERTED_MIMES:
        data, normalized_mime = _as_png(data, normalized_mime), "image/png"
    if normalized_mime in IMAGE_MIMES:
        thumbnail = _make_webp_thumbnail(data, normalized_mime)
        return PreparedAttachment(
            kind="image",
            name=clean_name,
            mime=normalized_mime,
            data=data,
            pages=None,
            chars=None,
            thumbnail=thumbnail,
        )

    if normalized_mime in TEXT_MIMES:
        text = documents.plain_text(data)
        resolved_kind = "paste" if kind == "paste" else "file"
        return PreparedAttachment(
            kind=resolved_kind,
            name=clean_name,
            mime=normalized_mime,
            data=text.encode("utf-8"),
            pages=None,
            chars=len(text),
            thumbnail=None,
        )

    cut: Sequence[spreadsheets.Cut] = ()
    if normalized_mime in {DOCX_MIME, XLSX_MIME}:
        if normalized_mime == DOCX_MIME:
            text = documents.docx_text(data)
        else:
            workbook = spreadsheets.read_workbook(data)
            text, cut = workbook.text, workbook.cut
        content, pages, chars = text.encode("utf-8"), None, len(text)
        text_bytes = len(content)
    else:
        document = documents.READERS[normalized_mime](data)
        content, pages, chars = data, len(document.pages), document.chars
        text_bytes = len(document.text.encode("utf-8"))
    if text_bytes > MAX_TEXT_BYTES:
        raise AttachmentError(413, "attachment_too_large", "文件大小超过上限。")
    return PreparedAttachment(
        kind="file",
        name=clean_name,
        mime=normalized_mime,
        data=content,
        pages=pages,
        chars=chars,
        thumbnail=None,
        cut=cut,
    )


def _folder(worldline: str) -> str:
    return "attachments/" + ("sg" if normalize_worldline(worldline) == "steins_gate" else "beta")


def saved_voice_folder(worldline: str) -> str:
    return "attachments/saved_voices/" + ("sg" if normalize_worldline(worldline) == "steins_gate" else "beta")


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
    try:
        os.replace(_part(path), path)
    except FileNotFoundError:
        pass


async def stage_saved_voice(relative: str, data: bytes) -> None:
    await asyncio.to_thread(_write_part, _absolute(relative), data)


async def finish_saved_voice(relative: str, *, committed: bool) -> None:
    if committed:
        await asyncio.to_thread(_settle, _absolute(relative))
    else:
        await asyncio.to_thread(_unlink, relative)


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
    if row["kind"] == "image" and row["message_id"] is not None:
        item["delivered"] = None if row["delivered"] is None else bool(row["delivered"])
    if row["mime"] == "application/pdf" or row["pages"] is not None:
        item["pages"] = row["pages"]
    if row["chars"] is not None:
        item["chars"] = row["chars"]
    if row["cut"]:
        item["cut"] = json.loads(row["cut"])
    return item


async def store(worldline: str, session_id: str, conversation_id: str, *, kind: str, name: str, mime: str,
                data: bytes, pages: int | None = None, chars: int | None = None,
                thumbnail: bytes | None = None, original_size: int | None = None,
                cut: Sequence[spreadsheets.Cut] = ()) -> dict:
    """Write `.part` files, commit the row, then rename: a file with a real name always has a row behind it."""
    if mime not in EXTENSIONS:
        raise ValueError("unsupported attachment type")
    attachment_id = uuid.uuid4().hex
    file_path = f"{_folder(worldline)}/{attachment_id}{EXTENSIONS[mime]}"
    thumbnail_path: str | None = None
    written = [(_absolute(file_path), data)]
    if thumbnail is not None:
        thumbnail_path = f"{_folder(worldline)}/{attachment_id}.thumb.webp"
        written.append((_absolute(thumbnail_path), thumbnail))
    for path, content in written:
        await asyncio.to_thread(_write_part, path, content)
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            """INSERT INTO attachments(id,session_id,conversation_id,kind,name,mime,size,pages,chars,
                                       file_path,thumbnail_path,cut) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (attachment_id, session_id, conversation_id, kind, name, mime,
             original_size if original_size is not None else len(data), pages, chars,
             file_path, thumbnail_path, json.dumps(cut, ensure_ascii=False) if cut else None),
        )
        await db.commit()
        row = await (await db.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,))).fetchone()
    finally:
        await db.close()
    for path, _ in written:
        await asyncio.to_thread(_settle, path)
    return describe(row)


class AttachmentUnavailable(Exception):
    """A file that was to be used again cannot be read or written."""


async def offer(worldline: str, conversation_id: str, attachment_ids: Sequence[str], provider_id: str | None) -> None:
    """Note whose request carries these pictures, so a turn that ends early can bring them again to the same provider.
    None takes the note back: that provider turned the request down."""
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            """UPDATE attachments SET offered_to=?
               WHERE conversation_id=? AND id IN (SELECT value FROM json_each(?))""",
            (provider_id, conversation_id, json.dumps(list(attachment_ids))),
        )
        await db.commit()
    finally:
        await db.close()


async def copy_as_drafts(
    worldline: str, session_id: str, conversation_id: str, message_id: int, wanted: Sequence[str],
) -> list[dict]:
    """These files of a sent line, once more, for a line sent in its place. All of them, or AttachmentUnavailable."""
    rows = [row for row in (await raw_for_messages(worldline, conversation_id, [message_id])).get(message_id, [])
            if row["id"] in wanted]
    if len(rows) < len(set(wanted)):
        raise AttachmentUnavailable
    contents: list[bytes] = []
    for row in rows:
        data = await asyncio.to_thread(read_bytes, row["file_path"])
        if data is None:
            raise AttachmentUnavailable
        contents.append(data)
    copies: list[dict] = []
    try:
        for row, data in zip(rows, contents, strict=True):
            thumbnail = await asyncio.to_thread(read_bytes, row["thumbnail_path"]) if row["thumbnail_path"] else None
            copies.append(await store(
                worldline, session_id, conversation_id, kind=row["kind"], name=row["name"], mime=row["mime"],
                data=data, pages=row["pages"], chars=row["chars"], thumbnail=thumbnail, original_size=row["size"],
                cut=json.loads(row["cut"] or "[]"),
            ))
    except OSError as exc:
        for copy in copies:
            await discard(worldline, session_id, conversation_id, copy["id"])
        raise AttachmentUnavailable from exc
    return copies


async def get_attachment(worldline: str, session_id: str, conversation_id: str, attachment_id: str) -> dict | None:
    db = await get_db(worldline, "history")
    try:
        row = await (await db.execute(
            "SELECT * FROM attachments WHERE id=? AND session_id=? AND conversation_id=?",
            (attachment_id, session_id, conversation_id),
        )).fetchone()
    finally:
        await db.close()
    return dict(row) if row is not None else None


async def list_by_ids(
    worldline: str,
    session_id: str,
    conversation_id: str,
    attachment_ids: list[str],
    *,
    unbound_only: bool = False,
) -> list[dict]:
    if not attachment_ids:
        return []
    db = await get_db(worldline, "history")
    try:
        clause = " AND message_id IS NULL" if unbound_only else ""
        rows = await (await db.execute(
            f"""SELECT * FROM attachments
                WHERE session_id=? AND conversation_id=?{clause}
                  AND id IN (SELECT value FROM json_each(?))""",
            (session_id, conversation_id, json.dumps(attachment_ids)),
        )).fetchall()
    finally:
        await db.close()
    by_id = {str(row["id"]): dict(row) for row in rows}
    return [by_id[aid] for aid in attachment_ids if aid in by_id]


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


async def raw_for_messages(worldline: str, conversation_id: str, message_ids: list[int]) -> dict[int, list[dict]]:
    if not message_ids:
        return {}
    db = await get_db(worldline, "history")
    try:
        rows = await (await db.execute(
            """SELECT * FROM attachments
               WHERE conversation_id=? AND message_id IN (SELECT value FROM json_each(?))
               ORDER BY created_at, id""",
            (conversation_id, json.dumps(message_ids)),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict]] = {}
    for row in rows:
        grouped.setdefault(int(row["message_id"]), []).append(dict(row))
    return grouped


def read_bytes(relative: str) -> bytes | None:
    try:
        path = _absolute(relative)
    except ValueError:
        return None
    if not path.is_file():
        return None
    return path.read_bytes()


def read_text(row: dict) -> str | None:
    raw = read_bytes(row["file_path"])
    if raw is None:
        return None
    return raw.decode("utf-8-sig", errors="replace")


def read_document(row: dict) -> documents.Document | None:
    raw = read_bytes(row["file_path"])
    if raw is None:
        return None
    try:
        return documents.READERS[row["mime"]](raw)
    except AttachmentError:
        return None


def page_pictures(row: dict, numbers: Sequence[int]) -> list[bytes]:
    return documents.pdf_page_pictures(_absolute(row["file_path"]).read_bytes(), numbers)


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
        rows = await (await db.execute(
            "SELECT file_path, thumbnail_path FROM attachments UNION ALL SELECT file_path, NULL FROM saved_voices"
        )).fetchall()
    finally:
        await db.close()
    known: set[str] = set()
    for row in rows:
        known.add(row[0])
        if row[1] is not None:
            known.add(row[1])
    strays = 0
    for folder in (_folder(worldline), saved_voice_folder(worldline)):
        directory = get_data_root() / folder
        for path in directory.glob("*.part") if directory.is_dir() else []:
            final = f"{folder}/{path.name.removesuffix('.part')}"
            if final in known:
                await asyncio.to_thread(_settle, _absolute(final))
            else:
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if datetime.fromtimestamp(mtime, timezone.utc) < cutoff and await asyncio.to_thread(
                    _unlink, f"{folder}/{path.name}"
                ):
                    strays += 1
    return strays + await sweep_pending_deletions(worldline)
