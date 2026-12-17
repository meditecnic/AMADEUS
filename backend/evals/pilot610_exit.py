"""Per-sentence exit checks, markup interception, unified splitting, and line-pointer verification for [610]."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Any
import unicodedata

from pilot610_numbers import (
    SpokenQuantity,
    extract_clause_entities,
    extract_numbers_from_text,
    extract_quantities,
    numbers_match,
    parse_japanese_number,
)
from pilot610_sheet import VerifiedCard, VerifiedSheet
from speech_purity import _load_lexicon, _matches_chinese_source, analyze_speech, split_sentences
from tracks import KANA, SPOKEN_MARKUP, VALID_EMOTIONS, contains_control

_REF_TAG_RE = re.compile(r"\[\[REF:([^\]]*)\]\]")
_TRAILING_PUNCT_RE = re.compile(r"^[。！？!?、」』）)]+")
_PUNCT_ONLY_RE = re.compile(r"^[\s。！？!?、・…「」『』（）()]+$")
_SENTENCE_END_CHARS = frozenset("。！？!?")
_PARTIAL_REF_RE = re.compile(r"\[\[REF\b|\[\[/?AMADEUS|\[\[NEED_|\[\[NO_", re.IGNORECASE)
_UNCLOSED_TAG_TAIL_RE = re.compile(r"(?:\[\[?(?:REF|/?AMADEUS|NEED_|NO_)[^\]]*$|\[EMO[^\]]*$)", re.IGNORECASE)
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
    (("方案甲", "甲案", "甲款", "プランA", "A案"), "opt_jia"),
    (("方案乙", "乙案", "乙款", "プランB", "B案"), "opt_yi"),
    (("方案丙", "丙案", "丙款", "プランC", "C案"), "opt_bing"),
)

_CHECKED_QTY_KINDS = frozenset({
    "currency", "duration", "temp", "length", "freq", "power", "clock", "count", "ratio", "res",
})
_STRICT_EXACT_KINDS = frozenset({"currency", "count", "clock"})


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


_TODAY_REF_RE = re.compile(r"(?:今天|今日|当天|本日)")
_ID_LABEL_PREFIX_RE = re.compile(r"(?:番号|编号|ID|Id|id|No\.?|NO\.?|R|L|P|C|F|K|S|N|候補|案|ステップ|ポイント|項目|项目|プラン|v|V)\s*$")
_BARE_KANJI_STAT_RE = re.compile(
    r"(?:合計|総計|平均|差|最大|最小|値|数|結果|答え|数値|スコア|価格|金額|コスト|小計)(?:は|が|も|で|に)?\s*"
    r"(?P<num>[〇零一二三四五六七八九十百千万億兆]+)"
)
_CONTROL_MARKER_RE = re.compile(r"\[\[/?AMADEUS_SHEET\]\]|\[\[NEED_SHEET\]\]|\[\[NO_SHEET\]\]")


@dataclass(frozen=True)
class ExitCheckResult:
    passed: bool
    reasons: tuple[str, ...]
    purity_flags: tuple[str, ...]
    dump_spans: tuple[str, ...]
    card_mismatches: tuple[str, ...]
    empty_deixis: tuple[str, ...]
    code_syntax: tuple[str, ...] = ()
    idiomatic_exemptions: tuple[str, ...] = ()
    derived_time_boundaries: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reasons": list(self.reasons),
            "purity_flags": list(self.purity_flags),
            "dump_spans": list(self.dump_spans),
            "card_mismatches": list(self.card_mismatches),
            "empty_deixis": list(self.empty_deixis),
            "code_syntax": list(self.code_syntax),
            "idiomatic_exemptions": list(self.idiomatic_exemptions),
            "derived_time_boundaries": list(self.derived_time_boundaries),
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


def find_table_or_code_offset(text: str) -> int | None:
    """Return the earliest character offset of a code fence, table, or sheet control marker."""
    if not text:
        return None
    normalized = text.replace("\r\n", "\n")
    candidates: list[int] = []
    fence_idx = normalized.find("```")
    if fence_idx != -1:
        candidates.append(fence_idx)
    sep_match = _TABLE_SEP_RE.search(normalized)
    if sep_match:
        candidates.append(sep_match.start())
    ctrl_match = _CONTROL_MARKER_RE.search(normalized)
    if ctrl_match:
        candidates.append(ctrl_match.start())
    consecutive_piped = 0
    first_piped_offset: int | None = None
    offset = 0
    for line in normalized.splitlines(keepends=True):
        stripped_line = line.rstrip("\n")
        if _PIPED_LINE_RE.match(stripped_line) and stripped_line.count("|") >= 2:
            if consecutive_piped == 0:
                first_piped_offset = offset
            consecutive_piped += 1
            if consecutive_piped >= 2 and first_piped_offset is not None:
                candidates.append(first_piped_offset)
                break
        else:
            consecutive_piped = 0
            first_piped_offset = None
        offset += len(line)
    return min(candidates) if candidates else None


def contains_table_or_code(text: str) -> bool:
    """Detect Markdown tables, fenced code blocks, or sheet controls before publishing chat."""
    return find_table_or_code_offset(text) is not None or contains_control(text or "")


def strip_control_prefix_for_visible_check(text: str) -> str:
    """Return spoken content after leading [EMO:...] and before any partial control marker."""
    from app.domain.emotion_tags import EmotionTagFilter

    stripped = EmotionTagFilter().feed(text or "")
    cut = _PARTIAL_REF_RE.search(stripped)
    if cut:
        stripped = stripped[: cut.start()]
    return stripped.lstrip()


def _split_chunk_into_sentences(
    text: str,
    requested_line: int | None,
    raw_ref: str | None,
    ref_malformed: bool,
) -> list[tuple[str, int | None, str | None, bool]]:
    spans = split_sentences(text)
    if not spans:
        return [(text, requested_line, raw_ref, ref_malformed)]
    parts = [span.text.strip() for span in spans if span.text.strip()]
    if not parts:
        return []
    out: list[tuple[str, int | None, str | None, bool]] = []
    for idx, part in enumerate(parts):
        is_last = idx == len(parts) - 1
        out.append((
            part,
            requested_line if is_last else None,
            raw_ref if is_last else None,
            ref_malformed if is_last else False,
        ))
    return out


def parse_speaker_sentences(raw_text: str) -> ParsedSpeakerReply:
    """Parse [EMO:...] header, true sentence boundaries, and optional [[REF:line]] tags cleanly."""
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
        for sub_text, sub_req, sub_raw_ref, sub_mal in _split_chunk_into_sentences(
            text, requested_line, raw_ref, ref_malformed
        ):
            if _PUNCT_ONLY_RE.fullmatch(sub_text):
                if sentences:
                    prev = sentences[-1]
                    sentences[-1] = ParsedSentence(
                        index=prev.index,
                        text=prev.text + sub_text,
                        requested_line=prev.requested_line,
                        raw_ref=prev.raw_ref,
                        ref_malformed=prev.ref_malformed,
                    )
                continue
            sentences.append(ParsedSentence(
                index=len(sentences),
                text=sub_text,
                requested_line=sub_req,
                raw_ref=sub_raw_ref,
                ref_malformed=sub_mal,
            ))

    if not sentences:
        protocol_issues.append("no_spoken_japanese")
    return ParsedSpeakerReply(
        emotion=emotion,
        has_valid_emo=has_valid_emo,
        sentences=tuple(sentences),
        protocol_issues=tuple(dict.fromkeys(protocol_issues)),
    )


def extract_completed_sentences_incremental(raw_acc: str, *, with_refs: bool = True) -> tuple[ParsedSentence, ...]:
    """Extract only sentences whose boundary is already finalized using the exact same parser."""
    raw = (raw_acc or "").replace("\r\n", "\n")
    if not raw.strip():
        return ()
    if not with_refs:
        visible = strip_control_prefix_for_visible_check(raw)
        if not visible:
            return ()
        spans = split_sentences(visible)
        if not spans:
            return ()
        ends_nl = raw.endswith("\n")
        completed: list[ParsedSentence] = []
        for idx, span in enumerate(spans):
            txt = span.text.strip()
            if not txt:
                continue
            is_last = idx == len(spans) - 1
            if not is_last or ends_nl or txt[-1] in _SENTENCE_END_CHARS:
                completed.append(ParsedSentence(index=len(completed), text=txt, requested_line=None))
        return tuple(completed)

    has_unclosed_tail = bool(_UNCLOSED_TAG_TAIL_RE.search(raw))
    safe_raw = _UNCLOSED_TAG_TAIL_RE.sub("", raw) if has_unclosed_tail else raw
    parsed = parse_speaker_sentences(safe_raw)
    if not parsed.sentences:
        return ()
    ends_nl = raw.endswith("\n")
    last = parsed.sentences[-1]
    last_complete = (
        not has_unclosed_tail
        and (ends_nl or (bool(last.text) and last.text[-1] in _SENTENCE_END_CHARS))
    )
    if last_complete:
        return parsed.sentences
    return parsed.sentences[:-1]


def detect_number_unit_dump(sentence: str) -> tuple[str, ...]:
    """Catch 3+ consecutive numeric quantities with units/currencies regardless of unit kind."""
    quantities = [
        q for q in extract_quantities(sentence)
        if not q.idiomatic and q.kind in _CHECKED_QTY_KINDS
    ]
    if len(quantities) < 3:
        return ()
    run: list[SpokenQuantity] = [quantities[0]]
    for current in quantities[1:]:
        gap_text = sentence[run[-1].end : current.start]
        if current.start - run[-1].end <= 28 and not any(ch in _SENTENCE_END_CHARS for ch in gap_text):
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


def _collect_verified_catalog(verified_card: VerifiedCard) -> tuple[
    list[tuple[Decimal, str, str, bool, frozenset[str]]], set[str], set[Decimal]
]:
    """Collect ONLY locally grounded quantities with clause entities from VerifiedCard and VerifiedComputations."""
    typed_vals: list[tuple[Decimal, str, str, bool, frozenset[str]]] = []
    currencies: set[str] = set()
    all_nums: set[Decimal] = set()

    for q in verified_card.verified_quantities:
        try:
            dec = Decimal(str(q["value"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        unit = str(q.get("unit") or "")
        kind = str(q.get("unit_kind") or "number")
        allow_round = bool(q.get("allow_rounding", False))
        ents = frozenset(q.get("clause_entities") or ())
        if not ents and q.get("subject"):
            ents = extract_clause_entities(str(q["subject"]))
        typed_vals.append((dec, unit, kind, allow_round, ents))
        all_nums.add(dec)
        all_nums.add(abs(dec))
        if kind == "currency" and unit:
            currencies.add(unit)

    for comp in verified_card.computations.values():
        if comp.computed_value is not None:
            comp_ents = extract_clause_entities(comp.label)
            typed_vals.append((comp.computed_value, comp.unit, comp.unit_kind or "number", comp.allow_rounding, comp_ents))
            all_nums.add(comp.computed_value)
            all_nums.add(abs(comp.computed_value))
            if comp.unit_kind == "currency" and comp.unit:
                currencies.add(comp.unit)
        for op_q in comp.operand_quantities:
            typed_vals.append((op_q.value, op_q.unit, op_q.kind, op_q.allow_rounding, op_q.clause_entities))
            all_nums.add(op_q.value)
            all_nums.add(abs(op_q.value))
            if op_q.kind == "currency" and op_q.unit:
                currencies.add(op_q.unit)

    return typed_vals, currencies, all_nums


def _adjust_pm_clock(sentence: str, qty: SpokenQuantity) -> list[Decimal]:
    candidates = [qty.value]
    if qty.unit == "clock_min" and Decimal(60) <= qty.value <= Decimal(720):
        window = sentence[max(0, qty.start - 4) : qty.end]
        if _PM_CLOCK_RE.search(window):
            candidates.append(qty.value + Decimal(720))
    return candidates


def _verify_sentence_against_card_detailed(
    sentence: str,
    verified_card: VerifiedCard | None,
    sheet: VerifiedSheet | None = None,
    *,
    source_text: str = "",
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Cross-check spoken numbers, units, currency, bare numbers, and direction strictly against VerifiedCard."""
    if verified_card is None:
        return (), (), ()
    mismatches: list[str] = []
    idiomatic_exemptions: list[str] = []
    derived_boundaries: list[str] = []
    typed_vals, verified_currencies, all_nums = _collect_verified_catalog(verified_card)
    sent_entities = extract_clause_entities(sentence)
    has_today_ref = bool(_TODAY_REF_RE.search(source_text or ""))

    all_extracted = extract_quantities(sentence)
    covered_spans: list[tuple[int, int]] = []
    spoken: list[SpokenQuantity] = []
    for q in all_extracted:
        covered_spans.append((q.start, q.end))
        if q.idiomatic:
            idiomatic_exemptions.append(f"idiomatic_number_exempted:{q.raw}")
        else:
            spoken.append(q)

    for qty in spoken:
        if qty.kind not in _CHECKED_QTY_KINDS:
            continue
        if qty.kind == "clock" and qty.value == Decimal(0) and has_today_ref:
            derived_boundaries.append(f"derived_time_boundary:today_midnight:{qty.raw}")
            continue
        if qty.kind == "currency" and verified_currencies and qty.unit not in verified_currencies:
            mismatches.append(f"currency_mismatch:{qty.raw}({qty.unit}!=expected:{sorted(verified_currencies)})")
            continue

        candidates = _adjust_pm_clock(sentence, qty)
        same_unit_entries = [
            (v, allow_r, ents) for v, u, _, allow_r, ents in typed_vals if u == qty.unit
        ]

        matched = False
        entity_conflict = False
        for c in candidates:
            for v, allow_r, ents in same_unit_entries:
                effective_round = allow_r and (qty.kind not in _STRICT_EXACT_KINDS)
                if numbers_match(c, v, allow_rounding=effective_round):
                    if sent_entities and ents and not (sent_entities & ents):
                        entity_conflict = True
                        continue
                    matched = True
                    break
            if matched:
                break
        if not matched:
            if entity_conflict:
                mismatches.append(f"entity_number_mismatch:{qty.raw}")
            elif any(
                numbers_match(c, v, allow_rounding=(allow_r and qty.kind not in _STRICT_EXACT_KINDS))
                for c in candidates
                for v, u, _, allow_r, _ in typed_vals
                if u != qty.unit
            ):
                mismatches.append(f"unit_mismatch:{qty.raw}")
            elif same_unit_entries:
                mismatches.append(f"number_mismatch:{qty.raw}")
            else:
                mismatches.append(f"unverified_number:{qty.raw}")

    norm_sent = unicodedata.normalize("NFKC", sentence)
    for match in re.finditer(r"[+\-]?\d+(?:,\d{3})*(?:\.\d+)?", norm_sent):
        s, e = match.start(), match.end()
        if any(cs <= s and e <= ce for cs, ce in covered_spans):
            continue
        if _ID_LABEL_PREFIX_RE.search(norm_sent[:s]):
            continue
        try:
            bare_val = Decimal(match.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        if not any(numbers_match(bare_val, n, allow_rounding=False) for n in all_nums):
            mismatches.append(f"unverified_bare_number:{match.group(0)}")

    for match in _BARE_KANJI_STAT_RE.finditer(sentence):
        s, e = match.start("num"), match.end("num")
        if any(cs <= s and e <= ce for cs, ce in covered_spans):
            continue
        kanji_tok = match.group("num")
        parsed_k = parse_japanese_number(kanji_tok)
        if parsed_k is None:
            continue
        if not any(numbers_match(parsed_k, n, allow_rounding=False) for n in all_nums):
            mismatches.append(f"unverified_bare_number:{kanji_tok}")

    if "一分の一" in sentence and not any(numbers_match(Decimal(1), n, allow_rounding=False) for n in all_nums):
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

    return (
        tuple(dict.fromkeys(mismatches)),
        tuple(dict.fromkeys(idiomatic_exemptions)),
        tuple(dict.fromkeys(derived_boundaries)),
    )


def verify_sentence_against_card(
    sentence: str,
    verified_card: VerifiedCard | None,
    sheet: VerifiedSheet | None = None,
    *,
    source_text: str = "",
) -> tuple[str, ...]:
    """Cross-check spoken numbers, units, currency, and comparison direction strictly against VerifiedCard."""
    mismatches, _, _ = _verify_sentence_against_card_detailed(
        sentence, verified_card, sheet, source_text=source_text
    )
    return mismatches


def check_exit_sentence(
    sentence: str,
    source_text: str,
    verified_card: VerifiedCard | None = None,
    sheet: VerifiedSheet | None = None,
) -> ExitCheckResult:
    """Run all pre-publish exit checks on a single spoken sentence."""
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
            flagged_purity.append("chinese_only_sentence")
    purity_flags = tuple(dict.fromkeys(flagged_purity))
    if purity_flags:
        reasons.append("chinese_mixing")

    code_syntax = detect_code_syntax_in_speech(sentence)
    if code_syntax:
        reasons.append("code_syntax_in_speech")

    dump_spans = detect_number_unit_dump(sentence)
    if dump_spans:
        reasons.append("number_unit_dump")

    card_mismatches, idiomatic_exemptions, derived_time_boundaries = _verify_sentence_against_card_detailed(
        sentence, verified_card, sheet, source_text=source_text
    )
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
        idiomatic_exemptions=idiomatic_exemptions,
        derived_time_boundaries=derived_time_boundaries,
    )


