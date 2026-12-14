"""Per-sentence exit checks, markup interception, and line-pointer verification for [610]."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Any
import unicodedata

from pilot610_numbers import SpokenQuantity, extract_numbers_from_text, extract_quantities, numbers_match
from pilot610_sheet import VerifiedCard, VerifiedSheet
from speech_purity import _load_lexicon, _matches_chinese_source, analyze_speech
from tracks import KANA, SPOKEN_MARKUP, VALID_EMOTIONS, contains_control

_REF_TAG_RE = re.compile(r"\[\[REF:([^\]]*)\]\]")
_TRAILING_PUNCT_RE = re.compile(r"^[。！？!?、」』）)]+")
_PUNCT_ONLY_RE = re.compile(r"^[\s。！？!?、・…「」『』（）()]+$")
_PARTIAL_REF_RE = re.compile(r"\[\[REF\b|\[\[/?AMADEUS|\[\[NEED_|\[\[NO_", re.IGNORECASE)
_EMO_HEAD_RE = re.compile(r"^\s*\[EMO:([a-z_]+)\]\s*", re.IGNORECASE)
_EMO_ANY_RE = re.compile(r"\[EMO[:=]", re.IGNORECASE)

_TABLE_SEP_RE = re.compile(r"(?m)^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_PIPED_LINE_RE = re.compile(r"^\s*\|.*\|.*$")
_CODE_FENCE_RE = re.compile(r"(?m)^\s*```")

_EMPTY_DEIXIS_RE = re.compile(
    r"(?:ここ(?:を|だけ)?見て|ここみて|横の(?:表|シート|資料)を(?:見て|確認)|"
    r"右の(?:表|シート|資料)を(?:見て|確認)|下の(?:表|コード|リスト)を(?:見て|確認)|"
    r"(?:表|シート)にまとめた(?:から|ので)?(?:見て|確認して)|そちらを(?:見て|確認))"
)

_CODE_SYNTAX_IN_SPEECH_RE = re.compile(
    r"(?:\b(?:Get|Set|Where|Select|ForEach|Sort|Measure|Format|Out|New|Remove|Test)-[A-Z][A-Za-z]+\b"
    r"|(?:^|[\s「（(])-(?:Path|Filter|File|Recurse|Directory|Name|Force|Depth|ErrorAction|Property|Descending|First|Last)\b"
    r"|(?:^|\s)--[a-z][a-z0-9-]{2,}\b"
    r"|\$_"
    r"|\*\.[a-z0-9]{1,5}\b"
    r"|\bdef\s+[a-z_][a-z0-9_]*\s*\("
    r"|\.(?:LastWriteTime|FullName|CreationTime|Date)\b"
    r"|ゲットチャイルドアイテム|ウェアオブジェクト|セレクトオブジェクト|フォーイーチオブジェクト|ゲットデート)"
)

_NEGATION_RE = re.compile(
    r"(?:ではな|じゃな|なく|無理|できな|できませ|超え|過ぎ|有料|かか[りっ]|対象外|アウト|間に合わ|足りな|不足|違[うい]|不可|厳し|難し)"
)
_PM_CLOCK_RE = re.compile(r"(?:午後|夕方|夜|晩)の?(?:[一二三四五六七八九十0-9０-９]{1,2})時")

_ENTITY_GROUPS = (
    (("A組", "Ａ組", "A组"), "group_a"),
    (("B組", "Ｂ組", "B组"), "group_b"),
    (("C組", "Ｃ組", "C组"), "group_c"),
    (("方案甲", "甲案", "甲款"), "opt_jia"),
    (("方案乙", "乙案", "乙款"), "opt_yi"),
    (("方案丙", "丙案", "丙款"), "opt_bing"),
)


@dataclass(frozen=True)
class ParsedSentence:
    index: int
    text: str
    requested_line: int | None
    raw_ref: str | None = None
    ref_malformed: bool = False


@dataclass(frozen=True)
class ParsedSpeakerReply:
    emotion: str | None
    has_valid_emo: bool
    sentences: tuple[ParsedSentence, ...]
    protocol_issues: tuple[str, ...]


@dataclass(frozen=True)
class ExitCheckResult:
    passed: bool
    reasons: tuple[str, ...]
    purity_flags: tuple[str, ...]
    dump_spans: tuple[str, ...]
    card_mismatches: tuple[str, ...]
    empty_deixis: tuple[str, ...]
    code_syntax: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reasons": list(self.reasons),
            "purity_flags": list(self.purity_flags),
            "dump_spans": list(self.dump_spans),
            "card_mismatches": list(self.card_mismatches),
            "empty_deixis": list(self.empty_deixis),
            "code_syntax": list(self.code_syntax),
        }


@dataclass(frozen=True)
class PointerDecision:
    sentence_index: int
    requested_line: int | None
    accepted_line: int | None
    valid: bool
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "requested_line": self.requested_line,
            "accepted_line": self.accepted_line,
            "valid": self.valid,
            "reason": self.reason,
        }


def contains_table_or_code(text: str) -> bool:
    """Detect Markdown tables, fenced code blocks, or sheet controls before publishing chat."""
    if not text:
        return False
    normalized = text.replace("\r\n", "\n")
    if _CODE_FENCE_RE.search(normalized) or "```" in normalized:
        return True
    if _TABLE_SEP_RE.search(normalized):
        return True
    if contains_control(normalized):
        return True
    consecutive_piped = 0
    for line in normalized.splitlines():
        if _PIPED_LINE_RE.match(line) and line.count("|") >= 2:
            consecutive_piped += 1
            if consecutive_piped >= 2:
                return True
        else:
            consecutive_piped = 0
    return False


def strip_control_prefix_for_visible_check(text: str) -> str:
    """Return spoken content after leading [EMO:...] and before any partial control marker."""
    from app.domain.emotion_tags import EmotionTagFilter

    stripped = EmotionTagFilter().feed(text or "")
    cut = _PARTIAL_REF_RE.search(stripped)
    if cut:
        stripped = stripped[: cut.start()]
    return stripped.lstrip()


def parse_speaker_sentences(raw_text: str) -> ParsedSpeakerReply:
    """Parse [EMO:...] header, sentences, and optional [[REF:line]] tags cleanly."""
    normalized = (raw_text or "").replace("\r\n", "\n").strip()
    protocol_issues: list[str] = []
    emo_match = _EMO_HEAD_RE.match(normalized)
    emotion = emo_match.group(1).casefold() if emo_match else None
    has_valid_emo = bool(emotion and emotion in VALID_EMOTIONS)
    body = normalized[emo_match.end() :] if emo_match else normalized

    if _EMO_ANY_RE.search(body):
        protocol_issues.append("emo_in_body")
    if contains_control(body):
        protocol_issues.append("control_in_speech")

    raw_chunks: list[str] = []
    for line in body.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        pos = 0
        for match in _REF_TAG_RE.finditer(cleaned):
            end = match.end()
            punct = _TRAILING_PUNCT_RE.match(cleaned[end:])
            if punct:
                end += punct.end()
            seg = cleaned[pos:end].strip()
            if seg:
                raw_chunks.append(seg)
            pos = end
        tail = cleaned[pos:].strip()
        if tail:
            raw_chunks.append(tail)

    sentences: list[ParsedSentence] = []
    for chunk in raw_chunks:
        tags = list(_REF_TAG_RE.finditer(chunk))
        requested_line: int | None = None
        raw_ref: str | None = None
        ref_malformed = False
        if tags:
            raw_ref = tags[-1].group(1).strip()
            if raw_ref.casefold() in {"", "none", "null", "-"}:
                requested_line = None
            elif re.fullmatch(r"-?\d+", raw_ref):
                requested_line = int(raw_ref)
            else:
                ref_malformed = True
            text = _REF_TAG_RE.sub("", chunk).strip()
        else:
            text = chunk.strip()
        if _PARTIAL_REF_RE.search(text):
            protocol_issues.append("partial_ref_in_speech")
            text = _PARTIAL_REF_RE.split(text, maxsplit=1)[0].strip()
        if not text:
            continue
        if _PUNCT_ONLY_RE.fullmatch(text):
            if sentences:
                prev = sentences[-1]
                sentences[-1] = ParsedSentence(
                    index=prev.index,
                    text=prev.text + text,
                    requested_line=prev.requested_line,
                    raw_ref=prev.raw_ref,
                    ref_malformed=prev.ref_malformed,
                )
            continue
        sentences.append(ParsedSentence(
            index=len(sentences),
            text=text,
            requested_line=requested_line,
            raw_ref=raw_ref,
            ref_malformed=ref_malformed,
        ))

    if not sentences:
        protocol_issues.append("no_spoken_japanese")
    return ParsedSpeakerReply(
        emotion=emotion,
        has_valid_emo=has_valid_emo,
        sentences=tuple(sentences),
        protocol_issues=tuple(dict.fromkeys(protocol_issues)),
    )


def detect_number_unit_dump(sentence: str) -> tuple[str, ...]:
    """Catch 4+ quantities in one sentence or 3+ consecutive same-kind numeral+unit runs."""
    quantities = [
        q for q in extract_quantities(sentence)
        if not q.idiomatic and q.kind in {"currency", "duration", "temp", "length", "freq", "power", "res", "ratio", "count"}
    ]
    if len(quantities) < 3:
        return ()
    if len(quantities) >= 4:
        return tuple(q.raw for q in quantities)
    by_kind: dict[str, list[SpokenQuantity]] = {}
    for q in quantities:
        by_kind.setdefault(q.kind, []).append(q)
    for group in by_kind.values():
        if len(group) < 3:
            continue
        run: list[SpokenQuantity] = [group[0]]
        for current in group[1:]:
            if current.start - run[-1].end <= 28:
                run.append(current)
                if len(run) >= 3:
                    return tuple(q.raw for q in run)
            else:
                run = [current]
    return ()


def detect_empty_deixis(sentence: str) -> tuple[str, ...]:
    return tuple(match.group(0) for match in _EMPTY_DEIXIS_RE.finditer(sentence or ""))


def detect_code_syntax_in_speech(sentence: str) -> tuple[str, ...]:
    return tuple(match.group(0).strip() for match in _CODE_SYNTAX_IN_SPEECH_RE.finditer(sentence or ""))


def _unknown_compound_from_source(term: str, source_text: str) -> bool:
    if not source_text:
        return True
    lex = _load_lexicon()
    if _matches_chinese_source(term, source_text, lex):
        return True
    if len(term) > 5:
        for size in (4, 3, 2):
            for idx in range(len(term) - size + 1):
                if _matches_chinese_source(term[idx : idx + size], source_text, lex):
                    return True
    return False


def _collect_verified_catalog(verified_card: VerifiedCard, sheet: VerifiedSheet | None) -> tuple[
    list[tuple[Decimal, str, str]], set[str], set[Decimal]
]:
    typed_vals: list[tuple[Decimal, str, str]] = []
    currencies: set[str] = set()
    all_nums: set[Decimal] = set()

    for comp in verified_card.computations.values():
        if comp.computed_value is not None:
            typed_vals.append((comp.computed_value, comp.unit, comp.unit_kind))
            all_nums.add(comp.computed_value)
            all_nums.add(abs(comp.computed_value))
            if comp.unit_kind == "currency" and comp.unit:
                currencies.add(comp.unit)
        for op in comp.operands:
            val_raw = str(op.get("value") or "")
            for num in extract_numbers_from_text(val_raw):
                all_nums.add(num)
            for qty in extract_quantities(f"{val_raw}{op.get('unit') or ''}"):
                typed_vals.append((qty.value, qty.unit, qty.kind))
                all_nums.add(qty.value)
                if qty.kind == "currency":
                    currencies.add(qty.unit)

    for fact in verified_card.facts:
        for num_s in fact.get("allowed_numbers") or ():
            try:
                all_nums.add(Decimal(num_s))
            except InvalidOperation:
                pass
        val_s = fact.get("value")
        unit_s = fact.get("unit") or ""
        if val_s is not None:
            try:
                dec = Decimal(str(val_s))
                all_nums.add(dec)
                all_nums.add(abs(dec))
                if unit_s:
                    kind = "currency" if unit_s in {"CNY", "JPY", "USD"} else "other"
                    typed_vals.append((dec, unit_s, kind))
                    if kind == "currency":
                        currencies.add(unit_s)
            except InvalidOperation:
                pass
        for qty in extract_quantities(fact.get("ja_phrase") or ""):
            typed_vals.append((qty.value, qty.unit, qty.kind))
            all_nums.add(qty.value)
            if qty.kind == "currency":
                currencies.add(qty.unit)

    if sheet is not None:
        for line in sheet.lines:
            if not line.pointable:
                continue
            for qty in extract_quantities(line.text):
                typed_vals.append((qty.value, qty.unit, qty.kind))
                all_nums.add(qty.value)
                if qty.kind == "currency":
                    currencies.add(qty.unit)
            for num in extract_numbers_from_text(line.text):
                all_nums.add(num)
                all_nums.add(abs(num))

    return typed_vals, currencies, all_nums


def _adjust_pm_clock(sentence: str, qty: SpokenQuantity) -> list[Decimal]:
    candidates = [qty.value]
    if qty.unit == "clock_min" and Decimal(60) <= qty.value <= Decimal(720):
        window = sentence[max(0, qty.start - 4) : qty.end]
        if _PM_CLOCK_RE.search(window):
            candidates.append(qty.value + Decimal(720))
    return candidates


def verify_sentence_against_card(
    sentence: str,
    verified_card: VerifiedCard | None,
    sheet: VerifiedSheet | None = None,
) -> tuple[str, ...]:
    """Cross-check spoken numbers, units, currency, and comparison direction against VerifiedCard."""
    if verified_card is None:
        return ()
    mismatches: list[str] = []
    typed_vals, verified_currencies, all_nums = _collect_verified_catalog(verified_card, sheet)
    spoken = [q for q in extract_quantities(sentence) if not q.idiomatic]

    for qty in spoken:
        if qty.kind == "currency" and verified_currencies and qty.unit not in verified_currencies:
            mismatches.append(f"currency_mismatch:{qty.raw}({qty.unit}!=expected:{sorted(verified_currencies)})")
            continue

        if qty.kind in {"currency", "duration", "temp", "length", "freq", "power", "clock"}:
            candidates = _adjust_pm_clock(sentence, qty)
            same_unit_vals = [v for v, u, _ in typed_vals if u == qty.unit]
            if same_unit_vals:
                if not any(numbers_match(c, v, allow_rounding=True) for c in candidates for v in same_unit_vals):
                    if any(numbers_match(c, v, allow_rounding=True) for c in candidates for v, _, _ in typed_vals):
                        mismatches.append(f"unit_mismatch:{qty.raw}")
                    else:
                        mismatches.append(f"number_mismatch:{qty.raw}")
            elif typed_vals or all_nums:
                if any(numbers_match(c, v, allow_rounding=True) for c in candidates for v in all_nums):
                    same_kind_units = {u for _, u, k in typed_vals if k == qty.kind and u != qty.unit}
                    if same_kind_units:
                        mismatches.append(f"unit_mismatch:{qty.raw}")
                elif qty.kind in {"currency", "temp", "length", "freq", "power"} or qty.unit == "ms":
                    mismatches.append(f"unverified_number:{qty.raw}")

    if "一分の一" in sentence and all_nums and not any(numbers_match(Decimal(1), n, allow_rounding=False) for n in all_nums):
        mismatches.append("number_mismatch:一分の一")

    has_negation = bool(_NEGATION_RE.search(sentence))
    for fact in verified_card.facts:
        direction = (fact.get("direction") or "").strip().casefold()
        if not direction:
            continue
        if direction in {"over_deadline", "after", "paid"}:
            if re.search(r"無料(?:です|だ|よ|わ|で預け|になる|範囲内)|時間内(?:です|だ|よ|わ)", sentence) and not has_negation:
                mismatches.append(f"direction_mismatch:{fact['id']}:claimed_free_when_{direction}")
        elif direction in {"before_open", "conflict"}:
            if re.search(r"そのまま間に合|問題なく(?:開け|進め)", sentence) and not has_negation:
                mismatches.append(f"direction_mismatch:{fact['id']}:missed_{direction}")
        elif direction == "higher":
            subject = fact.get("subject") or ""
            if subject and subject in sentence and re.search(r"(?:一番安い|最安|低い|下回)", sentence) and not has_negation:
                mismatches.append(f"direction_mismatch:{fact['id']}:reversed_higher")
        elif direction == "lower":
            subject = fact.get("subject") or ""
            if subject and subject in sentence and re.search(r"(?:一番高い|最高値|上回)", sentence) and not has_negation:
                mismatches.append(f"direction_mismatch:{fact['id']}:reversed_lower")

    return tuple(dict.fromkeys(mismatches))


def check_exit_sentence(
    sentence: str,
    source_text: str,
    verified_card: VerifiedCard | None = None,
    sheet: VerifiedSheet | None = None,
) -> ExitCheckResult:
    """Run all three pre-publish exit checks on a single spoken sentence."""
    reasons: list[str] = []
    if not sentence or not KANA.search(sentence):
        reasons.append("no_spoken_japanese")
    if SPOKEN_MARKUP.search(sentence) or contains_table_or_code(sentence):
        reasons.append("markup_in_speech")
    if _EMO_ANY_RE.search(sentence) or _PARTIAL_REF_RE.search(sentence) or contains_control(sentence):
        reasons.append("control_in_speech")

    purity = analyze_speech(sentence, source_text)
    flagged_purity: list[str] = []
    for item in purity.sentences:
        flagged_purity.extend(item.non_jp_han)
        flagged_purity.extend(item.false_friends)
        for tok in item.unknown_han_compounds:
            if _unknown_compound_from_source(tok, source_text):
                flagged_purity.append(tok)
        if item.chinese_only_sentence and not flagged_purity:
            flagged_purity.append(item.text)
    purity_flags = tuple(dict.fromkeys(flagged_purity))
    if purity_flags:
        reasons.append("chinese_mixing")

    code_syntax = detect_code_syntax_in_speech(sentence)
    if code_syntax:
        reasons.append("code_syntax_in_speech")

    dump_spans = detect_number_unit_dump(sentence)
    if dump_spans:
        reasons.append("number_unit_dump")

    card_mismatches = verify_sentence_against_card(sentence, verified_card, sheet)
    if card_mismatches:
        reasons.append("card_mismatch")

    empty_deixis = detect_empty_deixis(sentence)
    if empty_deixis:
        reasons.append("empty_deixis")

    return ExitCheckResult(
        passed=not reasons,
        reasons=tuple(dict.fromkeys(reasons)),
        purity_flags=purity_flags,
        dump_spans=dump_spans,
        card_mismatches=card_mismatches,
        empty_deixis=empty_deixis,
        code_syntax=code_syntax,
    )


def _entities_in_text(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKC", text or "")
    found: set[str] = set()
    for variants, canonical in _ENTITY_GROUPS:
        if any(v in text or unicodedata.normalize("NFKC", v) in norm for v in variants):
            found.add(canonical)
    return found


def verify_pointer(
    sentence_index: int,
    sentence_text: str,
    requested_line: int | None,
    verified_card: VerifiedCard | None,
    sheet: VerifiedSheet | None,
    *,
    ref_malformed: bool = False,
) -> PointerDecision:
    """Block any pointer targeting a nonexistent, unpointable, or unsupporting sheet line."""
    if ref_malformed:
        return PointerDecision(sentence_index, requested_line, None, False, "pointer_malformed")
    if requested_line is None:
        return PointerDecision(sentence_index, None, None, True, None)
    if sheet is None or not sheet.lines:
        return PointerDecision(sentence_index, requested_line, None, False, "pointer_without_sheet")
    if requested_line < 1 or requested_line > len(sheet.lines):
        return PointerDecision(sentence_index, requested_line, None, False, "pointer_nonexistent")
    target = sheet.lines[requested_line - 1]
    if not target.pointable:
        return PointerDecision(sentence_index, requested_line, None, False, "pointer_unpointable")

    sent_entities = _entities_in_text(sentence_text)
    if sent_entities and sheet.kind == "table":
        target_entities = _entities_in_text(target.text)
        other_row_entities = {
            ent
            for line in sheet.lines
            if line.pointable and line.line != requested_line
            for ent in _entities_in_text(line.text)
        }
        if not (sent_entities & target_entities) and (sent_entities & other_row_entities):
            return PointerDecision(sentence_index, requested_line, None, False, "pointer_unsupported_entity")

    if sheet.kind == "table" and target.kind == "row":
        target_nums = set(extract_numbers_from_text(target.text))
        card_linked_lines = set()
        if verified_card is not None:
            for item in (*verified_card.facts, *verified_card.critique_points):
                if item.get("sheet_line") == requested_line:
                    card_linked_lines.add(requested_line)
                    for n in item.get("allowed_numbers") or ():
                        try:
                            target_nums.add(Decimal(n))
                        except InvalidOperation:
                            pass
                    if item.get("value") is not None:
                        try:
                            target_nums.add(Decimal(str(item["value"])))
                        except InvalidOperation:
                            pass
        sent_quants = [q for q in extract_quantities(sentence_text) if not q.idiomatic and q.kind in {"currency", "temp", "duration", "length", "freq", "power"}]
        if sent_quants and requested_line not in card_linked_lines:
            other_row_nums = {
                n
                for line in sheet.lines
                if line.kind == "row" and line.line != requested_line
                for n in extract_numbers_from_text(line.text)
            }
            matched_target = any(numbers_match(q.value, tn, allow_rounding=True) for q in sent_quants for tn in target_nums)
            matched_other = any(numbers_match(q.value, on, allow_rounding=True) for q in sent_quants for on in other_row_nums)
            if not matched_target and matched_other:
                return PointerDecision(sentence_index, requested_line, None, False, "pointer_unsupported_number")

    return PointerDecision(sentence_index, requested_line, requested_line, True, None)
