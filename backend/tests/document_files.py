"""Small PDF and PowerPoint files made on the spot."""

from __future__ import annotations

from dataclasses import dataclass
import io
from xml.sax.saxutils import escape
import zipfile

from PIL import Image

PDF_MIME = "application/pdf"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@dataclass(frozen=True)
class Page:
    text: str = ""
    scan: bool = False
    chart: bool = False


def _stream(content: bytes, entries: str = "") -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (entries.encode(), len(content), content)


def pdf_bytes(*pages: str | Page, encrypted: bool = False) -> bytes:
    photo = io.BytesIO()
    Image.new("RGB", (60, 80), (180, 170, 150)).save(photo, format="JPEG")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count %d /Kids [%s] >>" % (
            len(pages), b" ".join(b"%d 0 R" % (5 + 2 * index) for index in range(len(pages))),
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(photo.getvalue(), "/Type /XObject /Subtype /Image /Width 60 /Height 80"
                                  " /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"),
    ]
    for index, page in enumerate(pages):
        page = page if isinstance(page, Page) else Page(page)
        drawn = ["q 300 0 0 400 0 0 cm /Photo Do Q"] if page.scan else []
        if page.chart:
            drawn.append("20 20 m 120 160 l 220 60 l S")
        for row, line in enumerate(page.text.splitlines()):
            drawn.append(f"BT /F1 12 Tf 20 {360 - 16 * row} Td ({line}) Tj ET")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents %d 0 R"
            b" /Resources << /Font << /F1 3 0 R >> /XObject << /Photo 4 0 R >> >> >>" % (6 + 2 * index)
        )
        objects.append(_stream("\n".join(drawn).encode("latin-1")))
    trailer = b"/Root 1 0 R"
    if encrypted:
        objects.append(b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <%s> /U <%s> >>" % (b"11" * 32, b"22" * 32))
        trailer += b" /Encrypt %d 0 R /ID [<00> <00>]" % len(objects)
    out = io.BytesIO(b"%PDF-1.7\n")
    out.seek(0, io.SEEK_END)
    offsets = []
    for number, content in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, content))
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d %s >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer, start))
    return out.getvalue()


def slide_lines(text: str) -> str:
    return "".join(f"<a:p><a:r><a:t>{escape(line)}</a:t></a:r></a:p>" for line in text.splitlines())


def pptx_bytes(*slides: str) -> bytes:
    """Each slide is the XML of its shapes; `slide_lines` makes one from plain text."""
    office = "http://schemas.openxmlformats.org"
    drawing = f'xmlns:a="{office}/drawingml/2006/main" xmlns:p="{office}/presentationml/2006/main"'
    relationships = f"{office}/officeDocument/2006/relationships"
    listed = "".join(f'<p:sldId id="{256 + index}" r:id="rId{index}"/>' for index in range(len(slides)))
    targets = "".join(
        f'<Relationship Id="rId{index}" Type="{relationships}/slide" Target="slides/slide{index}.xml"/>'
        for index in range(len(slides))
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ppt/presentation.xml", f'<p:presentation {drawing} xmlns:r="{relationships}">'
                                                 f"<p:sldIdLst>{listed}</p:sldIdLst></p:presentation>")
        archive.writestr("ppt/_rels/presentation.xml.rels",
                         f'<Relationships xmlns="{office}/package/2006/relationships">{targets}</Relationships>')
        for index, shapes in enumerate(slides):
            archive.writestr(f"ppt/slides/slide{index}.xml",
                             f"<p:sld {drawing}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>")
    return buffer.getvalue()
