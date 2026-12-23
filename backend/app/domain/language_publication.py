"""Is a sentence in another language, or only a name, a code or a title?

Uncertain means Japanese. Whether a sentence can be spoken is a separate question
(``prepare_tts_text``).
"""

from __future__ import annotations

import re
import unicodedata

from app.domain.segments import (
    _HAN_RE,
    _KANA_RE,
    _LATIN_RUN_RE,
    _MULTIWORD_LATIN_3_RE,
    _has_dominant_unbounded_latin_prose,
    analysis_surface_without_bounded_embeds,
    is_allowlisted_short_ja_kanji,
    is_ignorable_non_speech_segment,
    looks_like_chinese_wording,
    meaningful_character_count,
)

_MULTIWORD_LATIN_RE = re.compile(
    r"[A-Za-zÀ-ÖØ-öø-ÿ]{2,}\s+[A-Za-zÀ-ÖØ-öø-ÿ]{2,}"
)

# Fully matched title/term wrappers — interior language is irrelevant.
# Category-level paired delimiters (not a vocabulary list).
_FULLY_BOUNDED_FRAGMENT_RES = (
    re.compile(r"^「[^」]+」[。．.!！?？…]*$"),
    re.compile(r"^『[^』]+』[。．.!！?？…]*$"),
    re.compile(r"^《[^》]+》[。．.!！?？…]*$"),
    re.compile(r"^【[^】]+】[。．.!！?？…]*$"),
    re.compile(r"^（[^）]+）[。．.!！?？…]*$"),
    re.compile(r"^\([^)]+\)[。．.!！?？…]*$"),
    re.compile(r'^\[[^\]]+\][。．.!！?？…]*$'),
    re.compile(r'^"[^"\r\n]+"[。．.!！?？…]*$'),
    re.compile(r"^“[^”\r\n]+”[。．.!！?？…]*$"),
    re.compile(r"^`[^`\r\n]+`[。．.!！?？…]*$"),
)


def is_fully_bounded_data_fragment(text: str) -> bool:
    """True when the whole segment is one paired title/term wrapper (+ a pause before and punctuation after)."""
    stripped = (text or "").strip().lstrip("….—―─・、 \u3000")
    if not stripped:
        return False
    return any(pattern.fullmatch(stripped) for pattern in _FULLY_BOUNDED_FRAGMENT_RES)


def _strip_trailing_sentence_punct(text: str) -> str:
    return re.sub(r"[。．.!！?？…]+$", "", (text or "").strip()).strip()


def _count_foreign_non_cjk_letters(text: str) -> int:
    """Count letters that are neither Kana nor Han (category-level Unicode).

    Includes Arabic, Hangul, Greek, Cyrillic, Hebrew, Thai, Devanagari, etc.
    Basic Latin is counted separately for product-code vs prose logic.
    """
    n = 0
    for ch in text or "":
        if _KANA_RE.match(ch) or _HAN_RE.match(ch):
            continue
        if ord(ch) < 128:
            continue
        if unicodedata.category(ch).startswith("L"):
            n += 1
    return n


def is_neutral_data_fragment(text: str) -> bool:
    """True for structural data labels / identifiers / fully bounded titles.

    Fully matched bounded fragments (「…」/『…』/《…》/…) are neutral **before**
    any interior language inspection — Chinese titles stay data, not foreign prose.
    """
    if is_ignorable_non_speech_segment(text):
        return False
    raw = (text or "").strip()
    if not raw:
        return False

    if is_fully_bounded_data_fragment(raw):
        return True

    core = _strip_trailing_sentence_punct(raw)
    if not core:
        return False

    # Unquoted Chinese/Japanese prose markers → not a bare data tag.
    if looks_like_chinese_wording(core):
        return False

    kana_n = len(_KANA_RE.findall(core))
    han_n = len(_HAN_RE.findall(core))
    if kana_n >= 2:
        return False
    if kana_n >= 1 and han_n >= 1:
        return False

    # Foreign non-CJK letters (Arabic/Hangul/Greek…) are not product labels.
    if _count_foreign_non_cjk_letters(core) >= 2:
        return False

    if _MULTIWORD_LATIN_3_RE.search(core):
        return False
    if _MULTIWORD_LATIN_RE.search(core):
        tokens = _LATIN_RUN_RE.findall(core)
        ordinary = [t for t in tokens if len(t) >= 3]
        if len(ordinary) >= 2 and sum(len(t) for t in ordinary) >= 12:
            if " " in core or "\u3000" in core:
                return False

    letters = meaningful_character_count(core)
    if letters <= 0 or letters > 64:
        return False

    if kana_n == 0 and han_n == 0:
        compacted = re.sub(r"\s+", "", core)
        if re.search(r"[\d_/;+#]|[A-Za-z]-[A-Za-z0-9]|[A-Za-z0-9]-[A-Za-z0-9]", compacted):
            if not _MULTIWORD_LATIN_3_RE.search(core):
                return True
        if re.fullmatch(r"[A-Z0-9]{1,16}", compacted):
            return True
        if " " not in core and "\u3000" not in core:
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:[._][A-Za-z0-9]+)+", compacted):
                return True
            if re.fullmatch(r"[A-Za-z]+(?:[A-Z][a-z0-9]+){1,}", compacted) and letters <= 32:
                return True
        if re.search(r"\d", core) and not _MULTIWORD_LATIN_3_RE.search(core) and letters <= 24:
            return True
        return False

    if han_n > 0 and kana_n == 0:
        if re.search(r"[A-Za-z0-9]", core) and letters <= 24:
            return True
        return False

    return False


def has_kana(text: str) -> bool:
    return bool(_KANA_RE.search(text or ""))


def has_foreign_wording(text: str) -> bool:
    """True when a sentence, outside its quotes, is in another language or has Chinese words mixed in."""
    if is_ignorable_non_speech_segment(text):
        return False
    if is_neutral_data_fragment(text):
        return False
    if is_allowlisted_short_ja_kanji(text):
        return False

    raw = (text or "").strip()
    if not raw:
        return False

    analysis = analysis_surface_without_bounded_embeds(raw)
    surface = analysis if meaningful_character_count(analysis) > 0 else raw

    kana_n = len(_KANA_RE.findall(surface))
    han_n = len(_HAN_RE.findall(surface))
    foreign_letters = _count_foreign_non_cjk_letters(surface)

    if kana_n >= 2:
        if looks_like_chinese_wording(surface):
            return True
        if foreign_letters >= 4:
            return True
        if _has_dominant_unbounded_latin_prose(raw):
            return True
        return False

    # Chinese body on outer surface (no solid kana frame).
    if looks_like_chinese_wording(surface):
        return True

    if _has_dominant_unbounded_latin_prose(raw):
        return True

    # Category-level non-CJK letter prose (Arabic, Hangul, Greek, Cyrillic, …).
    if kana_n == 0 and han_n == 0 and foreign_letters >= 2:
        return True
    if kana_n == 0 and foreign_letters >= 6 and foreign_letters > han_n:
        return True

    # Pure Latin answers / greetings (not product ids).
    if kana_n == 0 and han_n == 0:
        if re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", surface):
            if _MULTIWORD_LATIN_RE.search(surface) or _MULTIWORD_LATIN_3_RE.search(surface):
                return True
            tokens = _LATIN_RUN_RE.findall(surface)
            if tokens and not re.search(r"[\d_/;+#]", surface):
                return True
        return False

    # Shared-Han ambiguous lines without Chinese-only cues fail open.
    return False
