"""Writes src/workstation/sectionLines.ts: each system page's name as one line that leaves the ground, goes up round every
letter and comes back down to it. Run it again when a name in NAMES changes.

    pip install fonttools brotli uharfbuzz skia-pathops
    python scripts/gen-section-lines.py
"""

import io
import math
from pathlib import Path

import pathops
import uharfbuzz as hb
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

DESKTOP = Path(__file__).resolve().parent.parent
FONT = DESKTOP / "node_modules/@fontsource/eb-garamond/files/eb-garamond-latin-500-normal.woff2"
OUT = DESKTOP / "src/workstation/sectionLines.ts"
NAMES = {
    "worldline": "WORLDLINE",
    "connections": "CONNECT",
    "sound": "SOUND",
    "character": "CHARACTER",
    "data": "DATA",
    "usage": "USAGE",
    "about": "ABOUT",
}
# On top of the font's own kerning, which is made for text: at this size, and with the feet fading, the open sides of R, L, A
# and T leave holes and the round letters crowd. In 1/1000 em, set by the white between the letters and then by eye.
SPACING = {
    "AB": -40, "AC": 5, "AG": 5, "AR": -45, "AT": -50, "BO": 30, "CH": -30, "CO": -30, "CT": -35, "DA": 5,
    "DL": 20, "GE": -10, "HA": -60, "IN": 10, "LD": -75, "LI": -65, "ND": 15, "NE": 15, "NN": 15, "ON": 20,
    "OR": 20, "OU": 30, "RA": -120, "RL": -85, "SA": -30, "SO": 20, "TA": -55, "TE": 15, "UN": 15,
    "US": 15, "UT": -5, "WO": 20,
}
# In 1/1000 em, y down from the baseline. The ground lies a little above the baseline: the serifs are hollow underneath, and
# on the baseline itself each would leave a sliver.
GROUND = -13
LEAD = 200  # of ground before and after the word, cut off again at the end
SLIVER = 14  # a counter lower than this is a leftover, not a counter


def shape(font_bytes, glyphs, order, scale, text):
    """The word's letters as one area, spaced, and how wide it is."""
    font = hb.Font(hb.Face(font_bytes))
    font.scale = (1000, 1000)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf, {"kern": True, "liga": False})
    area, x = pathops.Path(), 0
    for i, (info, pos) in enumerate(zip(buf.glyph_infos, buf.glyph_positions)):
        letter = pathops.Path()
        glyphs[order[info.codepoint]].draw(TransformPen(letter.getPen(glyphSet=glyphs), (scale, 0, 0, -scale, x + pos.x_offset, 0)))
        area = pathops.op(area, letter, pathops.PathOp.UNION)
        x += pos.x_advance + SPACING.get(text[i : i + 2], 0)
    return area, x


def rectangle(left, top, right, bottom):
    path = pathops.Path()
    pen = path.getPen()
    pen.moveTo((left, top))
    for corner in ((right, top), (right, bottom), (left, bottom)):
        pen.lineTo(corner)
    pen.closePath()
    return path


def strokes(contour):
    """A contour as (from, kind, points) with its closing line, if it has one."""
    out, here, start = [], None, None
    for kind, points in contour:
        if kind == "moveTo":
            here = start = points[0]
        elif kind == "closePath":
            if here != start:
                out.append((here, "lineTo", (start,)))
        else:
            out.append((here, kind, points))
            here = points[-1]
    return out


def backwards(line):
    return [(points[-1], kind, (*reversed(points[:-1]), start)) for start, kind, points in reversed(line)]


def begin_at(line, index):
    return line[index:] + line[:index]


def same(a, b):
    return abs(a[0] - b[0]) < 1 and abs(a[1] - b[1]) < 1


def quads(start, points):
    """TrueType leaves out the on-curve points that lie halfway between two controls."""
    here = start
    for a, b in zip(points[:-2], points[1:-1]):
        middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        yield here, a, middle
        here = middle
    yield here, points[-2], points[-1]


