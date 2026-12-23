"""Reads what is in an Excel workbook, on this machine."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
import io
import re
from typing import TypedDict
import zipfile

from app.services.documents import OOXML_ERRORS, AttachmentError, ooxml_target, refuse_locked, xml_parser

# Goes into every request of the conversation, beside everything else a 128k window has to hold.
MAX_TEXT_BYTES = 200_000
MAX_XML_BYTES = 64 * 1024 * 1024
MAX_COLUMNS = 16_384
_DAY = 24 * 60 * 60
_LAST_DAY = 2_958_466
_BUILT_IN_DATES = frozenset({*range(14, 23), *range(27, 37), 45, 47, *range(50, 59)})
_BUILT_IN_DURATION = 46

_NOT_A_CODE = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')
_CONTROL = re.compile(r"_x00[01][0-9A-Fa-f]_")

_Attributes = dict[str, str]


class _Enough(Exception):
    """A part is left before its end."""


class Cut(TypedDict):
    """A sheet not read to its end, and the last row that was."""

    sheet: str
    row: int


@dataclass(frozen=True, slots=True)
class Workbook:
    text: str
    cut: list[Cut]


@dataclass(slots=True)
class _Sheet:
    heading: str
    name: str
    rows: list[tuple[int, str]]
    whole: bool = True
    pictured: bool = False

    @property
    def size(self) -> int:
        return sum(len(line.encode()) + 1 for _, line in self.rows)

    def keep(self, room: int) -> int:
        """Drop the rows past this many bytes; returns what is left of them."""
        for index, (_, line) in enumerate(self.rows):
            size = len(line.encode()) + 1
            if size > room:
                del self.rows[index:]
                self.whole = False
                break
            room -= size
        return room

    @property
    def last_row(self) -> int:
        return self.rows[-1][0] if self.rows else 0

    @property
    def text(self) -> str:
        lines = [f"[工作表「{self.name}」{self.heading}]"]
        previous = None
        for number, line in self.rows:
            if previous is not None and number > previous + 1:
                lines.append("")
            lines.append(line)
            previous = number
        if not self.whole:
            lines.append(f"[「{self.name}」太长，只读到第 {self.last_row} 行，后面的没有读]" if self.rows
                         else f"[「{self.name}」太长，没有读]")
        elif self.pictured:
            lines.append(f"[「{self.name}」里还有图表或图片，看不到]")
        return "\n".join(lines)


@lru_cache(maxsize=1024)
def _local(name: str) -> str:
    return name.rpartition(" ")[2]


def _ignore(*_args: object) -> None:
    pass


class _Archive:
    """The parts of one workbook, each read piece by piece and never past its share."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._names = {name.replace("\\", "/").lower(): name for name in archive.namelist()}
        self.left = MAX_XML_BYTES

    def __contains__(self, part: str) -> bool:
        return part.lower() in self._names

    def read(self, part: str, share: int, *, start: Callable[[str, _Attributes], None],
             end: Callable[[str], None] = _ignore, text: Callable[[str], None] = _ignore) -> bool:
        """Whether the part was read to its end."""
        parser = xml_parser()
        parser.buffer_text = True
        parser.StartElementHandler = lambda name, attributes: start(_local(name), attributes)
        parser.EndElementHandler = lambda name: end(_local(name))
        parser.CharacterDataHandler = text
        try:
            with self._archive.open(self._names[part.lower()]) as stream:
                while chunk := stream.read(65536):
                    share -= len(chunk)
                    self.left -= len(chunk)
                    if share < 0 or self.left < 0:
                        return False
                    parser.Parse(chunk, False)
                parser.Parse(b"", True)
        except _Enough:
            return False
        return True

    def targets(self, part: str) -> dict[str, tuple[str, str]]:
        """What a part points to: id -> (last word of the type, name of the part)."""
        folder, _, name = part.rpartition("/")
        found: dict[str, tuple[str, str]] = {}

        def start(tag: str, attributes: _Attributes) -> None:
            if tag == "Relationship" and attributes.get("TargetMode", "").lower() != "external":
                target = ooxml_target(folder, attributes.get("Target", ""))
                if target and target in self:
                    found[attributes.get("Id", "")] = attributes.get("Type", "").rpartition("/")[2], target

        listing = f"{folder}/_rels/{name}.rels".lstrip("/")
        if listing in self:
            self.read(listing, self.left, start=start)
        return found


