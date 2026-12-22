"""Lets one attempt at a reply out sentence by sentence, and keeps what must not be shown."""

from app.agent_tools import is_broken_call
from app.domain.emotion_tags import EmotionTagFilter
from app.domain.language_publication import (
    _KANA_RE,
    is_neutral_data_fragment,
    is_ui_publishable_segment,
    should_route_to_language_renderer,
)
from app.domain.segments import IncrementalJapaneseSegmenter, Segment, is_ignorable_non_speech_segment
from app.security.guard import contains_leak
from app.services.turn_pipeline.language_gate import _is_publishable_japanese
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import EMO_TAG_PATTERN

# An opening bracket that has not closed by then is not an emotion tag.
_TAG_LIMIT = 30


class SentenceGate:
    """`emit` receives each released sentence. A held gate keeps them until `flush`."""

    def __init__(self, emit, *, emotion: str, allowed: set[str], tools: list | None, held: bool):
        self.emit = emit
        self.held = held
        self.emotion = emotion
        self.tag_found = False
        self.text = ""
        self.released: list[tuple[str, str]] = []
        self._allowed = allowed
        self._tools = tools
        self._tag = ""
        self._emotion_tags = EmotionTagFilter()
        self._segmenter = IncrementalJapaneseSegmenter()
        self._rejection: str | None = None
        # One foreign span is rewritten alone; a second one takes the whole tail with it.
        self._foreign: list[str] = []
        self._tail: list[str] = []
        self._after: list[Segment] = []
        self._span_closed = False
        self._rewrite_tail = False

    @property
    def released_text(self) -> str:
        return "".join(text for text, _ in self.released)

    @property
    def shown(self) -> bool:
        """Something of this attempt is already on screen, so it cannot start over."""
        return self.emit is not None and bool(self.released) and not self.held

    async def feed(self, content: str) -> None:
        if delta := self._without_leading_tag(content):
            await self._release(delta)

    async def finish(self) -> None:
        await self._release(self._tag, final=True)
        for segment in self._segmenter.finish():
            await self._check(segment)

    async def flush(self) -> None:
        if self.held:
            for text, emotion in self.released:
                await self.say(text, emotion)

    async def say(self, text: str, emotion: str) -> None:
        if self.emit is not None:
            await self.emit(text, emotion)

    def verdict(self) -> str | None:
        """Why this attempt cannot stand: leak, collapse or language; None when it can."""
        if self._rejection == "leak" or contains_leak(self.text):
            return "leak"
        if self._rejection is not None:
            return self._rejection
        if self.released or is_neutral_data_fragment(self.text) or is_ui_publishable_segment(self.text):
            return None
        return "language"

    def foreign_span(self) -> tuple[str, list[Segment]]:
        """The text to rewrite in Japanese, and the sentences that follow it."""
        text = "".join(self._tail if self._rewrite_tail else self._foreign).strip() or self.text.strip()
        return text, [] if self._rewrite_tail else self._after

    def _without_leading_tag(self, content: str) -> str:
        delta = ""
        for char in content:
            if self._tag:
                self._tag += char
                if char == "]":
                    match = EMO_TAG_PATTERN.match(self._tag)
                    if match:
                        emotion = match.group(1).lower()
                        self.emotion = emotion if emotion in self._allowed else "neutral"
                        self.tag_found = True
                    else:
                        delta += self._tag
                    self._tag = ""
                elif len(self._tag) >= _TAG_LIMIT:
                    delta += self._tag
                    self._tag = ""
            elif char == "[" and not self.tag_found and not (self.text + delta).strip():
                self._tag = "["
            else:
                delta += char
        return delta

    async def _release(self, delta: str, *, final: bool = False) -> None:
        delta = self._emotion_tags.feed(delta, final=final)
        self.text += delta
        for segment in self._segmenter.feed(delta, emotion=self.emotion):
            await self._check(segment)

    async def _check(self, segment: Segment) -> None:
        if self._rejection not in (None, "language"):
            return
        if self._tail:
            self._tail.append(segment.text)
        if is_ignorable_non_speech_segment(segment.text):
            if self._tail and not self._span_closed:
                self._foreign.append(segment.text)
            return
        if self._tools and is_broken_call(segment.text):
            self._rejection = "collapse"
            return
        if contains_leak(segment.text):
            self._rejection = "leak"
            return
        neutral = is_neutral_data_fragment(segment.text)
        if not neutral and not _is_publishable_japanese(segment.text):
            self._refuse(segment.text)
            return
        if not self._tail:
            self.released.append((segment.text, segment.emotion))
            if not self.held:
                await self.say(segment.text, segment.emotion)
            return
        if not neutral and _KANA_RE.search(segment.text):
            self._span_closed = True
        if self._span_closed:
            self._after.append(segment)
        else:
            # Data and kana-less short lines belong to the foreign span until Japanese resumes.
            self._foreign.append(segment.text)

    def _refuse(self, text: str) -> None:
        if self._span_closed:
            self._rewrite_tail = True
        if not self._tail:
            self._tail.append(text)
        if should_route_to_language_renderer(text):
            self._rejection = "language"
            self._foreign.append(text)
            logger.debug("[Guard] high-confidence foreign prose to renderer len=%d", len(text))
        else:
            # Garbage is never rewritten.
            self._rejection = "collapse"
            logger.debug("[Guard] hard-reject collapse segment len=%d", len(text))
