"""Japanese spoken numeral, unit, currency, and comparison-direction parsing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
import unicodedata

_KANJI_DIGITS = {
    "〇": 0, "零": 0,
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}
_SMALL_UNITS = {"十": 10, "百": 100, "千": 1000}
_LARGE_UNITS = {"万": 10_000, "億": 100_000_000, "兆": 1_000_000_000_000}
_ALL_KANJI_NUM = frozenset((*_KANJI_DIGITS, *_SMALL_UNITS, *_LARGE_UNITS))

_UNIT_CANONICAL = {
    "元": ("CNY", "currency"),
    "人民元": ("CNY", "currency"),
    "块": ("CNY", "currency"),
    "块钱": ("CNY", "currency"),
    "¥": ("CNY", "currency"),
    "￥": ("CNY", "currency"),
    "CNY": ("CNY", "currency"),
    "RMB": ("CNY", "currency"),
    "円": ("JPY", "currency"),
    "JPY": ("JPY", "currency"),
    "ドル": ("USD", "currency"),
    "美元": ("USD", "currency"),
    "USD": ("USD", "currency"),
    "$": ("USD", "currency"),
    "ミリ秒": ("ms", "duration"),
    "毫秒": ("ms", "duration"),
    "ms": ("ms", "duration"),
    "秒": ("sec", "duration"),
    "秒間": ("sec", "duration"),
    "s": ("sec", "duration"),
    "分": ("min", "duration"),
    "分間": ("min", "duration"),
    "分钟": ("min", "duration"),
    "min": ("min", "duration"),
    "時間": ("hour", "duration"),
    "小时": ("hour", "duration"),
    "h": ("hour", "duration"),
    "時": ("clock_hour", "clock"),
    "時半": ("clock_half_hour", "clock"),
    "日": ("day", "duration"),
    "日間": ("day", "duration"),
    "天": ("day", "duration"),
    "工作日": ("workday", "duration"),
    "営業日": ("workday", "duration"),
    "週": ("week", "duration"),
    "週間": ("week", "duration"),
    "周": ("week", "duration"),
    "か月": ("month", "duration"),
    "ヶ月": ("month", "duration"),
    "カ月": ("month", "duration"),
    "个月": ("month", "duration"),
    "年": ("year", "duration"),
    "度": ("C", "temp"),
    "℃": ("C", "temp"),
    "°C": ("C", "temp"),
    "インチ": ("inch", "length"),
    "寸": ("inch", "length"),
    "英寸": ("inch", "length"),
    "ヘルツ": ("Hz", "freq"),
    "Hz": ("Hz", "freq"),
    "ワット": ("W", "power"),
    "W": ("W", "power"),
    "K": ("K", "res"),
    "％": ("pct", "ratio"),
    "%": ("pct", "ratio"),
    "パーセント": ("pct", "ratio"),
    "個": ("count", "count"),
    "个": ("count", "count"),
    "件": ("count", "count"),
    "台": ("count", "count"),
    "本": ("count", "count"),
    "組": ("count", "count"),
    "组": ("count", "count"),
    "回": ("count", "count"),
    "次": ("count", "count"),
    "枚": ("count", "count"),
    "份": ("count", "count"),
    "つ": ("count", "count"),
}

_UNIT_TOKENS = sorted(_UNIT_CANONICAL, key=len, reverse=True)
_UNIT_PATTERN = "|".join(re.escape(tok) for tok in _UNIT_TOKENS)

_KANJI_CORE = r"[〇零一二三四五六七八九十百千万億兆]+"
_ARABIC_CORE = r"[0-9０-９]+(?:[,，][0-9０-９]{3})*(?:[.．][0-9０-９]+)?"
_SIGN_PREFIX = r"(?:プラスマイナス|±|プラス|マイナス|[+\-])?"
_NUM_EXPR = (
    rf"(?:{_KANJI_CORE}分の{_KANJI_CORE}"
    rf"|{_KANJI_CORE}(?:[点・]{_KANJI_CORE})?"
    rf"|{_ARABIC_CORE}"
    rf"|ゼロ)"
)

QUANTITY_RE = re.compile(
    rf"(?P<sign>{_SIGN_PREFIX})(?P<num>{_NUM_EXPR})(?P<space>\s?)(?P<unit>{_UNIT_PATTERN})"
)
CLOCK_COLON_RE = re.compile(r"(?<![0-9:])(?P<h>[0-2]?\d):(?P<m>[0-5]\d)(?![0-9:])")
ZH_PM_CLOCK_RE = re.compile(r"(?P<period>晚上|傍晚|下午|午後|夕方|夜|晩)の?(?P<num>[一二三四五六七八九十0-9０-９]{1,2})(?P<unit>点半|点|時半|時)")
ZH_AM_CLOCK_RE = re.compile(r"(?P<period>上午|早上|清晨|午前|朝)の?(?P<num>[一二三四五六七八九十0-9０-９]{1,2})(?P<unit>点半|点|時半|時)")
ARABIC_NUM_RE = re.compile(r"[+\-]?\d+(?:,\d{3})*(?:\.\d+)?")

_IDIOMATIC_SPANS = frozenset({
    "一度", "一回", "一言", "一瞬", "一番", "一つ", "二つ", "三つ",
    "半分", "十分", "一時", "一日", "一天", "二年", "三年", "数年",
    "一分の一",
})
_IDIOMATIC_COMPOUND_PREFIXES = (
    "二度手間", "二度目", "二度と", "一本道", "一本化", "一本筋", "一本気",
    "一回目", "一番目", "一番上", "一番下", "一番安", "一番高", "一番大", "一番小",
    "十分に", "十分な", "十分だ", "十分で", "一時的", "一日中", "一件落着",
)
_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;，,\n]+")
_CLAUSE_ENTITY_GROUPS = (
    (("A組", "Ａ組", "A组"), "group_a"),
    (("B組", "Ｂ組", "B组"), "group_b"),
    (("C組", "Ｃ組", "C组"), "group_c"),
    (("方案甲", "甲案", "甲款", "プランA", "A案"), "opt_jia"),
    (("方案乙", "乙案", "乙款", "プランB", "B案"), "opt_yi"),
    (("方案丙", "丙案", "丙款", "プランC", "C案"), "opt_bing"),
)
_ITEM_ENTITY_RE = re.compile(r"(?:项目|項目|方案|プラン|选项|組|组)\s*([0-9０-９A-Za-z]+)")


def extract_clause_entities(text: str) -> frozenset[str]:
    norm = unicodedata.normalize("NFKC", text or "")
    found: set[str] = set()
    for variants, canonical in _CLAUSE_ENTITY_GROUPS:
        if any(v in text or unicodedata.normalize("NFKC", v) in norm for v in variants):
            found.add(canonical)
    for match in _ITEM_ENTITY_RE.finditer(norm):
        tag = match.group(1).casefold()
        if tag.isdigit():
            found.add(f"item_{tag}")
    return frozenset(found)


@dataclass(frozen=True)
class SpokenQuantity:
    value: Decimal
    unit: str
    kind: str
    raw_unit: str
    raw: str
    start: int
    end: int
    is_kanji: bool
    idiomatic: bool = False


@dataclass(frozen=True)
class SourceQuantity:
    source: str
    start: int
    end: int
    raw: str
    value: Decimal
    unit: str
    kind: str
    raw_unit: str
    allow_rounding: bool = False
    clause_entities: frozenset[str] = frozenset()


def canonical_unit(raw: str | None) -> tuple[str, str]:
    if not raw:
        return "", ""
    cleaned = unicodedata.normalize("NFKC", raw).strip()
    if cleaned in _UNIT_CANONICAL:
        return _UNIT_CANONICAL[cleaned]
    if raw.strip() in _UNIT_CANONICAL:
        return _UNIT_CANONICAL[raw.strip()]
    return cleaned, "other"


def _parse_kanji_int(text: str) -> int | None:
    if not text or any(ch not in _ALL_KANJI_NUM for ch in text):
        return None
    if all(ch in _KANJI_DIGITS for ch in text):
        return int("".join(str(_KANJI_DIGITS[ch]) for ch in text))
    total = 0
    section = 0
    current = 0
    has_digit = False
    for ch in text:
        if ch in _KANJI_DIGITS:
            current = current * 10 + _KANJI_DIGITS[ch] if has_digit else _KANJI_DIGITS[ch]
            has_digit = True
        elif ch in _SMALL_UNITS:
            unit_val = _SMALL_UNITS[ch]
            section += (current if has_digit else 1) * unit_val
            current = 0
            has_digit = False
        elif ch in _LARGE_UNITS:
            unit_val = _LARGE_UNITS[ch]
            section += current if has_digit else 0
            total += (section if section else 1) * unit_val
            section = 0
            current = 0
            has_digit = False
        else:
            return None
    return total + section + (current if has_digit else 0)


def parse_japanese_number(text: str) -> Decimal | None:
    """Parse Japanese kanji numerals, decimals, fractions, or Arabic digits into Decimal."""
    if not text:
        return None
    raw = text.strip()
    sign = Decimal(1)
    for prefix, mult in (
        ("プラスマイナス", Decimal(1)),
        ("±", Decimal(1)),
        ("プラス", Decimal(1)),
        ("マイナス", Decimal(-1)),
        ("+", Decimal(1)),
        ("-", Decimal(-1)),
    ):
        if raw.startswith(prefix):
            sign = mult
            raw = raw[len(prefix):].strip()
            break
    if not raw:
        return None
    if raw == "ゼロ":
        return Decimal(0)
    if "分の" in raw:
        denom_s, _, numer_s = raw.partition("分の")
        denom = parse_japanese_number(denom_s)
        numer = parse_japanese_number(numer_s)
        if denom is None or numer is None or denom == 0:
            return None
        return sign * (numer / denom)
    norm = unicodedata.normalize("NFKC", raw).replace(",", "").replace("，", "")
    try:
        return sign * Decimal(norm)
    except InvalidOperation:
        pass
    for sep in ("点", "・"):
        if sep in raw:
            left, _, right = raw.partition(sep)
            int_part = _parse_kanji_int(left)
            if int_part is None or not right or any(ch not in _KANJI_DIGITS for ch in right):
                return None
            frac_digits = "".join(str(_KANJI_DIGITS[ch]) for ch in right)
            return sign * Decimal(f"{int_part}.{frac_digits}")
    parsed_int = _parse_kanji_int(raw)
    return sign * Decimal(parsed_int) if parsed_int is not None else None


def extract_quantities(text: str) -> list[SpokenQuantity]:
    """Extract spoken/written numeric quantities with units or currencies."""
    items: list[SpokenQuantity] = []
    if not text:
        return items
    for match in CLOCK_COLON_RE.finditer(text):
        hours = int(match.group("h"))
        minutes = int(match.group("m"))
        if hours <= 24:
            items.append(SpokenQuantity(
                value=Decimal(hours * 60 + minutes),
                unit="clock_min",
                kind="clock",
                raw_unit=":",
                raw=match.group(0),
                start=match.start(),
                end=match.end(),
                is_kanji=False,
            ))
    for pattern, pm in ((ZH_PM_CLOCK_RE, True), (ZH_AM_CLOCK_RE, False)):
        for match in pattern.finditer(text):
            hour_val = parse_japanese_number(match.group("num"))
            if hour_val is None or hour_val < 0 or hour_val > 24:
                continue
            hours_adj = hour_val + Decimal(12) if (pm and Decimal(1) <= hour_val <= Decimal(11)) else hour_val
            extra = Decimal(30) if match.group("unit").endswith("半") else Decimal(0)
            items.append(SpokenQuantity(
                value=hours_adj * Decimal(60) + extra,
                unit="clock_min",
                kind="clock",
                raw_unit=match.group("unit"),
                raw=match.group(0),
                start=match.start(),
                end=match.end(),
                is_kanji=any(ch in _ALL_KANJI_NUM for ch in match.group("num")),
            ))
    for match in QUANTITY_RE.finditer(text):
        raw_unit = match.group("unit")
        if raw_unit in {"s", "h", "W", "K"} and match.end() < len(text) and text[match.end()].isascii() and text[match.end()].isalpha():
            continue
        if raw_unit in {"s", "h", "W"} and match.start() > 0 and text[match.start() - 1].isascii() and text[match.start() - 1].isalpha():
            continue
        num_str = match.group("sign") + match.group("num")
        value = parse_japanese_number(num_str)
        if value is None:
            continue
        unit_canon, kind = canonical_unit(raw_unit)
        if unit_canon == "clock_hour":
            value = value * Decimal(60)
            unit_canon = "clock_min"
        elif unit_canon == "clock_half_hour":
            value = value * Decimal(60) + Decimal(30)
            unit_canon = "clock_min"
        raw_span = match.group(0)
        is_kanji = any(ch in _ALL_KANJI_NUM for ch in match.group("num")) or match.group("num") == "ゼロ"
        tail_from_start = text[match.start() :]
        idiomatic = (
            (raw_span in _IDIOMATIC_SPANS and raw_span != "一分の一")
            or any(tail_from_start.startswith(prefix) for prefix in _IDIOMATIC_COMPOUND_PREFIXES)
        )
        items.append(SpokenQuantity(
            value=value,
            unit=unit_canon,
            kind=kind,
            raw_unit=raw_unit,
            raw=raw_span,
            start=match.start(),
            end=match.end(),
            is_kanji=is_kanji,
            idiomatic=idiomatic,
        ))
    items.sort(key=lambda item: (item.start, -item.end))
    deduped: list[SpokenQuantity] = []
    for item in items:
        if deduped and item.start < deduped[-1].end:
            continue
        deduped.append(item)
    return deduped


def extract_numbers_from_text(text: str) -> list[Decimal]:
    """Extract all Arabic and kanji numeric values appearing in a short source/cell snippet."""
    found: list[Decimal] = []
    if not text:
        return found
    norm = unicodedata.normalize("NFKC", text)
    for match in ARABIC_NUM_RE.finditer(norm):
        try:
            found.append(Decimal(match.group(0).replace(",", "")))
        except InvalidOperation:
            continue
    for qty in extract_quantities(text):
        found.append(qty.value)
        if qty.unit == "clock_min":
            found.append(qty.value / Decimal(60))
    for match in re.finditer(_KANJI_CORE, text):
        val = parse_japanese_number(match.group(0))
        if val is not None:
            found.append(val)
    return found


def _clause_bounds(text: str) -> list[tuple[int, int, frozenset[str]]]:
    spans: list[tuple[int, int, frozenset[str]]] = []
    pos = 0
    for match in _CLAUSE_SPLIT_RE.finditer(text):
        end = match.start()
        if end > pos:
            spans.append((pos, end, extract_clause_entities(text[pos:end])))
        pos = match.end()
    if pos < len(text):
        spans.append((pos, len(text), extract_clause_entities(text[pos:])))
    return spans


def _entities_at_offset(offset: int, clauses: list[tuple[int, int, frozenset[str]]]) -> frozenset[str]:
    for s, e, ents in clauses:
        if s <= offset < e:
            return ents
    return frozenset()


def extract_source_quantities(text: str, source: str, *, base_offset: int = 0) -> list[SourceQuantity]:
    """Extract quantities and standalone numbers with exact character offsets and clause-bound entities."""
    results: list[SourceQuantity] = []
    if not text:
        return results
    clauses = _clause_bounds(text)
    covered: list[tuple[int, int]] = []
    for qty in extract_quantities(text):
        results.append(SourceQuantity(
            source=source,
            start=base_offset + qty.start,
            end=base_offset + qty.end,
            raw=qty.raw,
            value=qty.value,
            unit=qty.unit,
            kind=qty.kind,
            raw_unit=qty.raw_unit,
            clause_entities=_entities_at_offset(qty.start, clauses),
        ))
        covered.append((qty.start, qty.end))
    for match in ARABIC_NUM_RE.finditer(text):
        s, e = match.start(), match.end()
        if any(cs <= s and e <= ce for cs, ce in covered):
            continue
        norm = unicodedata.normalize("NFKC", match.group(0)).replace(",", "")
        try:
            val = Decimal(norm)
        except InvalidOperation:
            continue
        results.append(SourceQuantity(
            source=source,
            start=base_offset + s,
            end=base_offset + e,
            raw=match.group(0),
            value=val,
            unit="",
            kind="number",
            raw_unit="",
            clause_entities=_entities_at_offset(s, clauses),
        ))
    return results


def numbers_match(left: Decimal, right: Decimal, *, allow_rounding: bool = False) -> bool:
    if left == right:
        return True
    if not allow_rounding:
        return False
    diff = abs(left - right)
    if diff <= Decimal("0.01"):
        return True
    if right != 0 and diff / abs(right) <= Decimal("0.005"):
        return True
    return False
