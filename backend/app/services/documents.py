"""Reads what is inside PDF, Word and PowerPoint files, on this machine."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import closing
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import io
import lzma
import math
import posixpath
import threading
from typing import Any, NoReturn
import xml.etree.ElementTree as ET
from xml.parsers import expat
import zipfile
import zlib

PDF_MIME = "application/pdf"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

MAX_DOCUMENT_PAGES = 200
MAX_OOXML_ENTRIES = 2048
MAX_OOXML_PART_BYTES = 16 * 1024 * 1024
MAX_OOXML_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_XML_DEPTH = 512
MAX_XML_ELEMENTS = 100_000
PAGE_PICTURE_EDGE = 1536
# A picture or a drawing has to take this much of the page: a logo in the header does not count.
PICTURED_SHARE = 0.05
MAX_PAGE_SHAPES = 2000

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_MC_NS = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_REL_ID_ATTR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_STRICT_NAMESPACES = {
    "http://purl.oclc.org/ooxml/wordprocessingml/main": _W_NS,
    "http://purl.oclc.org/ooxml/drawingml/main": _A_NS,
    "http://purl.oclc.org/ooxml/officeDocument/relationships": "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}",
}
_DOCX_WRAPPERS = {f"{_W_NS}sdt", f"{_W_NS}sdtContent", f"{_W_NS}customXml"}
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


class AttachmentError(ValueError):
    def __init__(self, status_code: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status_code = status_code
        self.code = code
        self.message = message or code


@dataclass(frozen=True, slots=True)
class Document:
    pages: tuple[str, ...]
    pictured: tuple[int, ...]
    """Pages, counted from 1, that show something their text does not carry: a scan, a photo, a chart."""

    @property
    def chars(self) -> int:
        return sum(map(len, self.pages))

    @property
    def text(self) -> str:
        return "\n\n".join(f"[第 {number} 页]\n{page}" for number, page in enumerate(self.pages, 1) if page)


def _parse_xml_part(
    zf: zipfile.ZipFile, part: str, remaining: int,
) -> tuple[ET.Element, int]:
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator=" ")
    depth = 0
    elements = 0

    def _forbid(*_args, **_kwargs) -> NoReturn:
        raise _UnsafeXmlError("XML DTD and entity declarations are forbidden")

    @lru_cache(maxsize=256)
    def _qname(name: str) -> str:
        if " " in name:
            uri, local = name.rsplit(" ", 1)
            return _STRICT_NAMESPACES.get(uri, f"{{{uri}}}") + local
        return name

    def _start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, elements
        elements += 1
        if elements > MAX_XML_ELEMENTS:
            raise _UnsafeXmlError("XML element count exceeds limit")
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
    limit = min(MAX_OOXML_PART_BYTES, remaining)
    with zf.open(part) as stream:
        while chunk := stream.read(65536):
            limit -= len(chunk)
            remaining -= len(chunk)
            if limit < 0:
                raise AttachmentError(422, "invalid_attachment_content", "文档解压后体积超过上限。")
            parser.Parse(chunk, False)
    parser.Parse(b"", True)
    root = builder.close()
    if root is None:
        raise _UnsafeXmlError("XML document has no root element")
    return root, remaining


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


def _docx_children(container: ET.Element) -> Iterator[ET.Element]:
    for child in container:
        if child.tag in _DOCX_WRAPPERS:
            yield from _docx_children(child)
        else:
            yield child


def _extract_docx_blocks(container: ET.Element, blocks: list[str]) -> None:
    for child in _docx_children(container):
        if child.tag == f"{_W_NS}p":
            parts: list[str] = []
            _extract_docx_inline(child, parts)
            line = "".join(parts).strip()
            if line:
                blocks.append(line)
        elif child.tag == f"{_W_NS}tbl":
            rows: list[str] = []
            for tr in _docx_children(child):
                if tr.tag != f"{_W_NS}tr":
                    continue
                cells: list[str] = []
                for tc in _docx_children(tr):
                    if tc.tag != f"{_W_NS}tc":
                        continue
                    cell_blocks: list[str] = []
                    _extract_docx_blocks(tc, cell_blocks)
                    cells.append(" ".join(cell_blocks))
                if any(cells):
                    rows.append("\t".join(cells))
            if rows:
                blocks.append("\n".join(rows))


def docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = _validate_ooxml_archive(zf)
            if "word/document.xml" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "不是有效的 Word（.docx）文档。")
            root, _ = _parse_xml_part(zf, "word/document.xml", MAX_OOXML_UNCOMPRESSED_BYTES)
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
        raise AttachmentError(422, "attachment_no_text", "Word 文档中没有可读取的正文文字。")
    return text


def _resolve_pptx_target(target: str) -> str | None:
    cleaned = target.strip().replace("\\", "/")
    if not cleaned:
        return None
    normalized = posixpath.normpath(cleaned.lstrip("/") if cleaned.startswith("/") else f"ppt/{cleaned}")
    if normalized in {"", ".", ".."} or normalized.startswith("../") or "/../" in normalized:
        return None
    return normalized


def _slide_blocks(node: ET.Element, blocks: list[str]) -> None:
    for child in node:
        if child.tag == f"{_A_NS}p":
            line = "".join(
                "\n" if piece.tag == f"{_A_NS}br" else "\t" if piece.tag == f"{_A_NS}tab" else piece.text or ""
                for piece in child.iter() if piece.tag in {f"{_A_NS}t", f"{_A_NS}br", f"{_A_NS}tab"}
            ).strip()
            if line:
                blocks.append(line)
        elif child.tag == f"{_A_NS}tr":
            cells: list[str] = []
            for cell in child.iterfind(f"{_A_NS}tc"):
                lines: list[str] = []
                _slide_blocks(cell, lines)
                cells.append(" ".join(lines))
            if any(cells):
                blocks.append("\t".join(cells))
        elif child.tag != f"{_MC_NS}Fallback":
            _slide_blocks(child, blocks)


def _read_pptx(data: bytes) -> Document:
    pages: list[str] = []
    pictured: list[int] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = _validate_ooxml_archive(zf)
            if "ppt/presentation.xml" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PPTX 文件。")
            if "ppt/_rels/presentation.xml.rels" not in names:
                raise AttachmentError(422, "invalid_attachment_content", "PPTX 缺少关系表。")
            remaining = MAX_OOXML_UNCOMPRESSED_BYTES
            pres_root, remaining = _parse_xml_part(zf, "ppt/presentation.xml", remaining)
            slide_rids = [
                elem.attrib.get(_REL_ID_ATTR)
                for elem in pres_root.iter()
                if elem.tag.endswith("}sldId") or elem.tag == "sldId"
            ]
            if not slide_rids:
                raise AttachmentError(422, "invalid_attachment_content", "PPTX 文件没有可识别的幻灯片。")
            _check_page_count(len(slide_rids))
            rels_root, remaining = _parse_xml_part(zf, "ppt/_rels/presentation.xml.rels", remaining)
            targets: dict[str, str] = {}
            for elem in rels_root.iter():
                if elem.tag.endswith("}Relationship") or elem.tag == "Relationship":
                    if (elem.attrib.get("TargetMode") or "").strip().lower() == "external":
                        continue
                    rel_id = elem.attrib.get("Id")
                    if rel_id:
                        targets[rel_id] = elem.attrib.get("Target", "")
            for number, rid in enumerate(slide_rids, 1):
                if not rid or rid not in targets:
                    raise AttachmentError(422, "invalid_attachment_content", "PPTX 幻灯片引用不完整。")
                part = _resolve_pptx_target(targets[rid])
                if not part or part not in names:
                    raise AttachmentError(422, "invalid_attachment_content", "PPTX 幻灯片引用不完整。")
                slide, remaining = _parse_xml_part(zf, part, remaining)
                blocks: list[str] = []
                _slide_blocks(slide, blocks)
                pages.append("\n".join(blocks))
                if any(elem.tag.endswith(("}pic", "}chart", "}relIds")) for elem in slide.iter()):
                    pictured.append(number)
    except AttachmentError:
        raise
    except _OOXML_ERRORS as exc:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PPTX 文件。") from exc
    if not any(pages):
        raise AttachmentError(422, "attachment_no_text", "PPTX 里没有文字。")
    return Document(tuple(pages), tuple(pictured))


# PDFium takes one call at a time in a process, closing included: everything it opens is closed under this lock.
_PDFIUM = threading.Lock()


def _is_drawing(shape: Any, raw: Any) -> bool:
    """Curves, slanted lines and coloured areas draw something; straight lines and grey boxes make tables."""
    red, green, blue, alpha = (ctypes.c_uint() for _ in range(4))
    mode, stroked = ctypes.c_int(), raw.FPDF_BOOL()
    raw.FPDFPath_GetDrawMode(shape, mode, stroked)
    if mode.value and raw.FPDFPageObj_GetFillColor(shape, red, green, blue, alpha):
        channels = red.value, green.value, blue.value
        if max(channels) - min(channels) > 40:
            return True
    x, y = ctypes.c_float(), ctypes.c_float()
    previous = None
    for index in range(min(raw.FPDFPath_CountSegments(shape), 40)):
        segment = raw.FPDFPath_GetPathSegment(shape, index)
        kind = raw.FPDFPathSegment_GetType(segment)
        if kind == raw.FPDF_SEGMENT_BEZIERTO:
            return True
        raw.FPDFPathSegment_GetPoint(segment, x, y)
        point = x.value, y.value
        if (kind == raw.FPDF_SEGMENT_LINETO and previous is not None
                and abs(point[0] - previous[0]) > 1 and abs(point[1] - previous[1]) > 1):
            return True
        previous = point
    return False


def _has_picture(page: Any, pdfium: Any, raw: Any) -> bool:
    width, height = page.get_size()
    left = bottom = math.inf
    right = top = -math.inf
    shapes = page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING))
    for count, shape in enumerate(shapes, 1):
        if count > MAX_PAGE_SHAPES:
            return True
        if shape.type == raw.FPDF_PAGEOBJ_PATH and not _is_drawing(shape, raw):
            continue
        # Only an outermost group is placed in the page's own coordinates.
        while shape.container is not None:
            shape = shape.container
        try:
            box = shape.get_bounds()
        except pdfium.PdfiumError:
            continue
        left, bottom, right, top = min(left, box[0]), min(bottom, box[1]), max(right, box[2]), max(top, box[3])
        if (right - left) * (top - bottom) >= PICTURED_SHARE * width * height:
            return True
    return False


def _page_text(page: Any) -> str:
    with closing(page.get_textpage()) as textpage:
        text = textpage.get_text_bounded()
    # PDFium marks a hyphen that broke a line with U+0002.
    text = text.replace("\r\n", "\n").replace("\x02", "-")
    return "".join(char for char in text if char in "\n\t" or char >= " ").strip()


def _read_pdf(data: bytes) -> Document:
    if b"%PDF-" not in data[:1024]:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 PDF 文件。")
    pages: list[str] = []
    pictured: list[int] = []
    with _PDFIUM:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw

        try:
            with closing(pdfium.PdfDocument(data)) as pdf:
                _check_page_count(len(pdf))
                for number in range(1, len(pdf) + 1):
                    with closing(pdf[number - 1]) as page:
                        text = _page_text(page)
                        pages.append(text)
                        if _has_picture(page, pdfium, raw) or (not text and raw.FPDFPage_CountObjects(page)):
                            pictured.append(number)
        except pdfium.PdfiumError as exc:
            if exc.err_code == raw.FPDF_ERR_PASSWORD:
                raise AttachmentError(422, "attachment_encrypted", "PDF 文件有密码。") from exc
            raise AttachmentError(422, "invalid_attachment_content", "PDF 文件损坏，打不开。") from exc
    if not any(pages) and not pictured:
        raise AttachmentError(422, "attachment_empty", "这份 PDF 里没有内容。")
    return Document(tuple(pages), tuple(pictured))


def _check_page_count(pages: int) -> None:
    if pages > MAX_DOCUMENT_PAGES:
        raise AttachmentError(
            422, "attachment_too_many_pages", f"文档页数超过上限（最多 {MAX_DOCUMENT_PAGES} 页）。",
        )


READERS = {PDF_MIME: _read_pdf, PPTX_MIME: _read_pptx}


def pdf_page_pictures(data: bytes, numbers: Sequence[int]) -> list[bytes]:
    """Draw these pages, counted from 1, as JPEG files a model that sees images can read."""
    pictures: list[bytes] = []
    with _PDFIUM:
        import pypdfium2 as pdfium

        with closing(pdfium.PdfDocument(data)) as pdf:
            for number in numbers:
                with closing(pdf[number - 1]) as page:
                    scale = PAGE_PICTURE_EDGE / max(*page.get_size(), 1)
                    with closing(page.render(scale=scale)) as bitmap:
                        out = io.BytesIO()
                        bitmap.to_pil().convert("RGB").save(out, format="JPEG", quality=80)
                        pictures.append(out.getvalue())
    return pictures
