"""Deterministic sheet builder, local verifier, and decision-card filter for [610]."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from typing import Any
import unicodedata

from pilot610_numbers import (
    SourceQuantity,
    canonical_unit,
    extract_clause_entities,
    extract_quantities,
    extract_source_quantities,
    numbers_match,
    parse_japanese_number,
)
from speech_purity import is_non_japanese_han

_CONTROL_MARKERS = ("[[AMADEUS_SHEET]]", "[[/AMADEUS_SHEET]]", "[[NEED_SHEET]]", "[[NO_SHEET]]")
_EMO_RE = re.compile(r"\[EMO[:=]", re.IGNORECASE)
_CLOCK_RE = re.compile(r"^\s*([0-2]?\d):([0-5]\d)\s*$")
_FIRST_DECIMAL_RE = re.compile(r"[+\-]?\d+(?:,\d{3})*(?:\.\d+)?")
_ROW_FORMULA_OPS = frozenset({"mul", "add", "sub", "div"})
_COMP_OPS = frozenset({
    "sum", "diff", "abs_diff", "mul", "div", "mean", "min", "max", "range", "compare", "time_diff",
})
_STRICT_EXACT_KINDS = frozenset({"currency", "count", "clock"})
_ENTITY_GROUPS = (
    (("A組", "Ａ組", "A组"), "group_a"),
    (("B組", "Ｂ組", "B组"), "group_b"),
    (("C組", "Ｃ組", "C组"), "group_c"),
    (("方案甲", "甲案", "甲款", "プランA", "A案"), "opt_jia"),
    (("方案乙", "乙案", "乙款", "プランB", "B案"), "opt_yi"),
    (("方案丙", "丙案", "丙款", "プランC", "C案"), "opt_bing"),
)


_UP_TREND_RE = re.compile(r"(?:上涨|涨价|上升|抬升|升高|提高|增加|增长|偏高|上が[りっる]|上昇|高く|増え|超過)")
_DOWN_TREND_RE = re.compile(r"(?:下降|下跌|降价|降低|减少|偏低|下が[りっる]|下落|低く|減[りっる]|安くな)")
_NEG_UP_RE = re.compile(r"(?:不涨|没涨|未涨|上がらな|上昇しな|増えな)")
_NEG_DOWN_RE = re.compile(r"(?:不跌|不降|没降|下がらな|下落しな|減らな)")


def _entities_in_text(text: str) -> set[str]:
    return set(extract_clause_entities(text))


def _extract_trend_directions(text: str) -> set[str]:
    cleaned = text or ""
    trends: set[str] = set()
    if _NEG_UP_RE.search(cleaned):
        trends.add("not_up")
    elif _UP_TREND_RE.search(cleaned):
        trends.add("up")
    if _NEG_DOWN_RE.search(cleaned):
        trends.add("not_down")
    elif _DOWN_TREND_RE.search(cleaned):
        trends.add("down")
    return trends


@dataclass(frozen=True)
class SheetLine:
    line: int
    kind: str
    text: str
    pointable: bool
    row_id: str | None = None
    cells: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "line": self.line,
            "kind": self.kind,
            "text": self.text,
            "pointable": self.pointable,
        }
        if self.row_id:
            payload["row_id"] = self.row_id
        if self.cells:
            payload["cells"] = dict(self.cells)
        return payload


@dataclass(frozen=True)
class VerifiedComputation:
    comp_id: str
    label: str
    op: str
    computed_value: Decimal | None
    display_value: str
    unit: str
    unit_kind: str
    raw_unit: str
    direction: str | None
    operands: tuple[dict[str, Any], ...]
    claimed_mismatch: bool
    winner_label: str | None = None
    allow_rounding: bool = False
    operand_quantities: tuple[SourceQuantity, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.comp_id,
            "label": self.label,
            "op": self.op,
            "value": str(self.computed_value) if self.computed_value is not None else None,
            "display_value": self.display_value,
            "unit": self.raw_unit or self.unit,
            "unit_canon": self.unit,
            "direction": self.direction,
            "winner_label": self.winner_label,
            "claimed_mismatch": self.claimed_mismatch,
            "allow_rounding": self.allow_rounding,
        }


@dataclass(frozen=True)
class VerifiedSheet:
    kind: str
    title: str
    board: str
    lines: tuple[SheetLine, ...]
    row_id_to_line: dict[str, int]
    table_cells: dict[tuple[str, str], str]
    computations: dict[str, VerifiedComputation]
    rejected_computations: tuple[dict[str, Any], ...]
    corrections: tuple[str, ...]
    issues: tuple[str, ...]
    valid: bool
    verified_table_cells: dict[tuple[str, str], tuple[SourceQuantity, ...]] = field(default_factory=dict)
    unverified_table_cells: tuple[tuple[str, str], ...] = ()
    verbatim_provenance: tuple[dict[str, Any], ...] = ()
    syntax_check_scope: str | None = None

    @property
    def pointable_lines(self) -> dict[int, SheetLine]:
        return {item.line: item for item in self.lines if item.pointable}

    def resolve_line_ref(self, ref: Any) -> int | None:
        if type(ref) is int:
            if 1 <= ref <= len(self.lines) and self.lines[ref - 1].pointable:
                return ref
            return None
        if isinstance(ref, str):
            key = ref.strip()
            if not key:
                return None
            if key in self.row_id_to_line:
                line_no = self.row_id_to_line[key]
                if 1 <= line_no <= len(self.lines) and self.lines[line_no - 1].pointable:
                    return line_no
                return None
            if key.isdigit():
                idx = int(key)
                if 1 <= idx <= len(self.lines) and self.lines[idx - 1].pointable:
                    return idx
        return None


@dataclass(frozen=True)
class VerifiedCard:
    user_emotion: dict[str, Any]
    facts: tuple[dict[str, Any], ...]
    critique_points: tuple[dict[str, Any], ...]
    ja_glossary: tuple[dict[str, str], ...]
    computations: dict[str, VerifiedComputation]
    pointable_line_catalog: tuple[dict[str, Any], ...]
    dropped_entries: tuple[dict[str, Any], ...]
    verified: bool = True
    verified_quantities: tuple[dict[str, Any], ...] = ()

    @property
    def has_grounded_content(self) -> bool:
        return bool(self.facts or self.critique_points)

    def to_speaker_payload(self) -> dict[str, Any]:
        """Serialize ONLY locally verified short phrases, glossary, and line refs without raw line text."""
        return {
            "user_emotion": dict(self.user_emotion),
            "verified_facts": [
                {
                    "id": item["id"],
                    "ja_phrase": item["ja_phrase"],
                    "value": item.get("value"),
                    "unit": item.get("raw_unit") or item.get("unit"),
                    "direction": item.get("direction"),
                    "subject": item.get("subject"),
                    "sheet_line": item.get("sheet_line"),
                }
                for item in self.facts
            ],
            "verified_critiques": [
                {
                    "id": item["id"],
                    "ja_point": item["ja_point"],
                    "target": item.get("target"),
                    "sheet_line": item["sheet_line"],
                }
                for item in self.critique_points
            ],
            "ja_glossary": [dict(item) for item in self.ja_glossary],
            "pointable_sheet_lines": [
                {
                    "line": item["line"],
                    "row_id": item.get("row_id"),
                    "kind": item.get("kind"),
                }
                for item in self.pointable_line_catalog
            ],
        }

    def to_repair_excerpt(
        self,
        flagged_tokens: tuple[str, ...] = (),
        *,
        sentence: str = "",
        requested_line: int | None = None,
        card_mismatches: tuple[str, ...] = (),
        max_bytes: int = 1024,
    ) -> dict[str, Any]:
        """Minimal verified subset filtered by sentence line/subject/unit and bounded by total size."""
        sent_ents = extract_clause_entities(sentence) if sentence else frozenset()
        sent_units = {q.unit for q in extract_quantities(sentence) if q.unit} if sentence else set()
        mismatch_blob = " ".join(card_mismatches)

        def _score(q: dict[str, Any]) -> tuple[int, int]:
            score = 0
            if requested_line is not None and q.get("sheet_line") == requested_line:
                score += 8
            q_ents = frozenset(q.get("clause_entities") or ()) | (
                extract_clause_entities(str(q.get("subject") or "")) if q.get("subject") else frozenset()
            )
            if sent_ents and q_ents and (sent_ents & q_ents):
                score += 6
            if sent_units and q.get("unit") in sent_units:
                score += 4
            if mismatch_blob and (str(q.get("unit") or "") in mismatch_blob or str(q.get("raw_unit") or "") in mismatch_blob):
                score += 2
            return (score, 1 if q.get("sheet_line") is not None else 0)

        ranked = sorted(self.verified_quantities, key=_score, reverse=True)
        allowed_quantities: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str, str]] = set()
        glossary: list[dict[str, str]] = []

        if flagged_tokens:
            flag_blob = " ".join(flagged_tokens)
            for item in self.ja_glossary:
                zh = str(item.get("zh") or "")[:24]
                ja = str(item.get("ja") or "")[:32]
                if not zh or not ja:
                    continue
                if zh in flag_blob or any(tok in zh or zh in tok for tok in flagged_tokens):
                    cand_glossary = [*glossary, {"zh": zh, "ja": ja}]
                    if len(json.dumps({"allowed_quantities": allowed_quantities, "glossary": cand_glossary}, ensure_ascii=False)) <= max_bytes:
                        glossary = cand_glossary
                    if len(glossary) >= 5:
                        break

        for q in ranked:
            entry = {
                "value": str(q.get("value") or "")[:32],
                "unit": str(q.get("raw_unit") or q.get("unit") or "")[:16],
                "direction": str(q.get("direction") or "")[:24] if q.get("direction") else "",
                "subject": str(q.get("subject") or "")[:24] if q.get("subject") else "",
            }
            key = (entry["value"], entry["unit"], entry["direction"], entry["subject"])
            if not entry["value"] or key in seen:
                continue
            compact = {k: v for k, v in entry.items() if v}
            cand_qs = [*allowed_quantities, compact]
            if len(json.dumps({"allowed_quantities": cand_qs, "glossary": glossary}, ensure_ascii=False)) > max_bytes:
                continue
            seen.add(key)
            allowed_quantities = cand_qs
            if len(allowed_quantities) >= 12:
                break

        return {
            "allowed_quantities": allowed_quantities,
            "glossary": glossary,
        }

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "has_grounded_content": self.has_grounded_content,
            "user_emotion": dict(self.user_emotion),
            "facts_count": len(self.facts),
            "critique_points_count": len(self.critique_points),
            "glossary_count": len(self.ja_glossary),
            "dropped_count": len(self.dropped_entries),
            "dropped_entries": [dict(item) for item in self.dropped_entries],
            "facts": [dict(item) for item in self.facts],
            "critique_points": [dict(item) for item in self.critique_points],
            "verified_quantities": [dict(item) for item in self.verified_quantities],
        }


def _normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _extract_first_decimal(text: str) -> Decimal | None:
    if not isinstance(text, str):
        return None
    match = _FIRST_DECIMAL_RE.search(text.replace("，", ","))
    if not match:
        return None
    try:
        return Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_clock_minutes(raw: Any) -> Decimal | None:
    if not isinstance(raw, str):
        return None
    match = _CLOCK_RE.match(raw)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 24:
        return None
    return Decimal(hour * 60 + minute)


def _check_shell_syntax(code: str) -> str | None:
    if not code or not code.strip():
        return "empty_code"
    stack: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    closers = set(pairs.values())
    quote: str | None = None
    escaped = False
    for ch in code:
        if escaped:
            escaped = False
            continue
        if quote is not None:
            if ch == "`" and quote == '"':
                escaped = True
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in pairs:
            stack.append(pairs[ch])
        elif ch in closers:
            if not stack or stack[-1] != ch:
                return "unbalanced_brackets"
            stack.pop()
    if quote is not None:
        return "unterminated_quote"
    if stack:
        return "unbalanced_brackets"
    return None


def check_code_syntax_only(language: str, code: str) -> str | None:
    """Validate code syntax without ever executing it."""
    if not isinstance(code, str) or not code.strip():
        return "empty_code"
    lang = (language or "").strip().casefold()
    if lang in {"python", "py", "python3"}:
        try:
            ast.parse(code)
        except SyntaxError as exc:
            return f"python_syntax_error:{exc.lineno or 0}"
        return None
    if lang in {"powershell", "ps1", "pwsh", "bash", "sh", "zsh", "shell"}:
        return _check_shell_syntax(code)
    return None


def _syntax_scope_for_language(language: str) -> str:
    lang = (language or "").strip().casefold()
    if lang in {"python", "py", "python3"}:
        return "ast_parse_only"
    if lang in {"powershell", "ps1", "pwsh", "bash", "sh", "zsh", "shell"}:
        return "brackets_and_quotes_only"
    return "unverified_language"


def _has_forbidden_board_marker(text: str) -> bool:
    return bool(_EMO_RE.search(text)) or any(marker in text for marker in _CONTROL_MARKERS)


def _escape_md_cell(value: str) -> str:
    return " ".join(str(value).replace("|", "\\|").splitlines()).strip()


def _quantity_unit_compatible(claim_unit: str, claim_kind: str, ref_unit: str, ref_kind: str) -> bool:
    if claim_kind == "currency":
        return bool(ref_unit) and claim_unit == ref_unit
    if claim_unit and ref_unit:
        return claim_unit == ref_unit
    if claim_unit and not ref_unit:
        return False
    return True


def _matches_grounded_quantity(
    val: Decimal,
    unit: str,
    kind: str,
    grounded: list[SourceQuantity] | tuple[SourceQuantity, ...],
    *,
    required_entities: frozenset[str] = frozenset(),
) -> SourceQuantity | None:
    for gq in grounded:
        if required_entities and gq.clause_entities and not (required_entities & gq.clause_entities):
            continue
        if not _quantity_unit_compatible(unit, kind, gq.unit, gq.kind):
            continue
        allow_round = gq.allow_rounding and kind not in _STRICT_EXACT_KINDS
        if numbers_match(val, gq.value, allow_rounding=allow_round):
            return gq
    return None


def _build_verbatim_sheet(raw_sheet: dict[str, Any], user_text: str, material_text: str) -> tuple[
    str, list[SheetLine], dict[str, int], list[str], list[str], list[dict[str, Any]]
]:
    user_norm = _normalize_newlines(user_text)
    mat_norm = _normalize_newlines(material_text)
    combined_norm = "\n\n".join(part for part in (user_norm, mat_norm) if part)
    sources = {"material": mat_norm, "user": user_norm, "combined": combined_norm}
    spans = raw_sheet.get("spans")
    issues: list[str] = []
    corrections: list[str] = []
    provenance: list[dict[str, Any]] = []
    if not isinstance(spans, list) or not spans:
        return "", [], {}, corrections, ["verbatim_missing_spans"], provenance
    chunks: list[tuple[str, str]] = []
    for index, span in enumerate(spans, 1):
        if not isinstance(span, dict):
            return "", [], {}, corrections, ["verbatim_invalid_span"], []
        span_id = str(span.get("id") or f"S{index}").strip()
        src_name = str(span.get("source") or "material").strip()
        src = sources.get(src_name)
        if not src:
            return "", [], {}, corrections, [f"verbatim_empty_source:{src_name}"], []
        chosen_name = src_name
        if span.get("full") is True:
            start, end = 0, len(src)
            sliced = src
            mode = "full"
        elif type(span.get("start")) is int and type(span.get("end")) is int:
            start, end = span["start"], span["end"]
            if not (0 <= start < end <= len(src)):
                return "", [], {}, corrections, ["verbatim_index_out_of_bounds"], []
            sliced = src[start:end]
            mode = "index"
        elif isinstance(span.get("start_text"), str) and isinstance(span.get("end_text"), str):
            start_anchor = _normalize_newlines(span["start_text"])
            end_anchor = _normalize_newlines(span["end_text"])
            if not start_anchor or not end_anchor:
                return "", [], {}, corrections, ["verbatim_empty_anchor"], []
            candidate_order = [src_name, *(k for k in ("material", "user", "combined") if k != src_name)]
            chosen_src: str | None = None
            chosen_start = -1
            for cand_name in candidate_order:
                cand_text = sources.get(cand_name) or ""
                if not cand_text:
                    continue
                pos = cand_text.find(start_anchor)
                if pos != -1 and cand_text.find(start_anchor, pos + 1) == -1:
                    chosen_src = cand_text
                    chosen_name = cand_name
                    chosen_start = pos
                    break
            if chosen_src is None:
                return "", [], {}, corrections, ["verbatim_ambiguous_or_missing_start"], []
            end_pos = chosen_src.find(end_anchor, chosen_start)
            if end_pos == -1 or chosen_src.find(end_anchor, end_pos + 1) != -1:
                if chosen_start == 0 and chosen_src.endswith(end_anchor):
                    end_pos = len(chosen_src) - len(end_anchor)
                else:
                    return "", [], {}, corrections, ["verbatim_ambiguous_or_missing_end"], []
            start = chosen_start
            end = end_pos + len(end_anchor)
            sliced = chosen_src[start:end]
            mode = "anchor"
        else:
            return "", [], {}, corrections, ["verbatim_unspecified_locator"], []
        provenance.append({
            "span_id": span_id,
            "source": chosen_name,
            "mode": mode,
            "start": start,
            "end": end,
            "length": len(sliced),
            "sha256": hashlib.sha256(sliced.encode("utf-8")).hexdigest(),
        })
        chunks.append((span_id, sliced))
    board = "\n\n".join(text for _, text in chunks)
    lines: list[SheetLine] = []
    row_id_to_line: dict[str, int] = {}
    line_no = 0
    for span_idx, (span_id, text) in enumerate(chunks):
        if span_idx > 0:
            line_no += 1
            lines.append(SheetLine(line=line_no, kind="blank", text="", pointable=False))
        span_lines = text.split("\n")
        for offset, text_line in enumerate(span_lines):
            line_no += 1
            pointable = bool(text_line.strip())
            row_id = f"L{line_no}"
            lines.append(SheetLine(
                line=line_no,
                kind="verbatim" if pointable else "blank",
                text=text_line,
                pointable=pointable,
                row_id=row_id if pointable else None,
            ))
            if pointable:
                row_id_to_line[row_id] = line_no
                if offset == 0 or span_id not in row_id_to_line:
                    row_id_to_line[span_id] = line_no
    return board, lines, row_id_to_line, corrections, issues, provenance


def _ground_cell_against_sources(
    cell_text: str,
    source_quantities: list[SourceQuantity],
    row_entities: frozenset[str] = frozenset(),
) -> tuple[bool, tuple[SourceQuantity, ...]]:
    cell_qs = extract_source_quantities(cell_text, "table_cell")
    if not cell_qs:
        return True, ()
    matched: list[SourceQuantity] = []
    for cq in cell_qs:
        hit = _matches_grounded_quantity(
            cq.value, cq.unit, cq.kind, source_quantities, required_entities=row_entities
        )
        if hit is None:
            return False, ()
        matched.append(hit)
    return True, tuple(matched)


def _build_table_sheet(
    raw_sheet: dict[str, Any],
    user_norm: str,
    mat_norm: str,
) -> tuple[
    str,
    list[SheetLine],
    dict[str, int],
    dict[tuple[str, str], str],
    dict[tuple[str, str], tuple[SourceQuantity, ...]],
    list[tuple[str, str]],
    list[str],
    list[str],
]:
    issues: list[str] = []
    corrections: list[str] = []
    columns = raw_sheet.get("columns")
    raw_rows = raw_sheet.get("rows")
    if not isinstance(columns, list) or not columns or not all(isinstance(col, str) and col.strip() for col in columns):
        return "", [], {}, {}, {}, [], corrections, ["table_invalid_columns"]
    clean_cols = [col.strip() for col in columns]
    if not isinstance(raw_rows, list) or not raw_rows:
        return "", [], {}, {}, {}, [], corrections, ["table_empty_rows"]

    parsed_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_rows, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("cells"), list):
            return "", [], {}, {}, {}, [], corrections, ["table_invalid_row"]
        row_id = str(entry.get("id") or f"R{idx}").strip()
        if row_id in seen_ids:
            row_id = f"R{idx}"
        seen_ids.add(row_id)
        cells = [_escape_md_cell(c) for c in entry["cells"]]
        if len(cells) != len(clean_cols):
            return "", [], {}, {}, {}, [], corrections, [f"table_row_width_mismatch:{row_id}"]
        parsed_rows.append({"id": row_id, "cells": cells})

    source_quantities = [
        *extract_source_quantities(user_norm, "user"),
        *extract_source_quantities(mat_norm, "material"),
    ]
    verified_cells: dict[tuple[str, str], tuple[SourceQuantity, ...]] = {}
    unverified_set: set[tuple[str, str]] = set()
    for row in parsed_rows:
        row_ents = extract_clause_entities(" ".join(row["cells"]))
        for col_name, cell_val in zip(clean_cols, row["cells"], strict=True):
            ok, grounded = _ground_cell_against_sources(cell_val, source_quantities, row_entities=row_ents)
            if ok:
                verified_cells[(row["id"], col_name)] = grounded
            else:
                unverified_set.add((row["id"], col_name))

    formulas = raw_sheet.get("row_formulas") or []
    if isinstance(formulas, list):
        for formula in formulas:
            if not isinstance(formula, dict):
                continue
            op = formula.get("op")
            target_col = formula.get("target_column")
            left_col = formula.get("left_column")
            right_col = formula.get("right_column")
            unit_suffix = str(formula.get("unit") or "").strip()
            if (
                op not in _ROW_FORMULA_OPS
                or target_col not in clean_cols
                or left_col not in clean_cols
                or right_col not in clean_cols
            ):
                continue
            t_idx = clean_cols.index(target_col)
            l_idx = clean_cols.index(left_col)
            r_idx = clean_cols.index(right_col)
            for row in parsed_rows:
                left_grounded = verified_cells.get((row["id"], left_col))
                right_grounded = verified_cells.get((row["id"], right_col))
                if not left_grounded or not right_grounded:
                    continue
                lv = _extract_first_decimal(row["cells"][l_idx])
                rv = _extract_first_decimal(row["cells"][r_idx])
                if lv is None or rv is None or (op == "div" and rv == 0):
                    continue
                if op == "mul":
                    calc = lv * rv
                elif op == "add":
                    calc = lv + rv
                elif op == "sub":
                    calc = lv - rv
                else:
                    calc = lv / rv
                existing = _extract_first_decimal(row["cells"][t_idx])
                formatted = f"{_format_decimal(calc)}{unit_suffix}"
                if existing is None or not numbers_match(existing, calc, allow_rounding=False):
                    corrections.append(f"table_cell_corrected:{row['id']}.{target_col}:{row['cells'][t_idx]}->{formatted}")
                    row["cells"][t_idx] = formatted
                u_canon, u_kind = canonical_unit(unit_suffix)
                if not u_canon and left_grounded[0].unit:
                    u_canon, u_kind = left_grounded[0].unit, left_grounded[0].kind
                verified_cells[(row["id"], target_col)] = (
                    SourceQuantity(
                        source="formula",
                        start=0,
                        end=0,
                        raw=formatted,
                        value=calc,
                        unit=u_canon,
                        kind=u_kind or "number",
                        raw_unit=unit_suffix or u_canon,
                        allow_rounding=bool(formula.get("rounding")),
                        clause_entities=extract_clause_entities(" ".join(row["cells"])),
                    ),
                )
                unverified_set.discard((row["id"], target_col))

    sort_by = raw_sheet.get("sort_by")
    if isinstance(sort_by, dict) and sort_by.get("column") in clean_cols:
        col_idx = clean_cols.index(sort_by["column"])
        numeric = bool(sort_by.get("numeric", True))
        reverse = str(sort_by.get("order") or "asc").casefold() == "desc"

        def sort_key(row: dict[str, Any]) -> tuple[int, Decimal | str]:
            cell = row["cells"][col_idx]
            if numeric:
                num = _extract_first_decimal(cell)
                if num is not None:
                    return (0, num)
                return (1, Decimal(0))
            return (0, cell)

        before_ids = [row["id"] for row in parsed_rows]
        parsed_rows.sort(key=sort_key, reverse=reverse)
        after_ids = [row["id"] for row in parsed_rows]
        if before_ids != after_ids:
            corrections.append(f"table_reordered:{','.join(after_ids)}")

    lines: list[SheetLine] = []
    row_id_to_line: dict[str, int] = {}
    table_cells: dict[tuple[str, str], str] = {}

    def push(kind: str, text: str, *, pointable: bool, row_id: str | None = None, cells: dict[str, str] | None = None) -> int:
        line_no = len(lines) + 1
        lines.append(SheetLine(
            line=line_no,
            kind=kind,
            text=text,
            pointable=pointable,
            row_id=row_id,
            cells=cells or {},
        ))
        if row_id and pointable:
            row_id_to_line[row_id] = line_no
        return line_no

    title = str(raw_sheet.get("title") or "").strip()
    if title:
        push("title", f"## {title}", pointable=False)
        push("blank", "", pointable=False)
    push("header", "| " + " | ".join(clean_cols) + " |", pointable=False)
    push("separator", "| " + " | ".join("---" for _ in clean_cols) + " |", pointable=False)
    for row in parsed_rows:
        cell_map = dict(zip(clean_cols, row["cells"], strict=True))
        for col_name, cell_val in cell_map.items():
            table_cells[(row["id"], col_name)] = cell_val
        push("row", "| " + " | ".join(row["cells"]) + " |", pointable=True, row_id=row["id"], cells=cell_map)

    notes = raw_sheet.get("notes") or []
    if isinstance(notes, list) and notes:
        clean_notes = [
            (str(item.get("id") or f"N{idx}").strip(), str(item.get("text") or "").strip())
            for idx, item in enumerate(notes, 1)
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if clean_notes:
            push("blank", "", pointable=False)
            for note_id, note_text in clean_notes:
                push("note", f"- {note_text}", pointable=True, row_id=note_id)

    board = "\n".join(item.text for item in lines)
    if _has_forbidden_board_marker(board):
        issues.append("emo_or_control_in_board")
    return board, lines, row_id_to_line, table_cells, verified_cells, sorted(unverified_set), corrections, issues


def _build_code_sheet(raw_sheet: dict[str, Any]) -> tuple[
    str, list[SheetLine], dict[str, int], list[str], list[str], str
]:
    language = str(raw_sheet.get("language") or "python").strip().casefold()
    code = _normalize_newlines(str(raw_sheet.get("code") or "")).strip("\n")
    issues: list[str] = []
    syntax_err = check_code_syntax_only(language, code)
    if syntax_err:
        issues.append(syntax_err)

    lines: list[SheetLine] = []
    row_id_to_line: dict[str, int] = {}

    def push(kind: str, text: str, *, pointable: bool, row_id: str | None = None) -> None:
        line_no = len(lines) + 1
        lines.append(SheetLine(line=line_no, kind=kind, text=text, pointable=pointable, row_id=row_id))
        if row_id and pointable:
            row_id_to_line[row_id] = line_no

    title = str(raw_sheet.get("title") or "").strip()
    if title:
        push("title", f"## {title}", pointable=False)
        push("blank", "", pointable=False)
    push("fence", f"```{language}", pointable=False)
    for code_idx, code_line in enumerate(code.split("\n"), 1):
        pointable = bool(code_line.strip())
        push("code" if pointable else "blank", code_line, pointable=pointable, row_id=f"L{code_idx}" if pointable else None)
    push("fence", "```", pointable=False)

    notes = raw_sheet.get("notes") or []
    if isinstance(notes, list) and notes:
        clean_notes = [
            (str(item.get("id") or f"N{idx}").strip(), str(item.get("text") or "").strip())
            for idx, item in enumerate(notes, 1)
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if clean_notes:
            push("blank", "", pointable=False)
            for note_id, note_text in clean_notes:
                push("note", f"- {note_text}", pointable=True, row_id=note_id)

    board = "\n".join(item.text for item in lines)
    if _has_forbidden_board_marker(board):
        issues.append("emo_or_control_in_board")
    return board, lines, row_id_to_line, [], issues, _syntax_scope_for_language(language)


def _build_draft_sheet(raw_sheet: dict[str, Any]) -> tuple[
    str, list[SheetLine], dict[str, int], list[str], list[str]
]:
    paragraphs = raw_sheet.get("paragraphs")
    if not isinstance(paragraphs, list) or not paragraphs:
        return "", [], {}, [], ["draft_empty_paragraphs"]
    lines: list[SheetLine] = []
    row_id_to_line: dict[str, int] = {}

    def push(kind: str, text: str, *, pointable: bool, row_id: str | None = None) -> None:
        line_no = len(lines) + 1
        lines.append(SheetLine(line=line_no, kind=kind, text=text, pointable=pointable, row_id=row_id))
        if row_id and pointable:
            row_id_to_line[row_id] = line_no

    title = str(raw_sheet.get("title") or "").strip()
    plain_copy = bool(raw_sheet.get("plain_copy", True))
    if title and not plain_copy:
        push("title", f"## {title}", pointable=False)
        push("blank", "", pointable=False)

    valid_para_count = 0
    for idx, entry in enumerate(paragraphs, 1):
        if isinstance(entry, str):
            para_id, para_text = f"P{idx}", _normalize_newlines(entry).strip()
        elif isinstance(entry, dict):
            para_id = str(entry.get("id") or f"P{idx}").strip()
            para_text = _normalize_newlines(str(entry.get("text") or "")).strip()
        else:
            continue
        if not para_text:
            continue
        if valid_para_count > 0:
            push("blank", "", pointable=False)
        valid_para_count += 1
        for offset, subline in enumerate(para_text.split("\n")):
            pointable = bool(subline.strip())
            row_id = para_id if offset == 0 else f"{para_id}.{offset + 1}"
            push("draft" if pointable else "blank", subline, pointable=pointable, row_id=row_id if pointable else None)

    if valid_para_count == 0:
        return "", [], {}, [], ["draft_empty_paragraphs"]
    board = "\n".join(item.text for item in lines)
    issues = ["emo_or_control_in_board"] if _has_forbidden_board_marker(board) else []
    return board, lines, row_id_to_line, [], issues


_DIGIT_BOUNDARY_CHARS = frozenset("0123456789０１２３４５６７８９.．")


def _locate_quote(quote: str, user_norm: str, mat_norm: str) -> tuple[str, int, int] | None:
    if not quote:
        return None
    pos = mat_norm.find(quote)
    if pos != -1:
        return "material", pos, pos + len(quote)
    pos = user_norm.find(quote)
    if pos != -1:
        return "user", pos, pos + len(quote)
    return None


def _locate_quote_full_quantities(
    quote: str,
    user_norm: str,
    mat_norm: str,
    *,
    full_user_qs: list[SourceQuantity] | None = None,
    full_mat_qs: list[SourceQuantity] | None = None,
) -> tuple[str, int, int, list[SourceQuantity], str | None] | None:
    if not quote:
        return None
    sources = (
        ("material", mat_norm, full_mat_qs if full_mat_qs is not None else extract_source_quantities(mat_norm, "material")),
        ("user", user_norm, full_user_qs if full_user_qs is not None else extract_source_quantities(user_norm, "user")),
    )
    saw_truncated = False
    for src_name, src_text, src_qs in sources:
        search_from = 0
        while True:
            pos = src_text.find(quote, search_from)
            if pos == -1:
                break
            end = pos + len(quote)
            search_from = pos + 1
            left_cut = (
                pos > 0
                and quote[0] in _DIGIT_BOUNDARY_CHARS
                and src_text[pos - 1] in _DIGIT_BOUNDARY_CHARS
            )
            right_cut = (
                end < len(src_text)
                and quote[-1] in _DIGIT_BOUNDARY_CHARS
                and src_text[end] in _DIGIT_BOUNDARY_CHARS
            )
            if left_cut or right_cut:
                saw_truncated = True
                continue
            partial_overlap = any(
                (sq.start < pos < sq.end) or (sq.start < end < sq.end)
                for sq in src_qs
            )
            if partial_overlap:
                saw_truncated = True
                continue
            covered = [sq for sq in src_qs if pos <= sq.start and sq.end <= end]
            return src_name, pos, end, covered, None
    if saw_truncated:
        return "", 0, 0, [], "truncated_number_quote"
    return None


def _verify_operand_grounding(
    operand: dict[str, Any],
    *,
    user_norm: str,
    mat_norm: str,
    verified_table_cells: dict[tuple[str, str], tuple[SourceQuantity, ...]],
    verified_comps: dict[str, VerifiedComputation],
) -> tuple[Decimal | None, str, str, SourceQuantity | None, str | None]:
    raw_val = operand.get("value")
    raw_unit = str(operand.get("unit") or "").strip()
    ref = operand.get("source_ref")
    if not isinstance(ref, dict):
        return None, "", "", None, "operand_missing_source_ref"

    clock_min = _parse_clock_minutes(raw_val)
    if clock_min is not None:
        val = clock_min
        unit_canon, unit_kind = "clock_min", "clock"
    else:
        val = parse_japanese_number(str(raw_val)) if raw_val is not None else None
        if val is None:
            return None, "", "", None, "operand_unparseable_value"
        unit_canon, unit_kind = canonical_unit(raw_unit)

    ref_kind = str(ref.get("kind") or "").strip()
    if ref_kind == "source_quote":
        quote = _normalize_newlines(str(ref.get("quote") or ""))
        located = _locate_quote_full_quantities(quote, user_norm, mat_norm)
        if located is None:
            return None, "", "", None, "operand_quote_not_substring"
        _, _, _, quote_qs, loc_err = located
        if loc_err:
            return None, "", "", None, loc_err
        if len(quote_qs) > 1:
            return None, "", "", None, "operand_quote_multiple_quantities"
        hit = _matches_grounded_quantity(val, unit_canon, unit_kind, quote_qs)
        if hit is None:
            return None, "", "", None, "operand_value_not_in_quote"
        return val, hit.unit or unit_canon, hit.kind if hit.unit else unit_kind, hit, None
    if ref_kind == "table_cell":
        row_id = str(ref.get("row_id") or "").strip()
        col = str(ref.get("column") or "").strip()
        cell_qs = verified_table_cells.get((row_id, col))
        if cell_qs is None:
            return None, "", "", None, "operand_table_cell_unverified"
        hit = _matches_grounded_quantity(val, unit_canon, unit_kind, cell_qs)
        if hit is None:
            return None, "", "", None, "operand_value_not_in_cell"
        return val, hit.unit or unit_canon, hit.kind if hit.unit else unit_kind, hit, None
    if ref_kind == "computation":
        comp_id = str(ref.get("comp_id") or "").strip()
        prior = verified_comps.get(comp_id)
        if prior is None or prior.computed_value is None:
            return None, "", "", None, "operand_prior_comp_missing"
        if not numbers_match(val, prior.computed_value, allow_rounding=prior.allow_rounding):
            return None, "", "", None, "operand_prior_comp_mismatch"
        if unit_canon and prior.unit and unit_canon != prior.unit:
            return None, "", "", None, "operand_prior_comp_unit_mismatch"
        gq = SourceQuantity(
            source=f"computation:{comp_id}",
            start=0,
            end=0,
            raw=prior.display_value,
            value=prior.computed_value,
            unit=prior.unit or unit_canon,
            kind=prior.unit_kind or unit_kind,
            raw_unit=prior.raw_unit or raw_unit,
            allow_rounding=prior.allow_rounding,
        )
        return prior.computed_value, gq.unit, gq.kind, gq, None
    return None, "", "", None, f"operand_unknown_ref_kind:{ref_kind}"


def _verify_computations(
    raw_computations: Any,
    *,
    user_norm: str,
    mat_norm: str,
    verified_table_cells: dict[tuple[str, str], tuple[SourceQuantity, ...]],
) -> tuple[dict[str, VerifiedComputation], list[dict[str, Any]], list[str]]:
    verified: dict[str, VerifiedComputation] = {}
    rejected: list[dict[str, Any]] = []
    corrections: list[str] = []
    if not isinstance(raw_computations, list):
        return verified, rejected, corrections

    for idx, entry in enumerate(raw_computations, 1):
        if not isinstance(entry, dict):
            rejected.append({"id": f"C{idx}", "reason": "invalid_computation_object"})
            continue
        comp_id = str(entry.get("id") or f"C{idx}").strip()
        op = str(entry.get("op") or "").strip()
        label = str(entry.get("label") or comp_id).strip()
        operands = entry.get("operands")
        if op not in _COMP_OPS or not isinstance(operands, list) or not operands:
            rejected.append({"id": comp_id, "reason": "invalid_op_or_operands"})
            continue
        if op in {"diff", "abs_diff", "div", "compare", "time_diff"} and len(operands) != 2:
            rejected.append({"id": comp_id, "reason": f"op_requires_two_operands:{op}"})
            continue

        values: list[Decimal] = []
        units: list[str] = []
        unit_kinds: list[str] = []
        labels: list[str] = []
        op_qs: list[SourceQuantity] = []
        bad_reason: str | None = None
        for op_item in operands:
            if not isinstance(op_item, dict):
                bad_reason = "invalid_operand"
                break
            val, u_canon, u_kind, gq, err = _verify_operand_grounding(
                op_item,
                user_norm=user_norm,
                mat_norm=mat_norm,
                verified_table_cells=verified_table_cells,
                verified_comps=verified,
            )
            if err or val is None or gq is None:
                bad_reason = err or "operand_unverified"
                break
            values.append(val)
            units.append(u_canon)
            unit_kinds.append(u_kind)
            labels.append(str(op_item.get("label") or op_item.get("value") or ""))
            op_qs.append(gq)
        if bad_reason:
            rejected.append({"id": comp_id, "reason": bad_reason})
            continue

        non_empty_units = {u for u in units if u}
        if op not in {"mul", "div"} and len(non_empty_units) > 1:
            rejected.append({"id": comp_id, "reason": f"unit_mismatch_operands:{sorted(non_empty_units)}"})
            continue
        raw_out_unit = str(entry.get("unit") or "").strip()
        out_unit_canon, out_unit_kind = canonical_unit(raw_out_unit)
        if not out_unit_canon and len(non_empty_units) == 1:
            out_unit_canon = next(iter(non_empty_units))
            out_unit_kind = next((k for u, k in zip(units, unit_kinds, strict=True) if u == out_unit_canon), "")
        if op not in {"mul", "div", "time_diff"} and out_unit_canon and non_empty_units and out_unit_canon not in non_empty_units:
            rejected.append({"id": comp_id, "reason": f"output_unit_mismatch:{out_unit_canon}"})
            continue

        direction: str | None = None
        winner_label: str | None = None
        if op == "sum":
            computed = sum(values, Decimal(0))
        elif op == "diff":
            computed = values[0] - values[1]
            direction = "higher" if computed > 0 else ("lower" if computed < 0 else "equal")
        elif op == "abs_diff":
            computed = abs(values[0] - values[1])
        elif op == "mul":
            computed = Decimal(1)
            for v in values:
                computed *= v
        elif op == "div":
            if values[1] == 0:
                rejected.append({"id": comp_id, "reason": "division_by_zero"})
                continue
            computed = values[0] / values[1]
        elif op == "mean":
            computed = sum(values, Decimal(0)) / Decimal(len(values))
        elif op == "min":
            min_idx = min(range(len(values)), key=lambda i: values[i])
            computed = values[min_idx]
            winner_label = labels[min_idx]
        elif op == "max":
            max_idx = max(range(len(values)), key=lambda i: values[i])
            computed = values[max_idx]
            winner_label = labels[max_idx]
        elif op == "range":
            computed = max(values) - min(values)
        elif op == "compare":
            computed = values[0] - values[1]
            direction = "higher" if computed > 0 else ("lower" if computed < 0 else "equal")
        else:
            computed = values[0] - values[1]
            out_unit_canon, out_unit_kind = "min", "duration"
            raw_out_unit = raw_out_unit or "分钟"
            direction = "after" if computed > 0 else ("before" if computed < 0 else "equal")

        allow_rounding = bool(entry.get("rounding") or entry.get("rounding_places") is not None)
        claimed_mismatch = False
        claimed_raw = entry.get("claimed_value")
        if claimed_raw is not None and str(claimed_raw).strip() != "":
            claimed_dec = parse_japanese_number(str(claimed_raw))
            if claimed_dec is None or not numbers_match(claimed_dec, computed, allow_rounding=allow_rounding):
                claimed_mismatch = True
                corrections.append(f"comp_corrected:{comp_id}:{claimed_raw}->{_format_decimal(computed)}")

        display = _format_decimal(computed)
        if op in {"div", "mean"} and len(display) > 8:
            display = f"{computed:.2f}"
        verified[comp_id] = VerifiedComputation(
            comp_id=comp_id,
            label=label,
            op=op,
            computed_value=computed,
            display_value=display,
            unit=out_unit_canon,
            unit_kind=out_unit_kind,
            raw_unit=raw_out_unit or out_unit_canon,
            direction=direction,
            operands=tuple(operands),
            claimed_mismatch=claimed_mismatch,
            winner_label=winner_label,
            allow_rounding=allow_rounding,
            operand_quantities=tuple(op_qs),
        )
    return verified, rejected, corrections


def build_verified_sheet(
    raw_sheet: Any,
    raw_computations: Any,
    user_text: str,
    material_text: str,
) -> VerifiedSheet:
    """Build and locally verify a structured sheet and its computations without running code."""
    user_norm = _normalize_newlines(user_text)
    mat_norm = _normalize_newlines(material_text)
    if not isinstance(raw_sheet, dict):
        return VerifiedSheet(
            kind="invalid",
            title="",
            board="",
            lines=(),
            row_id_to_line={},
            table_cells={},
            computations={},
            rejected_computations=(),
            corrections=(),
            issues=("sheet_not_object",),
            valid=False,
        )
    kind = str(raw_sheet.get("kind") or "").strip().casefold()
    title = str(raw_sheet.get("title") or "").strip()
    table_cells: dict[tuple[str, str], str] = {}
    verified_table_cells: dict[tuple[str, str], tuple[SourceQuantity, ...]] = {}
    unverified_table_cells: list[tuple[str, str]] = []
    verbatim_provenance: list[dict[str, Any]] = []
    syntax_check_scope: str | None = None

    if kind == "verbatim":
        board, lines, row_id_to_line, corrections, issues, verbatim_provenance = _build_verbatim_sheet(
            raw_sheet, user_norm, mat_norm
        )
    elif kind == "table":
        (
            board,
            lines,
            row_id_to_line,
            table_cells,
            verified_table_cells,
            unverified_table_cells,
            corrections,
            issues,
        ) = _build_table_sheet(raw_sheet, user_norm, mat_norm)
    elif kind == "code":
        board, lines, row_id_to_line, corrections, issues, syntax_check_scope = _build_code_sheet(raw_sheet)
    elif kind == "draft":
        board, lines, row_id_to_line, corrections, issues = _build_draft_sheet(raw_sheet)
    else:
        return VerifiedSheet(
            kind=kind or "unknown",
            title=title,
            board="",
            lines=(),
            row_id_to_line={},
            table_cells={},
            computations={},
            rejected_computations=(),
            corrections=(),
            issues=(f"unsupported_sheet_kind:{kind}",),
            valid=False,
        )

    comps, rejected_comps, comp_corrections = _verify_computations(
        raw_computations,
        user_norm=user_norm,
        mat_norm=mat_norm,
        verified_table_cells=verified_table_cells,
    )
    all_corrections = tuple([*corrections, *comp_corrections])
    all_issues = tuple(issues)
    valid = bool(board.strip()) and not all_issues
    return VerifiedSheet(
        kind=kind,
        title=title,
        board=board,
        lines=tuple(lines),
        row_id_to_line=row_id_to_line,
        table_cells=table_cells,
        computations=comps,
        rejected_computations=tuple(rejected_comps),
        corrections=all_corrections,
        issues=all_issues,
        valid=valid,
        verified_table_cells=verified_table_cells,
        unverified_table_cells=tuple(unverified_table_cells),
        verbatim_provenance=tuple(verbatim_provenance),
        syntax_check_scope=syntax_check_scope,
    )


def _verify_single_evidence(
    ev: Any,
    *,
    sheet: VerifiedSheet,
    user_norm: str,
    mat_norm: str,
    full_user_qs: list[SourceQuantity] | None = None,
    full_mat_qs: list[SourceQuantity] | None = None,
) -> tuple[bool, str | None, dict[str, Any]]:
    if not isinstance(ev, dict):
        return False, "invalid_evidence_object", {}
    kind = str(ev.get("kind") or "").strip()
    if kind == "source_quote":
        quote = _normalize_newlines(str(ev.get("quote") or ""))
        located = _locate_quote_full_quantities(
            quote, user_norm, mat_norm, full_user_qs=full_user_qs, full_mat_qs=full_mat_qs
        )
        if located is None:
            return False, "quote_not_substring", {}
        src_name, start, end, qs, loc_err = located
        if loc_err:
            return False, loc_err, {}
        if len(qs) > 1:
            return False, "quote_contains_multiple_quantities", {}
        return True, None, {
            "kind": "source_quote",
            "source": src_name,
            "start": start,
            "end": end,
            "quote": quote,
            "text": quote,
            "quantities": qs,
            "numbers": [q.value for q in qs],
            "units": {q.unit for q in qs if q.unit},
        }
    if kind == "table_cell":
        row_id = str(ev.get("row_id") or "").strip()
        col = str(ev.get("column") or "").strip()
        cell = sheet.table_cells.get((row_id, col))
        if cell is None:
            return False, "table_cell_not_found", {}
        if (row_id, col) not in sheet.verified_table_cells:
            return False, "table_cell_unverified", {}
        expected = ev.get("expected_text")
        if expected is not None and str(expected).strip() and str(expected).strip() not in cell:
            return False, "table_cell_text_mismatch", {}
        line_no = sheet.resolve_line_ref(row_id)
        if line_no is None:
            return False, "table_row_line_missing", {}
        qs = list(sheet.verified_table_cells[(row_id, col)])
        return True, None, {
            "kind": "table_cell",
            "row_id": row_id,
            "column": col,
            "cell": cell,
            "text": cell,
            "line": line_no,
            "quantities": qs,
            "numbers": [q.value for q in qs],
            "units": {q.unit for q in qs if q.unit},
        }
    if kind == "computation":
        comp_id = str(ev.get("comp_id") or "").strip()
        comp = sheet.computations.get(comp_id)
        if comp is None:
            return False, "computation_not_verified", {}
        qs: list[SourceQuantity] = []
        if comp.computed_value is not None:
            qs.append(SourceQuantity(
                source=f"computation:{comp_id}",
                start=0,
                end=0,
                raw=comp.display_value,
                value=comp.computed_value,
                unit=comp.unit,
                kind=comp.unit_kind or "number",
                raw_unit=comp.raw_unit or comp.unit,
                allow_rounding=comp.allow_rounding,
            ))
        qs.extend(comp.operand_quantities)
        return True, None, {
            "kind": "computation",
            "comp_id": comp_id,
            "comp": comp,
            "text": comp.label,
            "quantities": qs,
            "numbers": [q.value for q in qs],
            "units": {q.unit for q in qs if q.unit},
        }
    if kind == "sheet_line":
        ref = ev.get("line") if ev.get("line") is not None else ev.get("row_id")
        line_no = sheet.resolve_line_ref(ref)
        if line_no is None:
            return False, "nonexistent_line", {}
        line_obj = sheet.lines[line_no - 1]
        qs: list[SourceQuantity] = []
        if sheet.kind == "verbatim":
            loc = _locate_quote(line_obj.text, user_norm, mat_norm)
            if loc is not None:
                qs = extract_source_quantities(line_obj.text, loc[0], base_offset=loc[1])
        elif sheet.kind == "table" and line_obj.row_id:
            for col_name in line_obj.cells:
                qs.extend(sheet.verified_table_cells.get((line_obj.row_id, col_name), ()))
        return True, None, {
            "kind": "sheet_line",
            "line": line_no,
            "text": line_obj.text,
            "quantities": qs,
            "numbers": [q.value for q in qs],
            "units": {q.unit for q in qs if q.unit},
        }
    return False, f"unknown_evidence_kind:{kind}", {}


def _has_simplified_han(text: str) -> bool:
    return any(is_non_japanese_han(ch) for ch in text)


def _direction_compatible(claimed: str, verified: str) -> bool:
    aliases = {
        "higher": {"higher", "gt", "more", "above", "over", "after", "later", "slower", "more_expensive", "over_deadline", "paid"},
        "lower": {"lower", "lt", "less", "below", "under", "before", "earlier", "faster", "cheaper", "before_open"},
        "equal": {"equal", "eq", "same"},
        "after": {"after", "later", "higher", "over_deadline", "paid"},
        "before": {"before", "earlier", "lower", "before_open", "conflict"},
    }
    return claimed == verified or claimed in aliases.get(verified, set())


_ORDINAL_LABEL_PREFIX_RE = re.compile(r"(?:候補|案|ステップ|ポイント|項目|パート|フェーズ|段階|観点|理由|点|v|V)$")


def _evidence_matches_target_line(
    resolved_line: int | None,
    verified_evs: list[dict[str, Any]],
    sheet: VerifiedSheet,
) -> bool:
    if resolved_line is None or not (1 <= resolved_line <= len(sheet.lines)):
        return True
    target = sheet.lines[resolved_line - 1]
    if sheet.kind == "verbatim":
        for meta in verified_evs:
            if meta.get("kind") == "source_quote":
                quote = str(meta.get("quote") or "")
                if quote and quote in sheet.board and quote not in target.text:
                    if not any(part.strip() and part.strip() in target.text for part in quote.splitlines()):
                        return False
    elif sheet.kind == "table" and target.row_id:
        row_ents = _entities_in_text(target.text)
        row_vals = [
            gq.value
            for col_name in target.cells
            for gq in sheet.verified_table_cells.get((target.row_id, col_name), ())
        ]
        for meta in verified_evs:
            if meta.get("kind") == "source_quote":
                for gq in meta.get("quantities", ()):
                    if row_ents and gq.clause_entities and not (row_ents & gq.clause_entities):
                        return False
                    if row_vals and not any(numbers_match(gq.value, rv, allow_rounding=False) for rv in row_vals):
                        return False
    return True


def _trends_compatible(claim_trends: set[str], verified_evs: list[dict[str, Any]]) -> bool:
    if not claim_trends:
        return True
    ev_trends: set[str] = set()
    for meta in verified_evs:
        ev_trends.update(_extract_trend_directions(str(meta.get("text") or "")))
        comp = meta.get("comp")
        if comp is not None and comp.direction:
            if comp.direction in {"higher", "after"}:
                ev_trends.add("up")
            elif comp.direction in {"lower", "before"}:
                ev_trends.add("down")
    if not ev_trends:
        return False
    return bool(claim_trends & ev_trends)


def _check_phrase_quantities_grounded(
    phrase: str,
    ev_quantities: list[SourceQuantity],
    *,
    required_entities: frozenset[str] = frozenset(),
) -> tuple[str | None, list[SourceQuantity]]:
    matched_qs: list[SourceQuantity] = []
    phrase_quants = [q for q in extract_quantities(phrase) if not q.idiomatic]
    covered: list[tuple[int, int]] = []
    for q in phrase_quants:
        covered.append((q.start, q.end))
        if not ev_quantities:
            return "unverified_number_in_phrase", []
        hit = _matches_grounded_quantity(
            q.value, q.unit, q.kind, ev_quantities, required_entities=required_entities
        )
        if hit is None:
            if q.kind == "currency" and any(eq.kind == "currency" and eq.unit != q.unit for eq in ev_quantities):
                return "currency_mismatch_in_ja_phrase", []
            return "number_mismatch_in_ja_phrase", []
        matched_qs.append(hit)
    norm_phrase = unicodedata.normalize("NFKC", phrase)
    for match in re.finditer(r"[+\-]?\d+(?:,\d{3})*(?:\.\d+)?", norm_phrase):
        s, e = match.start(), match.end()
        if any(cs <= s and e <= ce for cs, ce in covered):
            continue
        if _ORDINAL_LABEL_PREFIX_RE.search(norm_phrase[:s]):
            continue
        try:
            bare_val = Decimal(match.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        if not ev_quantities:
            return "unverified_bare_number_in_phrase", []
        hit = _matches_grounded_quantity(
            bare_val, "", "number", ev_quantities, required_entities=required_entities
        )
        if hit is None:
            return "number_mismatch_in_ja_phrase", []
        matched_qs.append(hit)
    return None, matched_qs


def verify_decision_card(
    raw_card: Any,
    sheet: VerifiedSheet,
    user_text: str,
    material_text: str,
) -> VerifiedCard:
    """Strictly verify every decision-card item against source spans, verified cells, and local math."""
    user_norm = _normalize_newlines(user_text)
    mat_norm = _normalize_newlines(material_text)
    full_user_qs = extract_source_quantities(user_norm, "user")
    full_mat_qs = extract_source_quantities(mat_norm, "material")
    dropped: list[dict[str, Any]] = []
    card_verified_quantities: list[dict[str, Any]] = []

    raw_card_dict = raw_card if isinstance(raw_card, dict) else {}

    raw_emo = raw_card_dict.get("user_emotion")
    verified_emo: dict[str, Any] = {"present": False, "quote": "", "ja_note": ""}
    if isinstance(raw_emo, dict) and raw_emo.get("present") is True:
        emo_quote = _normalize_newlines(str(raw_emo.get("quote") or ""))
        emo_note = str(raw_emo.get("ja_note") or "").strip()
        if emo_quote and emo_quote in user_norm and not _has_simplified_han(emo_note):
            verified_emo = {"present": True, "quote": emo_quote, "ja_note": emo_note}
        else:
            dropped.append({"section": "user_emotion", "id": "user_emotion", "reason": "emotion_quote_unverified"})

    verified_facts: list[dict[str, Any]] = []
    raw_facts = raw_card_dict.get("facts")
    if isinstance(raw_facts, list):
        for idx, item in enumerate(raw_facts, 1):
            if not isinstance(item, dict):
                dropped.append({"section": "facts", "id": f"F{idx}", "reason": "invalid_fact_object"})
                continue
            fid = str(item.get("id") or f"F{idx}").strip()
            ja_phrase = str(item.get("ja_phrase") or "").strip()
            if not ja_phrase:
                dropped.append({"section": "facts", "id": fid, "reason": "empty_ja_phrase"})
                continue
            if _has_simplified_han(ja_phrase):
                dropped.append({"section": "facts", "id": fid, "reason": "simplified_han_in_ja_phrase"})
                continue
            ev_list = item.get("evidence")
            if isinstance(ev_list, dict):
                ev_list = [ev_list]
            if not isinstance(ev_list, list) or not ev_list:
                dropped.append({"section": "facts", "id": fid, "reason": "missing_evidence"})
                continue

            ev_ok = True
            ev_err: str | None = None
            verified_evs: list[dict[str, Any]] = []
            for ev in ev_list:
                ok, err, meta = _verify_single_evidence(
                    ev,
                    sheet=sheet,
                    user_norm=user_norm,
                    mat_norm=mat_norm,
                    full_user_qs=full_user_qs,
                    full_mat_qs=full_mat_qs,
                )
                if not ok:
                    ev_ok, ev_err = False, err
                    break
                verified_evs.append(meta)
            if not ev_ok:
                dropped.append({"section": "facts", "id": fid, "reason": ev_err or "evidence_failed"})
                continue

            line_ref = item.get("sheet_line_ref")
            resolved_line: int | None = None
            if line_ref is not None and str(line_ref).strip() != "":
                resolved_line = sheet.resolve_line_ref(line_ref)
                if resolved_line is None:
                    dropped.append({"section": "facts", "id": fid, "reason": "nonexistent_line"})
                    continue
            else:
                for meta in verified_evs:
                    if meta.get("line") is not None:
                        resolved_line = meta["line"]
                        break

            if not _evidence_matches_target_line(resolved_line, verified_evs, sheet):
                dropped.append({"section": "facts", "id": fid, "reason": "evidence_line_mismatch"})
                continue

            ev_quantities: list[SourceQuantity] = [q for meta in verified_evs for q in meta.get("quantities", ())]
            ev_units = {q.unit for q in ev_quantities if q.unit}
            ev_comps = [meta["comp"] for meta in verified_evs if "comp" in meta]

            subject = str(item.get("subject") or "").strip() or None
            claim_ents = extract_clause_entities(f"{subject or ''} {ja_phrase}")
            if subject:
                subj_ents = _entities_in_text(subject)
                if subj_ents:
                    line_ents = _entities_in_text(sheet.lines[resolved_line - 1].text) if resolved_line else set()
                    ev_clause_ents = {ent for gq in ev_quantities for ent in gq.clause_entities}
                    ev_text_ents = ev_clause_ents or {
                        ent
                        for meta in verified_evs
                        for ent in _entities_in_text(str(meta.get("text") or ""))
                    }
                    ref_ents = line_ents | ev_text_ents
                    if ref_ents and not (subj_ents & ref_ents):
                        dropped.append({"section": "facts", "id": fid, "reason": "subject_entity_mismatch"})
                        continue

            raw_val = item.get("value")
            raw_unit = str(item.get("unit") or "").strip()
            parsed_val: Decimal | None = None
            matched_val_q: SourceQuantity | None = None
            if raw_val is not None and str(raw_val).strip() != "":
                raw_val_s = str(raw_val).strip()
                clock_min = _parse_clock_minutes(raw_val_s)
                if clock_min is not None:
                    parsed_val = clock_min
                    if not raw_unit:
                        raw_unit = ":"
                else:
                    parsed_val = parse_japanese_number(raw_val_s)
                if parsed_val is None:
                    val_quants = extract_quantities(raw_val_s)
                    if len(val_quants) == 1:
                        parsed_val = val_quants[0].value
                        if not raw_unit:
                            raw_unit = val_quants[0].raw_unit
                if parsed_val is not None:
                    u_canon, u_kind = ("clock_min", "clock") if clock_min is not None else canonical_unit(raw_unit)
                    matched_val_q = _matches_grounded_quantity(
                        parsed_val, u_canon, u_kind, ev_quantities, required_entities=claim_ents
                    )
                    if matched_val_q is None:
                        dropped.append({"section": "facts", "id": fid, "reason": "value_mismatch"})
                        continue
                else:
                    ev_texts = [
                        meta.get("quote") or meta.get("cell") or meta.get("text") or ""
                        for meta in verified_evs
                    ]
                    if not any(raw_val_s in txt for txt in ev_texts if txt):
                        dropped.append({"section": "facts", "id": fid, "reason": "unparseable_fact_value"})
                        continue

            unit_canon, unit_kind = ("clock_min", "clock") if (raw_unit == ":" and parsed_val is not None) else canonical_unit(raw_unit)
            if unit_canon:
                if ev_units and unit_canon not in ev_units:
                    dropped.append({"section": "facts", "id": fid, "reason": "unit_or_currency_mismatch"})
                    continue
                if unit_kind == "currency" and unit_canon not in ev_units:
                    dropped.append({"section": "facts", "id": fid, "reason": "currency_unverified"})
                    continue

            claimed_dir = str(item.get("direction") or "").strip() or None
            if claimed_dir:
                comp_dirs = [c.direction for c in ev_comps if c.direction]
                if not comp_dirs:
                    sheet_dirs = {c.direction for c in sheet.computations.values() if c.direction}
                    if len(sheet_dirs) == 1:
                        comp_dirs = list(sheet_dirs)
                if not comp_dirs or not any(_direction_compatible(claimed_dir, cd) for cd in comp_dirs):
                    dropped.append({"section": "facts", "id": fid, "reason": "direction_mismatch"})
                    continue

            phrase_err, phrase_matched_qs = _check_phrase_quantities_grounded(
                ja_phrase, ev_quantities, required_entities=claim_ents
            )
            if phrase_err:
                dropped.append({"section": "facts", "id": fid, "reason": phrase_err})
                continue

            fact_qs = list(dict.fromkeys([*([matched_val_q] if matched_val_q else []), *phrase_matched_qs, *ev_quantities]))
            for gq in fact_qs:
                card_verified_quantities.append({
                    "value": str(gq.value),
                    "unit": gq.unit,
                    "unit_kind": gq.kind,
                    "raw_unit": gq.raw_unit or gq.unit,
                    "allow_rounding": gq.allow_rounding,
                    "source": gq.source,
                    "start": gq.start,
                    "end": gq.end,
                    "direction": claimed_dir or (ev_comps[0].direction if ev_comps else None),
                    "subject": subject,
                    "sheet_line": resolved_line,
                    "clause_entities": sorted(gq.clause_entities),
                })

            verified_facts.append({
                "id": fid,
                "ja_phrase": ja_phrase,
                "value": str(parsed_val) if parsed_val is not None else (
                    str(ev_comps[0].computed_value) if ev_comps and ev_comps[0].computed_value is not None else None
                ),
                "unit": unit_canon or (matched_val_q.unit if matched_val_q else (next(iter(ev_units)) if len(ev_units) == 1 else "")),
                "raw_unit": raw_unit or (matched_val_q.raw_unit if matched_val_q else (ev_comps[0].raw_unit if ev_comps else "")),
                "direction": claimed_dir or (ev_comps[0].direction if ev_comps else None),
                "subject": subject,
                "sheet_line": resolved_line,
                "evidence_kinds": [meta["kind"] for meta in verified_evs],
                "allowed_numbers": [str(q.value) for q in fact_qs],
            })

    verified_critiques: list[dict[str, Any]] = []
    raw_critiques = raw_card_dict.get("critique_points")
    if isinstance(raw_critiques, list):
        for idx, item in enumerate(raw_critiques, 1):
            if not isinstance(item, dict):
                dropped.append({"section": "critique_points", "id": f"K{idx}", "reason": "invalid_critique_object"})
                continue
            kid = str(item.get("id") or f"K{idx}").strip()
            ja_point = str(item.get("ja_point") or "").strip()
            if not ja_point:
                dropped.append({"section": "critique_points", "id": kid, "reason": "empty_ja_point"})
                continue
            if _has_simplified_han(ja_point):
                dropped.append({"section": "critique_points", "id": kid, "reason": "simplified_han_in_ja_point"})
                continue
            ev_list = item.get("evidence")
            if isinstance(ev_list, dict):
                ev_list = [ev_list]
            if not isinstance(ev_list, list) or not ev_list:
                dropped.append({"section": "critique_points", "id": kid, "reason": "critique_missing_evidence"})
                continue
            ev_ok = True
            ev_err = None
            verified_evs = []
            for ev in ev_list:
                ok, err, meta = _verify_single_evidence(
                    ev,
                    sheet=sheet,
                    user_norm=user_norm,
                    mat_norm=mat_norm,
                    full_user_qs=full_user_qs,
                    full_mat_qs=full_mat_qs,
                )
                if not ok:
                    ev_ok, ev_err = False, err
                    break
                verified_evs.append(meta)
            if not ev_ok:
                dropped.append({"section": "critique_points", "id": kid, "reason": ev_err or "evidence_failed"})
                continue

            line_ref = item.get("sheet_line_ref")
            resolved_line = sheet.resolve_line_ref(line_ref) if line_ref is not None and str(line_ref).strip() != "" else None
            if line_ref is not None and str(line_ref).strip() != "" and resolved_line is None:
                dropped.append({"section": "critique_points", "id": kid, "reason": "nonexistent_line"})
                continue
            if resolved_line is None:
                for meta in verified_evs:
                    if meta.get("line") is not None:
                        resolved_line = meta["line"]
                        break
            if resolved_line is None:
                dropped.append({"section": "critique_points", "id": kid, "reason": "critique_missing_valid_line"})
                continue

            if not _evidence_matches_target_line(resolved_line, verified_evs, sheet):
                dropped.append({"section": "critique_points", "id": kid, "reason": "critique_evidence_line_mismatch"})
                continue

            point_trends = _extract_trend_directions(ja_point)
            if point_trends and not _trends_compatible(point_trends, verified_evs):
                dropped.append({"section": "critique_points", "id": kid, "reason": "critique_direction_mismatch"})
                continue

            ev_quantities = [q for meta in verified_evs for q in meta.get("quantities", ())]
            point_ents = extract_clause_entities(ja_point)
            point_err, point_matched_qs = _check_phrase_quantities_grounded(
                ja_point, ev_quantities, required_entities=point_ents
            )
            if point_err:
                dropped.append({"section": "critique_points", "id": kid, "reason": f"critique_{point_err}"})
                continue

            for gq in point_matched_qs:
                card_verified_quantities.append({
                    "value": str(gq.value),
                    "unit": gq.unit,
                    "unit_kind": gq.kind,
                    "raw_unit": gq.raw_unit or gq.unit,
                    "allow_rounding": gq.allow_rounding,
                    "source": gq.source,
                    "start": gq.start,
                    "end": gq.end,
                    "direction": None,
                    "subject": None,
                    "sheet_line": resolved_line,
                    "clause_entities": sorted(gq.clause_entities),
                })

            verified_critiques.append({
                "id": kid,
                "ja_point": ja_point,
                "target": str(item.get("target") or "").strip() or None,
                "sheet_line": resolved_line,
                "evidence_kinds": [meta["kind"] for meta in verified_evs],
                "allowed_numbers": [str(q.value) for q in point_matched_qs],
            })

    verified_glossary: list[dict[str, str]] = []
    raw_glossary = raw_card_dict.get("ja_glossary")
    if isinstance(raw_glossary, list):
        for idx, item in enumerate(raw_glossary, 1):
            if not isinstance(item, dict):
                continue
            zh = str(item.get("zh") or "").strip()
            ja = str(item.get("ja") or "").strip()
            if not zh or not ja:
                continue
            if zh not in user_norm and zh not in mat_norm:
                dropped.append({"section": "ja_glossary", "id": f"G{idx}", "reason": "glossary_zh_not_in_source"})
                continue
            if _has_simplified_han(ja):
                dropped.append({"section": "ja_glossary", "id": f"G{idx}", "reason": "simplified_han_in_glossary"})
                continue
            verified_glossary.append({"zh": zh, "ja": ja})

    for comp in sheet.computations.values():
        if comp.computed_value is not None:
            card_verified_quantities.append({
                "value": str(comp.computed_value),
                "unit": comp.unit,
                "unit_kind": comp.unit_kind or "number",
                "raw_unit": comp.raw_unit or comp.unit,
                "allow_rounding": comp.allow_rounding,
                "source": f"computation:{comp.comp_id}",
                "start": 0,
                "end": 0,
                "direction": comp.direction,
                "subject": comp.label,
                "sheet_line": None,
            })

    pointable_catalog = tuple(
        {
            "line": item.line,
            "row_id": item.row_id,
            "kind": item.kind,
        }
        for item in sheet.lines
        if item.pointable
    )
    return VerifiedCard(
        user_emotion=verified_emo,
        facts=tuple(verified_facts),
        critique_points=tuple(verified_critiques),
        ja_glossary=tuple(verified_glossary),
        computations=dict(sheet.computations),
        pointable_line_catalog=pointable_catalog,
        dropped_entries=tuple(dropped),
        verified=True,
        verified_quantities=tuple(card_verified_quantities),
    )


def parse_workshop_json(raw_text: str) -> dict[str, Any] | None:
    """Parse workshop JSON payload, tolerating optional outer markdown code fences."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[^\n]*\n?", "", text, count=1)
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None
