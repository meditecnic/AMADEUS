"""Attachment files: stored by id under the worldline's folder, erased through tombstones."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import json
import lzma
import os
from pathlib import Path
import posixpath
import uuid
import xml.etree.ElementTree as ET
from xml.parsers import expat
import zipfile
import zlib

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.db import get_data_root, get_db, normalize_worldline

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})
OCR_MIMES = frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
})
TEXT_MIMES = frozenset({
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
})
TEXT_CONTEXT_MIMES = TEXT_MIMES | frozenset({DOCX_MIME})
EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    DOCX_MIME: ".txt",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
}
_PIL_FORMAT_BY_MIME = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
}

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_DOCUMENT_PAGES = 50
MAX_ATTACHMENTS_PER_MESSAGE = 8
THUMBNAIL_MAX_EDGE = 512
MAX_IMAGE_PIXELS = 50_000_000
MAX_OOXML_ENTRIES = 2048
MAX_OOXML_PART_BYTES = 16 * 1024 * 1024
MAX_OOXML_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_XML_DEPTH = 512
DRAFT_TTL = timedelta(hours=24)

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC_NS = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_REL_ID_ATTR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DOCX_SKIP_TAGS = frozenset({
    f"{_W_NS}del",
    f"{_W_NS}moveFrom",
    f"{_W_NS}pPr",
    f"{_W_NS}rPr",
    f"{_W_NS}tblPr",
    f"{_W_NS}tblGrid",
    f"{_W_NS}tcPr",
    f"{_W_NS}trPr",
    f"{_W_NS}instrText",
    f"{_W_NS}commentReference",
    f"{_W_NS}footnoteReference",
    f"{_W_NS}endnoteReference",
    f"{_MC_NS}Fallback",
})

class _UnsafeXmlError(ValueError):
    pass


_OOXML_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    expat.ExpatError,
    ET.ParseError,
    _UnsafeXmlError,
    KeyError,
    ValueError,
    OSError,
    RuntimeError,
    RecursionError,
)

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


class AttachmentError(ValueError):
    def __init__(self, status_code: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status_code = status_code
        self.code = code
        self.message = message or code


@dataclass(slots=True)
class PreparedAttachment:
    kind: str
    name: str
    mime: str
    data: bytes
    pages: int | None
    chars: int | None
    thumbnail: bytes | None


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


def _make_webp_thumbnail(data: bytes, expected_mime: str) -> bytes:
    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as raw:
            actual_format = (raw.format or "").upper()
            if actual_format != _PIL_FORMAT_BY_MIME.get(expected_mime):
                raise AttachmentError(422, "invalid_attachment_content", "图片内容与声明的类型不一致。")
            raw.load()
            img = ImageOps.exif_transpose(raw)
            thumb = img.copy()
    except AttachmentError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise AttachmentError(422, "invalid_attachment_content", "无法读取图片内容。") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    thumb.thumbnail((THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE), Image.Resampling.LANCZOS)
    if thumb.mode in {"RGBA", "LA"} or (thumb.mode == "P" and "transparency" in thumb.info):
        thumb = thumb.convert("RGBA")
    elif thumb.mode != "RGB":
        thumb = thumb.convert("RGB")
    out = io.BytesIO()
    thumb.save(out, format="WEBP", quality=82, method=4)
    return out.getvalue()


def _count_pdf_pages(data: bytes) -> int:
    if b"%PDF-" not in data[:1024]:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PDF 文件。")
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise AttachmentError(422, "invalid_attachment_content", "不支持加密的 PDF 文件。")
        pages = len(reader.pages)
    except AttachmentError:
        raise
    except (PdfReadError, KeyError, ValueError, TypeError, OSError, RecursionError) as exc:
        raise AttachmentError(422, "invalid_attachment_content", "PDF 文件损坏或无法确定页数。") from exc
    if pages <= 0:
        raise AttachmentError(422, "invalid_attachment_content", "PDF 文件没有可识别的页面。")
    return pages


def _parse_xml_safe(raw: bytes) -> ET.Element:
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator=" ")
    depth = 0

    def _forbid(*_args, **_kwargs) -> None:
        raise _UnsafeXmlError("XML DTD and entity declarations are forbidden")

    def _qname(name: str) -> str:
        if " " in name:
            uri, local = name.rsplit(" ", 1)
            return f"{{{uri}}}{local}"
        return name

    def _start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_XML_DEPTH:
            raise _UnsafeXmlError("XML nesting depth exceeds limit")
        builder.start(_qname(name), {_qname(k): v for k, v in attrs.items()})

    def _end(name: str) -> None:
        nonlocal depth
        depth -= 1
        builder.end(_qname(name))

    parser.StartDoctypeDeclHandler = _forbid
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = builder.data
    parser.Parse(raw, True)
    root = builder.close()
    if root is None:
        raise _UnsafeXmlError("XML document has no root element")
    return root


def _validate_ooxml_archive(zf: zipfile.ZipFile) -> set[str]:
    infos = zf.infolist()
    if len(infos) > MAX_OOXML_ENTRIES:
        raise AttachmentError(422, "invalid_attachment_content", "文档内部条目数量超过上限。")
    total_declared = 0
    names: set[str] = set()
    for info in infos:
        if info.file_size > MAX_OOXML_PART_BYTES:
            raise AttachmentError(422, "invalid_attachment_content", "文档单个部件解压体积超过上限。")
        total_declared += info.file_size
        if total_declared > MAX_OOXML_UNCOMPRESSED_BYTES:
            raise AttachmentError(422, "invalid_attachment_content", "文档解压后总体积超过上限。")
        names.add(info.filename)
    return names


def _read_zip_part_bounded(
    zf: zipfile.ZipFile,
    name: str,
    remaining_total: int,
) -> tuple[bytes, int]:
    limit = min(MAX_OOXML_PART_BYTES, remaining_total)
    chunks: list[bytes] = []
    read_bytes = 0
    with zf.open(name, "r") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            read_bytes += len(chunk)
            if read_bytes > limit:
                raise AttachmentError(422, "invalid_attachment_content", "文档解压后体积超过上限。")
            chunks.append(chunk)
    return b"".join(chunks), remaining_total - read_bytes


def _docx_run_hidden(run: ET.Element) -> bool:
    vanish = run.find(f"{_W_NS}rPr/{_W_NS}vanish")
    if vanish is None:
        return False
    return vanish.get(f"{_W_NS}val", "true").strip().lower() not in {"0", "false", "off"}


def _extract_docx_inline(node: ET.Element, out: list[str]) -> None:
    if node.tag in _DOCX_SKIP_TAGS:
        return
    if node.tag == f"{_W_NS}r" and _docx_run_hidden(node):
        return
    if node.tag == f"{_W_NS}t":
        if node.text:
            out.append(node.text)
        return
    if node.tag == f"{_W_NS}tab":
        out.append("\t")
        return
    if node.tag in {f"{_W_NS}br", f"{_W_NS}cr"}:
        out.append("\n")
        return
    if node.tag == f"{_W_NS}noBreakHyphen":
        out.append("-")
        return
    for child in node:
        _extract_docx_inline(child, out)


def _extract_docx_blocks(container: ET.Element, blocks: list[str]) -> None:
    for child in container:
        if child.tag in _DOCX_SKIP_TAGS:
            continue
        if child.tag == f"{_W_NS}p":
            parts: list[str] = []
            _extract_docx_inline(child, parts)
            line = "".join(parts).strip()
            if line:
                blocks.append(line)
        elif child.tag == f"{_W_NS}tbl":
            rows: list[str] = []
            for tr in child:
                if tr.tag != f"{_W_NS}tr":
                    continue
                cells: list[str] = []
                for tc in tr:
                    if tc.tag != f"{_W_NS}tc":
                        continue
                    cell_blocks: list[str] = []
                    _extract_docx_blocks(tc, cell_blocks)
                    cells.append(" ".join(cell_blocks))
                if any(cells):
                    rows.append("\t".join(cells))
            if rows:
                blocks.append("\n".join(rows))
        elif child.tag in {f"{_W_NS}sdt", f"{_W_NS}sdtContent"}:
            _extract_docx_blocks(child, blocks)


def _extract_docx_text(data: bytes) -> tuple[bytes, int]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = _validate_ooxml_archive(zf)
            if "word/document.xml" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "不是有效的 Word（.docx）文档。")
            doc_raw, _ = _read_zip_part_bounded(zf, "word/document.xml", MAX_OOXML_UNCOMPRESSED_BYTES)
            root = _parse_xml_safe(doc_raw)
            body = root.find(f"{_W_NS}body")
            if body is None:
                raise AttachmentError(422, "invalid_attachment_content", "Word 文档缺少正文结构。")
            blocks: list[str] = []
            _extract_docx_blocks(body, blocks)
    except AttachmentError:
        raise
    except _OOXML_ERRORS as exc:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 Word（.docx）文档。") from exc

    text = "\n".join(blocks).strip()
    if not text:
        raise AttachmentError(422, "attachment_empty", "Word 文档中没有可读取的正文文字。")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_TEXT_BYTES:
        raise AttachmentError(413, "attachment_too_large", "文件大小超过上限。")
    return encoded, len(text)


def _resolve_pptx_target(target: str) -> str | None:
    cleaned = target.strip().replace("\\", "/")
    if not cleaned:
        return None
    normalized = posixpath.normpath(cleaned.lstrip("/") if cleaned.startswith("/") else f"ppt/{cleaned}")
    if normalized in {"", ".", ".."} or normalized.startswith("../") or "/../" in normalized:
        return None
    return normalized


def _count_pptx_pages(data: bytes) -> int:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = _validate_ooxml_archive(zf)
            if "ppt/presentation.xml" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PPTX 文件。")
            if "ppt/_rels/presentation.xml.rels" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "PPTX 缺少关系表。")
            remaining = MAX_OOXML_UNCOMPRESSED_BYTES
            pres_raw, remaining = _read_zip_part_bounded(zf, "ppt/presentation.xml", remaining)
            pres_root = _parse_xml_safe(pres_raw)
            slide_rids = [
                elem.attrib.get(_REL_ID_ATTR)
                for elem in pres_root.iter()
                if elem.tag.endswith("}sldId") or elem.tag == "sldId"
            ]
            if not slide_rids:
                raise AttachmentError(422, "invalid_attachment_content", "PPTX 文件没有可识别的幻灯片。")
            rels_raw, remaining = _read_zip_part_bounded(zf, "ppt/_rels/presentation.xml.rels", remaining)
            rels_root = _parse_xml_safe(rels_raw)
            targets: dict[str, str] = {}
            for elem in rels_root.iter():
                if elem.tag.endswith("}Relationship") or elem.tag == "Relationship":
                    if (elem.attrib.get("TargetMode") or "").strip().lower() == "external":
                        continue
                    rel_id = elem.attrib.get("Id")
                    if rel_id:
                        targets[rel_id] = elem.attrib.get("Target", "")
            for rid in slide_rids:
                if not rid or rid not in targets:
                    raise AttachmentError(422, "invalid_attachment_content", "PPTX 幻灯片引用不完整。")
                part = _resolve_pptx_target(targets[rid])
                if not part or part not in names:
                    raise AttachmentError(422, "invalid_attachment_content", "PPTX 幻灯片引用不完整。")
                slide_raw, remaining = _read_zip_part_bounded(zf, part, remaining)
                _parse_xml_safe(slide_raw)
            return len(slide_rids)
    except AttachmentError:
        raise
    except _OOXML_ERRORS as exc:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PPTX 文件。") from exc


def prepare_upload(
    mime: str,
    data: bytes,
    *,
    name: str,
    kind: str = "file",
) -> PreparedAttachment:
    normalized_mime = normalize_mime(mime)
    if normalized_mime not in EXTENSIONS:
        raise AttachmentError(415, "unsupported_attachment", "暂不支持这种文件类型。")
    clean_name = sanitize_name(name)
    if not data:
        raise AttachmentError(422, "attachment_empty", "不能上传空文件。")
    limit = max_bytes_for_mime(normalized_mime)
    if len(data) > limit:
        raise AttachmentError(413, "attachment_too_large", "文件大小超过上限。")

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
        if b"\x00" in data:
            raise AttachmentError(422, "invalid_attachment_content", "文本文件包含二进制内容。")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AttachmentError(422, "invalid_attachment_content", "文本文件不是有效的 UTF-8 编码。") from exc
        resolved_kind = "paste" if kind == "paste" else "file"
        return PreparedAttachment(
            kind=resolved_kind,
            name=clean_name,
            mime=normalized_mime,
            data=data,
            pages=None,
            chars=len(text),
            thumbnail=None,
        )

    if normalized_mime == DOCX_MIME:
        extracted_bytes, chars = _extract_docx_text(data)
        return PreparedAttachment(
            kind="file",
            name=clean_name,
            mime=normalized_mime,
            data=extracted_bytes,
            pages=None,
            chars=chars,
            thumbnail=None,
        )

    if normalized_mime == "application/pdf":
        pages = _count_pdf_pages(data)
    elif normalized_mime == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        pages = _count_pptx_pages(data)
    else:
        raise AttachmentError(415, "unsupported_attachment", "暂不支持这种文件类型。")

    if pages > MAX_DOCUMENT_PAGES:
        raise AttachmentError(
            422,
            "attachment_too_many_pages",
            f"文档页数超过上限（最多 {MAX_DOCUMENT_PAGES} 页）。",
        )
    return PreparedAttachment(
        kind="file",
        name=clean_name,
        mime=normalized_mime,
        data=data,
        pages=pages,
        chars=None,
        thumbnail=None,
    )


def _folder(worldline: str) -> str:
    return "attachments/" + ("sg" if normalize_worldline(worldline) == "steins_gate" else "beta")


def ocr_relative_path(file_path: str) -> str:
    p = Path(file_path)
    return f"{p.parent.as_posix()}/{p.stem}.ocr.txt"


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
    if row["kind"] == "image" and row["message_id"] is not None:
        item["delivered"] = None if row["delivered"] is None else bool(row["delivered"])
    if row["mime"] == "application/pdf" or row["pages"] is not None:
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


async def bind(worldline: str, session_id: str, conversation_id: str, attachment_ids: list[str],
               message_id: int) -> int:
    db = await get_db(worldline, "history")
    try:
        cursor = await db.execute(
            """UPDATE attachments SET message_id=?, delivered=0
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