def _entities_in_text(text: str) -> set[str]:
    return set(extract_clause_entities(text))


def _target_line_quantities(
    requested_line: int,
    sheet: VerifiedSheet,
    verified_card: VerifiedCard | None,
) -> list[tuple[Decimal, str, bool]]:
    """Collect quantities grounded strictly on the pointed sheet line itself (never cross-line attachments)."""
    target = sheet.lines[requested_line - 1]
    supported: list[tuple[Decimal, str, bool]] = []
    if sheet.kind == "table" and target.row_id:
        for col_name in target.cells:
            for gq in sheet.verified_table_cells.get((target.row_id, col_name), ()):
                supported.append((gq.value, gq.unit, gq.allow_rounding))
    else:
        for qty in extract_quantities(target.text):
            supported.append((qty.value, qty.unit, False))
        for num in extract_numbers_from_text(target.text):
            supported.append((num, "", False))
    return supported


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
    if sent_entities:
        target_entities = _entities_in_text(target.text)
        other_line_entities = {
            ent
            for line in sheet.lines
            if line.pointable and line.line != requested_line
            for ent in _entities_in_text(line.text)
        }
        if not (sent_entities & target_entities) and (sent_entities & other_line_entities):
            return PointerDecision(sentence_index, requested_line, None, False, "pointer_unsupported_entity")

    sent_quants = [
        q for q in extract_quantities(sentence_text)
        if not q.idiomatic and q.kind in _CHECKED_QTY_KINDS
    ]
    if sent_quants:
        target_supported = _target_line_quantities(requested_line, sheet, verified_card)
        for q in sent_quants:
            candidates = _adjust_pm_clock(sentence_text, q)
            hit = False
            for c in candidates:
                for val, unit, allow_r in target_supported:
                    if unit and q.unit and unit != q.unit:
                        continue
                    if q.kind == "currency" and unit and unit != q.unit:
                        continue
                    effective_round = allow_r and q.kind not in _STRICT_EXACT_KINDS
                    if numbers_match(c, val, allow_rounding=effective_round):
                        hit = True
                        break
                if hit:
                    break
            if not hit:
                return PointerDecision(sentence_index, requested_line, None, False, "pointer_unsupported_number")

    return PointerDecision(sentence_index, requested_line, requested_line, True, None)


def count_emitted_pointer_errors(
    published_sentences: list[str],
    emitted_pointers: list[dict[str, Any]],
    verified_card: VerifiedCard | None,
    sheet: VerifiedSheet | None,
) -> int:
    """Independently re-audit emitted pointers rather than hardcoding zero."""
    errors = 0
    for ptr in emitted_pointers:
        s_idx = ptr.get("sentence_index")
        line_no = ptr.get("line")
        if type(s_idx) is not int or not (0 <= s_idx < len(published_sentences)) or type(line_no) is not int:
            errors += 1
            continue
        decision = verify_pointer(s_idx, published_sentences[s_idx], line_no, verified_card, sheet)
        if not decision.valid or decision.accepted_line != line_no:
            errors += 1
    return errors
