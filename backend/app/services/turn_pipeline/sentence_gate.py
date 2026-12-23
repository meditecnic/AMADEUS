"""Lets one attempt at a reply out sentence by sentence.

A sentence goes out as soon as it is complete. One that is not in Japanese is rewritten while the
stream goes on, or shown as it is when that fails, and what follows waits for it. Only prompt text and
a tool call written as words end a reply early.
"""

import asyncio
from dataclasses import dataclass

from app.agent_tools import is_broken_call
from app.domain.emotion_tags import EmotionTagFilter, strip_emotion_tags
from app.domain.language_publication import has_foreign_wording, has_kana
from app.domain.segments import IncrementalJapaneseSegmenter, is_ignorable_non_speech_segment
from app.security.guard import exposes_prompt, speaks_as_assistant
from app.services.turn_pipeline.session_state import EMO_TAG_PATTERN

# An opening bracket that has not closed by then is not an emotion tag.
_TAG_LIMIT = 30


def japanese_only(history: list[dict]) -> list[dict]:
    """What the model reads back of itself. A line it said in Chinese would have it go on in Chinese."""
    rows = []
    for row in history:
        if row.get("role") == "assistant" and not row.get("tool_calls") and (text := str(row.get("content") or "")):
            segmenter = IncrementalJapaneseSegmenter()
            parts = [part.text for part in [*segmenter.feed(strip_emotion_tags(text)), *segmenter.finish()]]
            kept = [part for part in parts if is_ignorable_non_speech_segment(part) or not has_foreign_wording(part)]
            if len(kept) < len(parts):
                row = {**row, "content": "".join(kept).strip() or "……"}
        rows.append(row)
    return rows


@dataclass(slots=True)
class _Part:
    text: str
    emotion: str
    foreign: bool
    asked: bool = False


class SentenceGate:
    """`emit` receives each sentence; `rewrite(text, partial)` returns it in Japanese, or None.

    A `picky` gate also stops at an opening in the voice of an assistant.
    """

    def __init__(self, emit, rewrite, *, emotion: str, allowed: set[str], tools: list | None, picky: bool):
        self.emotion = emotion
        self.tag_found = False
        self.said = ""
        self.stopped = False
        self._emit = emit
        self._rewrite = rewrite
        self._allowed = allowed
        self._tools = tools
        self._picky = picky
        self._tag = ""
        self._seen_text = False
        self._emotion_tags = EmotionTagFilter()
        self._segmenter = IncrementalJapaneseSegmenter()
        self._waiting: list[_Part] = []
        self._rewrites: list[asyncio.Task] = []
        # The stream and a rewrite that comes back while it is quiet both let sentences out.
        self._door = asyncio.Lock()

    async def feed(self, content: str) -> None:
        if delta := self._without_leading_tag(content):
            async with self._door:
                await self._take(delta)

    async def finish(self) -> None:
        async with self._door:
            await self._take(self._tag, final=True)
            for segment in self._segmenter.finish():
                await self._check(segment)

    async def settle(self, *, keep_foreign: bool) -> None:
        """The stream is over: let out what still waits. Foreign text at the very end may be left out."""
        if keep_foreign:
            self._start_rewrite(partial=bool(self.said) or len(self._waiting) > 1)
        elif self._unasked():
            self._waiting.pop()
        await asyncio.gather(*self._rewrites)

    def abandon(self) -> None:
        for task in self._rewrites:
            task.cancel()

    def _unasked(self) -> bool:
        """Only the last sentence can still be foreign without anyone asked for it in Japanese."""
        return bool(self._waiting) and self._waiting[-1].foreign and not self._waiting[-1].asked

    def _start_rewrite(self, *, partial: bool) -> None:
        if self._unasked():
            part = self._waiting[-1]
            part.asked = True
            self._rewrites.append(asyncio.create_task(self._put_right(part, partial)))

    async def _put_right(self, part: _Part, partial: bool) -> None:
        part.text = await self._rewrite(part.text, partial) or part.text
        part.foreign = False
        async with self._door:
            await self._release()

    async def _release(self) -> None:
        while self._waiting and not self._waiting[0].foreign:
            part = self._waiting.pop(0)
            await self._say(part.text, part.emotion)

    async def _say(self, text: str, emotion: str) -> None:
        self.said += text
        if self._emit is not None:
            await self._emit(text, emotion)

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
            elif char == "[" and not self.tag_found and not self._seen_text and not delta.strip():
                self._tag = "["
            else:
                delta += char
        return delta

    async def _take(self, delta: str, *, final: bool = False) -> None:
        delta = self._emotion_tags.feed(delta, final=final)
        self._seen_text = self._seen_text or bool(delta.strip())
        for segment in self._segmenter.feed(delta, emotion=self.emotion):
            await self._check(segment)
        await self._release()

    async def _check(self, segment) -> None:
        text = segment.text
        if self.stopped:
            return
        opening = not self.said and not self._waiting
        if exposes_prompt(text) or (self._tools and is_broken_call(text)) or (
            self._picky and opening and speaks_as_assistant(text)
        ):
            self.stopped = True
            return
        silent = is_ignorable_non_speech_segment(text)
        foreign = not silent and has_foreign_wording(text)
        last = self._waiting[-1] if self._waiting else None
        # A name, a code or a pause between foreign sentences belongs with them.
        if last is not None and last.foreign and (foreign or not has_kana(text)):
            last.text += text
        elif silent:
            return
        elif foreign or last is not None:
            self._start_rewrite(partial=True)
            self._waiting.append(_Part(text, segment.emotion, foreign))
        else:
            await self._say(text, segment.emotion)