def _format_kind(code: str) -> str | None:
    if re.search(r"\[[hms]+\]", code, re.IGNORECASE):
        return "duration"
    return "date" if re.search("[ymdhs]", _NOT_A_CODE.sub("", code), re.IGNORECASE) else None


def _read_styles(archive: _Archive, part: str) -> list[str | None]:
    """For each cell style, whether its number is a date, a duration or just a number."""
    codes: dict[int, str | None] = {number: "date" for number in _BUILT_IN_DATES}
    codes[_BUILT_IN_DURATION] = "duration"
    styles: list[str | None] = []
    section = ""

    def start(tag: str, attributes: _Attributes) -> None:
        nonlocal section
        if tag in {"numFmts", "cellXfs"}:
            section = tag
        elif tag == "numFmt" and section == "numFmts":
            codes[int(attributes["numFmtId"])] = _format_kind(attributes.get("formatCode", ""))
        elif tag == "xf" and section == "cellXfs":
            styles.append(codes.get(int(attributes.get("numFmtId", 0))))

    def end(tag: str) -> None:
        nonlocal section
        if tag == section:
            section = ""

    archive.read(part, archive.left // 4, start=start, end=end)
    return styles


def _read_strings(archive: _Archive, part: str) -> tuple[list[str], bool]:
    """The texts the cells point to, and whether that is all of them."""
    strings: list[str] = []
    pieces: list[str] = []
    writing = phonetic = False

    def start(tag: str, _attributes: _Attributes) -> None:
        nonlocal writing, phonetic
        if tag == "si":
            pieces.clear()
        elif tag == "rPh":
            phonetic = True
        writing = tag == "t" and not phonetic

    def end(tag: str) -> None:
        nonlocal writing, phonetic
        writing = False
        if tag == "si":
            strings.append("".join(pieces))
        elif tag == "rPh":
            phonetic = False

    whole = archive.read(
        part, archive.left // 2, start=start, end=end, text=lambda text: pieces.append(text) if writing else None,
    )
    return strings, whole


@dataclass(frozen=True, slots=True)
class _Book:
    strings: list[str]
    all_strings: bool
    styles: list[str | None]
    epoch: datetime

    def shown(self, kind: str, style: int, value: str, formula: str) -> str:
        """A cell the way the workbook shows it, near enough."""
        if not value:
            return f"={formula}" if formula else ""
        if kind == "s":
            if int(value) >= len(self.strings):
                if self.all_strings:
                    return ""
                raise _Enough
            value = self.strings[int(value)]
        elif kind == "b":
            return "FALSE" if value == "0" else "TRUE"
        elif kind == "n":
            return self._number(value, self.styles[style] if style < len(self.styles) else None)
        return re.sub(r"\s*[\r\n\t]\s*", " ", _CONTROL.sub("\n", value)).strip()

    def _number(self, value: str, shown_as: str | None) -> str:
        number = float(value)
        if shown_as and 0 <= number < _LAST_DAY:
            seconds = round(number * _DAY)
            if shown_as == "duration":
                return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
            moment = self.epoch + timedelta(seconds=seconds)
            if number < 60 and self.epoch.year == 1899:
                # Day 60 is a 29 February 1900 that never was.
                moment += timedelta(days=1)
            time = moment.time().isoformat("seconds" if moment.second else "minutes")
            if number < 1:
                return time
            return moment.date().isoformat() if seconds % _DAY == 0 else f"{moment.date().isoformat()} {time}"
        # Excel keeps 15 digits; the rest of a stored number is rounding.
        return value if value.lstrip("-").isdigit() else format(number, ".15g")


def _column(reference: str) -> int:
    column = 0
    for letter in reference.rstrip("0123456789"):
        column = column * 26 + ord(letter.upper()) - 64
    return column


def _read_sheet(archive: _Archive, part: str, share: int, book: _Book, sheet: _Sheet) -> None:
    cells: list[str] = []
    row = column = style = size = 0
    kind = ""
    value: list[str] = []
    formula: list[str] = []
    into: list[str] | None = None
    phonetic = False

    def start(tag: str, attributes: _Attributes) -> None:
        nonlocal row, column, style, kind, into, phonetic
        if tag == "c":
            column = _column(attributes["r"]) if "r" in attributes else column + 1
            if not 0 < column <= MAX_COLUMNS:
                raise ValueError("cell outside the sheet")
            kind, style = attributes.get("t", "n"), int(attributes.get("s", 0))
            value.clear()
            formula.clear()
        elif tag == "v" or (tag == "t" and not phonetic):
            into = value
        elif tag == "f":
            into = formula
        elif tag == "row":
            row = int(attributes.get("r", row + 1))
            column = 0
            cells.clear()
        elif tag == "rPh":
            phonetic = True
        elif tag == "drawing":
            sheet.pictured = True

    def end(tag: str) -> None:
        nonlocal size, into, phonetic
        into = None
        if tag == "c":
            shown = book.shown(kind, style, "".join(value), "".join(formula))
            if shown:
                cells.extend([""] * (column - 1 - len(cells)))
                cells.append(shown)
                size += len(shown)
                if size > MAX_TEXT_BYTES:
                    raise _Enough
        elif tag == "row" and cells:
            line = "\t".join(cells)
            sheet.rows.append((row, line))
            size += len(cells)
        elif tag == "rPh":
            phonetic = False

    sheet.whole = archive.read(
        part, share, start=start, end=end, text=lambda text: into.append(text) if into is not None else None,
    )


def _read(archive: _Archive) -> Workbook:
    documents = [target for kind, target in archive.targets("").values() if kind == "officeDocument"]
    main = documents[0] if documents else "xl/workbook.xml"
    listed: list[tuple[str, str, str]] = []
    epoch = datetime(1899, 12, 30)

    def start(tag: str, attributes: _Attributes) -> None:
        nonlocal epoch
        if tag == "sheet":
            target = next((item for name, item in attributes.items() if name.endswith("/relationships id")), "")
            listed.append((attributes.get("name", ""), attributes.get("state", ""), target))
        elif tag == "workbookPr" and attributes.get("date1904") in {"1", "true"}:
            epoch = datetime(1904, 1, 1)

    archive.read(main, archive.left, start=start)
    if not listed:
        raise ValueError("a workbook without sheets")
    targets = archive.targets(main)
    parts = {kind: target for kind, target in targets.values()}
    strings, all_strings = _read_strings(archive, parts["sharedStrings"]) if "sharedStrings" in parts else ([], True)
    book = _Book(
        strings=strings,
        all_strings=all_strings,
        styles=_read_styles(archive, parts["styles"]) if "styles" in parts else [],
        epoch=epoch,
    )
    sheets: list[_Sheet] = []
    for index, (name, state, target) in enumerate(listed):
        kind, part = targets[target]
        sheet = _Sheet("" if state in {"", "visible"} else "，是隐藏的", name, [])
        if kind == "worksheet":
            _read_sheet(archive, part, archive.left // (len(listed) - index), book, sheet)
            if sheet.whole and not sheet.rows and not sheet.pictured:
                sheet.heading += "，空的"
        else:
            sheet.pictured = True
        sheets.append(sheet)

    room = MAX_TEXT_BYTES
    for place, sheet in enumerate(sorted(sheets, key=lambda item: item.size)):
        share = room // (len(sheets) - place)
        room -= share - sheet.keep(share)
    if not any(sheet.rows or not sheet.whole for sheet in sheets):
        raise AttachmentError(422, "attachment_no_text", "表格里没有文字。")
    return Workbook(
        text="\n\n".join(sheet.text for sheet in sheets),
        cut=[Cut(sheet=sheet.name, row=sheet.last_row) for sheet in sheets if not sheet.whole],
    )


def read_workbook(data: bytes) -> Workbook:
    refuse_locked(data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read(_Archive(archive))
    except AttachmentError:
        raise
    except OOXML_ERRORS as exc:
        raise AttachmentError(422, "invalid_attachment_content", "不是有效的 Excel（.xlsx）文件。") from exc
