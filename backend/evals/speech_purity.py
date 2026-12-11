"""Japanese speech purity detector for single-track evaluation.

Uses pinned Apache-2.0 / BSD-3-Clause open-source lexicon data bundled in
``backend/evals/lexicons/speech_purity_lexicon.zip`` (OpenCC ver.1.4.2 +
SudachiDict v20261015 ``small_lex.csv``) with zero external runtime
dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import zipfile

LEXICON_ZIP = Path(__file__).with_name("lexicons") / "speech_purity_lexicon.zip"

_HAN_FULL_RE = re.compile(r"^[\u3400-\u9fff\uf900-\ufaff]+$")
_HAN_RUN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")
_KANA_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_PARTICLE_HIRA = frozenset("はがをにのでへとやもか")
_STRICT_NUMERALS = frozenset("〇零一二三四五六七八九十百千万億兆両何幾")
_QUANTIFIERS = frozenset("数")
_EXTRA_PREFIXES = frozenset("別主私約非未再無不超高低大小新旧現元本同両単複半最全各毎空")
_EXTRA_JA_WORDS = frozenset({
    "日本語", "中国語", "甲案", "乙案", "丙案", "丁案", "甲組", "乙組", "丙組", "丁組",
})
_EXTRA_WORD_SUFFIXES = frozenset(
    "字行点番回度個本件台組分秒時日元円晩週年月段層班側用別順差量品器機板表版値数例目口感列能群域文対発甲乙丙丁"
)
_EXTRA_NUMERAL_UNITS = frozenset(
    "字行点番回度個本件台組分秒時日元円晩週年月段層班例目口値択発"
)
_NUMERAL_POST = frozenset("間前後目半弱強程台代超分")
_APPROX_PREFIXES = frozenset("約前後大小高低")

# Classic Sino-Japanese false friends / domain loans that exist in SudachiDict
# with a different or archaic Japanese meaning, so copying them from Chinese
# input sounds unnatural in spoken Japanese (e.g. 交接 vs 引き継ぎ, 答弁 vs 発表,
# 漂移 vs ドリフト, 写字 vs 書き物, 正文 vs 本文, 方案 vs 案, 操作員 vs 作業者).
SINO_JAPANESE_FALSE_FRIENDS = frozenset({
    "交接", "答弁", "漂移", "写字", "正文", "方案", "操作員",
    "階段", "放心", "便宜", "勉強", "汽車", "大家", "小心", "地道", "手紙", "愛人", "丈夫", "半夜",
})

# Chinese-only compounds whose glyphs all fit inside CP932 (so CP932 / OpenCC
# char checks miss them) and that never occur naturally in spoken Japanese even
# when they appear without a direct substring echo in the prompt (e.g. DeepSeek
# CoT emitting 数据 / 参数 / 未閉環 / 支架).
UNIVERSAL_CHINESE_CP932_TERMS = frozenset({
    "数据", "参数", "支架", "算力", "放空", "批次", "時間戳", "未閉環",
    "待復核", "待確認層", "二批", "五分鐘", "単件", "読数", "読値",
    "当班", "早班", "午班", "空載", "采集", "抬升", "周報",
})
EXACT_CHINESE_CP932_TERMS = frozenset({"全空", "再測", "復測"})

_OPEN_TO_CLOSE = {"「": "」", "『": "』", "（": "）", "(": ")", "【": "】", "“": "”"}
_CLOSERS = frozenset(_OPEN_TO_CLOSE.values())
_SENTENCE_ENDERS = frozenset("。！？!?")


@dataclass(frozen=True)
class _Lexicon:
    simp_only_chars: frozenset[str]
    jp_to_simp: dict[str, tuple[str, ...]]
    ja_words: frozenset[str]
    prefixes: frozenset[str]
    word_suffixes: frozenset[str]
    numeral_units: frozenset[str]
    single_nouns: frozenset[str]
    stem_hira: dict[str, str]


@dataclass(frozen=True)
class SentenceSpan:
    index: int
    lead: str
    text: str
    trail: str


@dataclass(frozen=True)
class SentencePurity:
    index: int
    text: str
    non_jp_han: tuple[str, ...]
    unknown_han_compounds: tuple[str, ...]
    false_friends: tuple[str, ...]
    chinese_only_sentence: bool = False
    weak_unknown_compounds: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not (
            self.non_jp_han
            or self.unknown_han_compounds
            or self.false_friends
            or self.chinese_only_sentence
        )

    @property
    def flagged_tokens(self) -> tuple[str, ...]:
        items: list[str] = []
        items.extend(self.unknown_han_compounds)
        items.extend(self.false_friends)
        for ch in self.non_jp_han:
            if not any(ch in token for token in items):
                items.append(ch)
        if self.chinese_only_sentence and not items:
            items.append(self.text)
        return tuple(dict.fromkeys(items))


@dataclass(frozen=True)
class SpeechPurityReport:
    clean: bool
    sentences: tuple[SentencePurity, ...]
    non_jp_han: tuple[str, ...]
    unknown_han_compounds: tuple[str, ...]
    false_friends: tuple[str, ...]
    weak_unknown_compounds: tuple[str, ...] = ()

    @property
    def dirty_sentences(self) -> tuple[SentencePurity, ...]:
        return tuple(item for item in self.sentences if not item.clean)

    @property
    def hit_count(self) -> int:
        return (
            len(self.non_jp_han)
            + len(self.unknown_han_compounds)
            + len(self.false_friends)
            + sum(item.chinese_only_sentence for item in self.sentences)
        )

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "clean": self.clean,
            "non_jp_han": list(self.non_jp_han),
            "unknown_han_compounds": list(self.unknown_han_compounds),
            "false_friends": list(self.false_friends),
            "dirty_sentences": [
                {"index": item.index, "flagged": list(item.flagged_tokens)}
                for item in self.dirty_sentences
            ],
        }
        if self.weak_unknown_compounds:
            payload["weak_unknown_compounds"] = list(self.weak_unknown_compounds)
        return payload


@lru_cache(maxsize=1)
def _load_lexicon() -> _Lexicon:
    with zipfile.ZipFile(LEXICON_ZIP) as zf:
        simp_only = frozenset(zf.read("simp_only_chars.txt").decode("utf-8"))
        raw_jp_to_simp = json.loads(zf.read("jp_to_simp.json").decode("utf-8"))
        jp_to_simp = {k: tuple(v) for k, v in raw_jp_to_simp.items()}
        ja_words = frozenset(zf.read("ja_words.txt").decode("utf-8").splitlines())
        morph = json.loads(zf.read("ja_morph.json").decode("utf-8"))
    ja_prefix = frozenset(morph["prefixes"])
    ja_suffix = frozenset(morph["suffixes"])
    ja_counter = frozenset(morph["counters"])
    return _Lexicon(
        simp_only_chars=simp_only,
        jp_to_simp=jp_to_simp,
        ja_words=ja_words | _EXTRA_JA_WORDS,
        prefixes=(ja_prefix - {"批"}) | _EXTRA_PREFIXES,
        word_suffixes=ja_suffix | ja_counter | _EXTRA_WORD_SUFFIXES,
        numeral_units=(ja_counter - {"鐘"}) | _EXTRA_NUMERAL_UNITS,
        single_nouns=frozenset(morph["single_nouns"]),
        stem_hira=morph["stem_hira"],
    )


def is_non_japanese_han(ch: str) -> bool:
    """True when ``ch`` is a Han glyph outside CP932 or a Simplified-only form."""
    if not _HAN_FULL_RE.fullmatch(ch):
        return False
    try:
        ch.encode("cp932")
    except UnicodeEncodeError:
        return True
    return ch in _load_lexicon().simp_only_chars


def _is_valid_ja_compound(run: str, lex: _Lexicon, *, preceded_by_digit: bool = False) -> bool:
    if run in lex.ja_words:
        return True
    n = len(run)
    if n <= 1:
        return True
    if all(ch in _STRICT_NUMERALS for ch in run):
        return True
    dp_word = [False] * (n + 1)
    dp_suf = [False] * (n + 1)
    dp_num = [False] * (n + 1)
    dp_pre = [False] * (n + 1)
    dp_pre[0] = True
    if preceded_by_digit and run[0] in lex.numeral_units:
        dp_num[1] = True
    for i in range(n):
        if not (dp_pre[i] or dp_word[i] or dp_suf[i] or dp_num[i]):
            continue
        for j in range(i + 2, n + 1):
            if run[i:j] in lex.ja_words:
                dp_word[j] = True
        if run[i] == "第":
            k = i + 1
            while k < n and run[k] in _STRICT_NUMERALS:
                k += 1
            if k > i + 1:
                dp_num[k] = True
                if k < n and run[k] in lex.numeral_units:
                    dp_num[k + 1] = True
        if run[i] in _STRICT_NUMERALS:
            k = i
            while k < n and run[k] in _STRICT_NUMERALS:
                k += 1
            dp_pre[k] = True
            if k < n and run[k] in lex.numeral_units:
                dp_num[k + 1] = True
            if k - i >= 2 or dp_word[i] or dp_suf[i] or (i > 0 and run[i - 1] in _APPROX_PREFIXES):
                dp_num[k] = True
        if run[i] in _QUANTIFIERS and i + 1 < n and run[i + 1] in lex.numeral_units:
            dp_num[i + 2] = True
        if run[i] in lex.single_nouns and i + 2 < n and run[i + 1] in _STRICT_NUMERALS:
            k = i + 1
            while k < n and run[k] in _STRICT_NUMERALS:
                k += 1
            if k < n and run[k] in lex.numeral_units:
                dp_num[k + 1] = True
        if run[i] in lex.prefixes:
            dp_pre[i + 1] = True
        if dp_word[i] and run[i] in lex.word_suffixes:
            dp_suf[i + 1] = True
        if dp_num[i] and run[i] in _NUMERAL_POST:
            dp_num[i + 1] = True
    return dp_word[n] or dp_suf[n] or dp_num[n]


def _is_valid_run_in_context(run: str, before: str, after: str, lex: _Lexicon) -> bool:
    preceded_by_digit = bool(before) and before[-1].isdigit()
    if _is_valid_ja_compound(run, lex, preceded_by_digit=preceded_by_digit):
        return True
    if after and "\u3041" <= after[0] <= "\u3096":
        h0 = after[0]
        for k in (3, 2, 1):
            if len(run) >= k and h0 in lex.stem_hira.get(run[-k:], ""):
                head = run[:-k]
                if not head:
                    return True
                if len(head) == 1 and (
                    head in lex.single_nouns or head in lex.prefixes or head in _STRICT_NUMERALS
                ):
                    return True
                if _is_valid_ja_compound(head, lex, preceded_by_digit=preceded_by_digit):
                    return True
        if (
            h0 in _PARTICLE_HIRA
            and len(run) >= 3
            and run[-1] in lex.single_nouns
            and run[:-1] in lex.ja_words
        ):
            return True
    return False


def _matches_chinese_source(term: str, source_text: str, lex: _Lexicon) -> bool:
    if not source_text:
        return True
    if term in source_text:
        return True
    if len(term) > 5:
        return False
    options = [(ch, *lex.jp_to_simp.get(ch, ())) for ch in term]

    def dfs(index: int, current: str) -> bool:
        if index == len(options):
            return current in source_text
        return any(dfs(index + 1, current + cand) for cand in options[index])

    return dfs(0, "")


def _has_source_bigram_overlap(run: str, source_text: str, lex: _Lexicon) -> bool:
    if not source_text or len(run) < 2:
        return False
    for idx in range(len(run) - 1):
        bigram = run[idx : idx + 2]
        if _matches_chinese_source(bigram, source_text, lex):
            return True
    return False


def _is_strong_unknown_compound(run: str, source_text: str, lex: _Lexicon) -> bool:
    if any(is_non_japanese_han(ch) for ch in run):
        return True
    if any(term in run for term in UNIVERSAL_CHINESE_CP932_TERMS):
        return True
    return _has_source_bigram_overlap(run, source_text, lex)


def split_sentences(text: str) -> tuple[SentenceSpan, ...]:
    """Split speech into sentence spans while preserving exact whitespace/newlines."""
    if not text:
        return ()
    spans: list[SentenceSpan] = []
    stack: list[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        expected_close = _OPEN_TO_CLOSE.get(ch)
        if expected_close:
            stack.append(expected_close)
            i += 1
            continue
        if ch in _CLOSERS:
            if stack and stack[-1] == ch:
                stack.pop()
            i += 1
            continue
        if not stack and (ch in _SENTENCE_ENDERS or ch == "\n"):
            end = i + 1
            while end < n and text[end] in _SENTENCE_ENDERS:
                end += 1
            if ch != "\n":
                while end < n and text[end] in _CLOSERS:
                    end += 1
            raw = text[start:end]
            stripped = raw.strip()
            if stripped:
                lead_len = len(raw) - len(raw.lstrip())
                trail_len = len(raw) - len(raw.rstrip())
                lead = raw[:lead_len]
                trail = raw[len(raw) - trail_len :] if trail_len else ""
                spans.append(SentenceSpan(len(spans), lead, stripped, trail))
            elif spans:
                last = spans[-1]
                spans[-1] = SentenceSpan(last.index, last.lead, last.text, last.trail + raw)
            start = end
            i = end
            continue
        i += 1
    if start < n:
        raw = text[start:]
        stripped = raw.strip()
        if stripped:
            lead_len = len(raw) - len(raw.lstrip())
            trail_len = len(raw) - len(raw.rstrip())
            lead = raw[:lead_len]
            trail = raw[len(raw) - trail_len :] if trail_len else ""
            spans.append(SentenceSpan(len(spans), lead, stripped, trail))
        elif spans:
            last = spans[-1]
            spans[-1] = SentenceSpan(last.index, last.lead, last.text, last.trail + raw)
    return tuple(spans)


def reassemble_sentences(spans: tuple[SentenceSpan, ...], replacements: dict[int, str]) -> str:
    """Reassemble original speech replacing only the specified sentence indices."""
    parts = []
    for span in spans:
        body = replacements.get(span.index, span.text)
        parts.append(f"{span.lead}{body}{span.trail}")
    return "".join(parts)


def _analyze_sentence(span: SentenceSpan, source_text: str, lex: _Lexicon) -> SentencePurity:
    text = span.text
    bad_chars = tuple(dict.fromkeys(ch for ch in text if is_non_japanese_han(ch)))
    unknown_runs: list[str] = []
    weak_unknown_runs: list[str] = []
    false_friends: list[str] = []
    han_count = 0
    for match in _HAN_RUN_RE.finditer(text):
        run = match.group(0)
        han_count += len(run)
        if len(run) < 2:
            continue
        for term in SINO_JAPANESE_FALSE_FRIENDS:
            if term in run and _matches_chinese_source(term, source_text, lex):
                false_friends.append(term)
        if run in EXACT_CHINESE_CP932_TERMS or any(term in run for term in UNIVERSAL_CHINESE_CP932_TERMS):
            unknown_runs.append(run)
        elif not _is_valid_run_in_context(run, text[: match.start()], text[match.end() :], lex):
            if _is_strong_unknown_compound(run, source_text, lex):
                unknown_runs.append(run)
            else:
                weak_unknown_runs.append(run)
    # Require positive Chinese evidence for no-kana fragments so natural short
    # Japanese elliptical noun sentences (e.g. 「確認事項。」) are not flagged.
    chinese_only_sentence = (
        han_count >= 4
        and not _KANA_RE.search(text)
        and (
            bool(bad_chars)
            or bool(unknown_runs)
            or bool(false_friends)
            or han_count >= 8
        )
    )
    return SentencePurity(
        index=span.index,
        text=text,
        non_jp_han=bad_chars,
        unknown_han_compounds=tuple(dict.fromkeys(unknown_runs)),
        false_friends=tuple(dict.fromkeys(false_friends)),
        chinese_only_sentence=chinese_only_sentence,
        weak_unknown_compounds=tuple(dict.fromkeys(weak_unknown_runs)),
    )


def analyze_speech(speech: str, source_text: str = "") -> SpeechPurityReport:
    """Inspect Japanese spoken text for embedded Chinese glyphs, compounds, and false friends."""
    lex = _load_lexicon()
    spans = split_sentences(speech or "")
    sentences = tuple(_analyze_sentence(span, source_text, lex) for span in spans)
    non_jp = tuple(dict.fromkeys(ch for item in sentences for ch in item.non_jp_han))
    unknown = tuple(dict.fromkeys(tok for item in sentences for tok in item.unknown_han_compounds))
    false_friends = tuple(dict.fromkeys(tok for item in sentences for tok in item.false_friends))
    weak_unknown = tuple(dict.fromkeys(tok for item in sentences for tok in item.weak_unknown_compounds))
    clean = all(item.clean for item in sentences)
    return SpeechPurityReport(
        clean=clean,
        sentences=sentences,
        non_jp_han=non_jp,
        unknown_han_compounds=unknown,
        false_friends=false_friends,
        weak_unknown_compounds=weak_unknown,
    )


def calqued_compounds(text: str, source_text: str) -> tuple[str, ...]:
    """Return non-dictionary Han compounds in translated text that share a content kanji with Chinese source.

    Used on machine-translated ``user_ja`` to catch literal kanji calques (e.g. an invented
    shift or role compound not in SudachiDict) without penalizing creative speech.
    """
    if not text or not source_text:
        return ()
    lex = _load_lexicon()
    report = analyze_speech(text, source_text)
    calques: list[str] = []
    for tok in report.weak_unknown_compounds:
        if len(tok) < 2:
            continue
        for ch in tok:
            if ch in _STRICT_NUMERALS or ch in _EXTRA_PREFIXES or ch in _EXTRA_WORD_SUFFIXES:
                continue
            if ch in source_text or any(cand in source_text for cand in lex.jp_to_simp.get(ch, ())):
                calques.append(tok)
                break
    return tuple(dict.fromkeys(calques))