def read_ocr_text(row: dict) -> str | None:
    raw = read_bytes(ocr_relative_path(row["file_path"]))
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace")


async def save_ocr_text(
    worldline: str,
    attachment_id: str,
    file_path: str,
    text: str,
    *,
    pages: int | None = None,
) -> None:
    ocr_path = _absolute(ocr_relative_path(file_path))
    encoded = text.encode("utf-8")
    await asyncio.to_thread(_write_part, ocr_path, encoded)
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            "UPDATE attachments SET pages=COALESCE(?, pages), chars=? WHERE id=?",
            (pages, len(text), attachment_id),
        )
        await db.commit()
    finally:
        await db.close()
    await asyncio.to_thread(_settle, ocr_path)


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
    targets = [path]
    if not relative.endswith((".thumb.webp", ".ocr.txt", ".part")):
        try:
            targets.append(_absolute(ocr_relative_path(relative)))
        except ValueError:
            pass
    try:
        for target in targets:
            _part(target).unlink(missing_ok=True)
            target.unlink(missing_ok=True)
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
            "SELECT file_path, thumbnail_path FROM attachments"
        )).fetchall()
    finally:
        await db.close()
    known: set[str] = set()
    for row in rows:
        known.add(row[0])
        known.add(ocr_relative_path(row[0]))
        if row[1] is not None:
            known.add(row[1])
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