def write(points):
    return " ".join(f"{round(x)} {round(y)}" for x, y in points)


def drawn(line):
    out = []
    for start, kind, points in line:
        if kind == "lineTo":
            out.append("L" + write(points))
        elif kind == "curveTo":
            out.append("C" + write(points))
        else:
            out.extend("Q" + write(q[1:]) for q in quads(start, points))
    return "".join(out)


def places(line):
    """The line as (x, y, how far along it)."""
    out = [(*line[0][0], 0.0)]
    for start, kind, points in line:
        curves = [(start, *points)] if kind != "qCurveTo" else quads(start, points)
        for curve in curves:
            for step in range(1, 13):
                t, at = step / 12, list(curve)
                while len(at) > 1:
                    at = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]) for a, b in zip(at, at[1:])]
                out.append((*at[0], out[-1][2] + math.dist(at[0], out[-1][:2])))
    return out


def lines(area, width):
    left, right = (-LEAD, GROUND), (width + LEAD, GROUND)
    whole = pathops.op(area, rectangle(-LEAD, GROUND, width + LEAD, 300), pathops.PathOp.UNION)
    outer, holes = None, []
    for contour in whole.contours:
        line = strokes(contour.segments)
        ys = [y for _, _, points in line for _, y in points]
        if max(ys) > 250:
            outer = line
        elif max(ys) - min(ys) > SLIVER:
            holes.append(line)
    outer = begin_at(outer, next(i for i, s in enumerate(outer) if same(s[0], left)))
    if same(outer[0][2][-1], (-LEAD, 300)):
        outer = backwards(outer)
        outer = begin_at(outer, next(i for i, s in enumerate(outer) if same(s[0], left)))
    outer = outer[: next(i for i, s in enumerate(outer) if same(s[2][-1], right)) + 1]
    way = places(outer)
    counters = []
    for hole in holes:
        hole = begin_at(hole, min(range(len(hole)), key=lambda i: hole[i][0][0]))
        x = min(p[0] for p in places(hole))
        at = next(far for px, py, far in way if px >= x and py < -40)
        counters.append((round(at - LEAD), round(places(hole)[-1][2]), f"M{write([hole[0][0]])}{drawn(hole)}Z"))
    # the ground before the first letter and after the last is the page's own line
    return round(way[-1][2] - 2 * LEAD), "M" + drawn(outer[:-1])[1:], counters


def main():
    font = TTFont(FONT)
    font.flavor = None
    raw = io.BytesIO()
    font.save(raw)
    glyphs, order, scale = font.getGlyphSet(), font.getGlyphOrder(), 1000 / font["head"].unitsPerEm
    out = [
        "import type { MenuSection } from './SystemMenu';",
        "",
        "/** Written by scripts/gen-section-lines.py from EB Garamond 500 (OFL, the bundled @fontsource file). In 1/1000 em, y down",
        " *  from the baseline; the ground lies at GROUND. `line` runs from the first letter's foot to the last one's, `w` is the",
        " *  word's width, and `len` how long the line is from x = 0 to `w`. `holes` are the counters, each with how far along the",
        " *  line the pen is when it comes to it. */",
        f"export const GROUND = {GROUND};",
        "",
        "export interface SectionLine { w: number; len: number; line: string; holes: { at: number; len: number; d: string }[] }",
        "",
        "export const LINES: Record<MenuSection, SectionLine> = {",
    ]
    for key, text in NAMES.items():
        area, width = shape(raw.getvalue(), glyphs, order, scale, text)
        length, line, holes = lines(area, width)
        out += [f"  // {text}", f"  {key}: {{", f"    w: {round(width)}, len: {length},", f"    line: '{line}',", "    holes: ["]
        out += [f"      {{ at: {at}, len: {long}, d: '{d}' }}," for at, long, d in holes]
        out += ["    ],", "  },"]
    OUT.write_text("\n".join([*out, "};", ""]), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
