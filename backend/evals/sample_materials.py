"""Synthetic stage 2 materials: images, documents and web pages written entirely by code."""

import io
from pathlib import Path
from xml.sax.saxutils import escape
import zipfile

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).resolve().parents[2] / "desktop" / "public" / "assets" / "fonts" / "memory" / "LXGWNeoXiHei.ttf"
PAGES = Path(__file__).with_name("fixtures") / "stage2_pages"

PALETTES = {
    "notice": ((255, 247, 214), (60, 40, 10)),
    "receipt": ((250, 250, 250), (30, 30, 30)),
    "board": ((245, 250, 245), (20, 60, 40)),
    "table": ((255, 255, 255), (20, 20, 20)),
    "menu": ((255, 240, 225), (90, 30, 10)),
    "chat": ((236, 244, 255), (15, 40, 90)),
    "parcel": ((255, 255, 255), (20, 20, 20)),
    "poster": ((235, 255, 250), (0, 70, 70)),
    "label": ((235, 235, 240), (25, 25, 35)),
    "bars": ((255, 255, 255), (20, 20, 20)),
}
WIDTH = 760
TITLE_SIZE, BODY_SIZE, LINE_HEIGHT = 38, 28, 46


def _font(size):
    if not FONT.is_file():
        raise FileNotFoundError(f"样本图需要仓内字体文件 {FONT.name}")
    return ImageFont.truetype(str(FONT), size)


def image_lines(spec):
    """Every string the image shows, in reading order: the plaintext ground truth."""
    lines = [spec["title"]]
    if "rows" in spec:
        lines += [" ".join(row) for row in spec["rows"]]
    elif "bars" in spec:
        lines += [f"{label} {value}" for label, value in spec["bars"]]
    else:
        lines += spec["lines"]
    return lines


def render_image(spec):
    background, ink = PALETTES[spec["scene"]]
    title_font, body_font = _font(TITLE_SIZE), _font(BODY_SIZE)
    rows = spec.get("rows") or spec.get("bars") or spec["lines"]
    height = 40 + 70 + len(rows) * LINE_HEIGHT + 40
    image = Image.new("RGB", (WIDTH, height), background)
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, WIDTH - 10, height - 10), outline=ink, width=3)
    draw.text((40, 30), spec["title"], font=title_font, fill=ink)
    top = 110
    if "rows" in spec:
        columns = [40 + sum(widths) for widths in _column_offsets(spec["rows"], body_font, draw)]
        for index, row in enumerate(spec["rows"]):
            for x, cell in zip(columns, row):
                draw.text((x, top + index * LINE_HEIGHT), cell, font=body_font, fill=ink)
    elif "bars" in spec:
        largest = max(value for _, value in spec["bars"])
        for index, (label, value) in enumerate(spec["bars"]):
            y = top + index * LINE_HEIGHT
            draw.text((40, y), label, font=body_font, fill=ink)
            length = int(380 * value / largest)
            draw.rectangle((160, y + 6, 160 + length, y + 34), fill=(90, 140, 200))
            draw.text((170 + length, y), str(value), font=body_font, fill=ink)
    else:
        for index, line in enumerate(spec["lines"]):
            draw.text((40, top + index * LINE_HEIGHT), line, font=body_font, fill=ink)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _column_offsets(rows, font, draw):
    count = len(rows[0])
    widths = [max(draw.textlength(row[index], font=font) for row in rows) + 36 for index in range(count)]
    return [widths[:index] for index in range(count)]


def scanned_pdf(pages):
    images = [Image.open(io.BytesIO(render_image({"scene": "notice", "title": page[0], "lines": page[1:]})))
              for page in pages]
    buffer = io.BytesIO()
    images[0].save(buffer, format="PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
RELS_TYPE = "application/vnd.openxmlformats-package.relationships+xml"
XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def _package(parts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, XML_HEAD + body)
    return buffer.getvalue()


def _paragraph(text):
    return f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>"


def docx_lines(spec):
    return [spec["title"], *spec["paragraphs"], *(cell for row in spec.get("table", ()) for cell in row)]


def docx_bytes(spec):
    body = _paragraph(spec["title"]) + "".join(_paragraph(text) for text in spec["paragraphs"])
    if spec.get("table"):
        body += "<w:tbl>" + "".join(
            "<w:tr>" + "".join(f"<w:tc>{_paragraph(cell)}</w:tc>" for cell in row) + "</w:tr>"
            for row in spec["table"]
        ) + "</w:tbl>"
    return _package({
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Default Extension="rels" ContentType="{RELS_TYPE}"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument'
            '.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{PKG_RELS}"><Relationship Id="rId1" Type="{R_NS}/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body></w:document>',
    })


def pptx_lines(spec):
    return [line for slide in spec["slides"] for line in slide]


def pptx_bytes(spec):
    slides = spec["slides"]
    ids = "".join(f'<p:sldId id="{256 + index}" r:id="rId{index}"/>' for index in range(1, len(slides) + 1))
    rels = "".join(
        f'<Relationship Id="rId{index}" Type="{R_NS}/slide" Target="slides/slide{index}.xml"/>'
        for index in range(1, len(slides) + 1)
    )
    overrides = "".join(
        f'<Override PartName="/ppt/slides/slide{index}.xml" ContentType="application/vnd.openxmlformats-officedocument'
        '.presentationml.slide+xml"/>'
        for index in range(1, len(slides) + 1)
    )
    parts = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Default Extension="rels" ContentType="{RELS_TYPE}"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument'
            f'.presentationml.presentation.main+xml"/>{overrides}</Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{PKG_RELS}"><Relationship Id="rId1" Type="{R_NS}/officeDocument" '
            'Target="ppt/presentation.xml"/></Relationships>'
        ),
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{P_NS}" xmlns:r="{R_NS}"><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{PKG_RELS}">{rels}</Relationships>',
    }
    for index, slide in enumerate(slides, 1):
        paragraphs = "".join(f"<a:p><a:r><a:t>{escape(line)}</a:t></a:r></a:p>" for line in slide)
        parts[f"ppt/slides/slide{index}.xml"] = (
            f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree><p:sp><p:txBody>{paragraphs}'
            "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
        )
    return _package(parts)


def page_lines(name):
    soup = BeautifulSoup((PAGES / name).read_text(encoding="utf-8"), "html.parser")
    return [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
