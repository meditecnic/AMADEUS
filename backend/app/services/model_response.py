"""Separate a leading, paired reasoning block from the answer."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing
from functools import wraps
from typing import Any, ParamSpec

_OPEN = "<think>"
_CLOSE = "</think>"
_TAG = re.compile(r"</?think>", re.IGNORECASE | re.ASCII)
_BACKTICKS = re.compile(r"`+")
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
_SPECIAL = re.compile(f"[<`{''.join(_QUOTES)}]")


class _LeadingReasoning:
    def __init__(self) -> None:
        self._depth = 0
        self._backticks = 0
        self._tail = ""

    def feed(self, content: str, *, final: bool = False) -> tuple[bool, str] | None:
        """Return (paired block found, following text) once the prefix is resolved."""
        text = self._tail + content
        self._tail = ""
        offset = 0
        if self._depth == 0:
            text = text.lstrip()
            opening = text[:len(_OPEN)].lower()
            if opening != _OPEN:
                if not final and _OPEN.startswith(opening):
                    self._tail = text
                    return None
                return False, ""
            self._depth = 1
            offset = len(_OPEN)

        while match := _SPECIAL.search(text, offset):
            index = match.start()
            offset = index + 1
            if text[index] == "`":
                end = _BACKTICKS.match(text, index).end()
                if end == len(text) and not final:
                    self._tail = text[index:]
                    return None
                count = end - index
                if not self._backticks:
                    self._backticks = count
                elif count == self._backticks or count > self._backticks >= 3:
                    self._backticks = 0
                offset = end
            elif self._backticks:
                continue
            elif quote := _QUOTES.get(text[index]):
                literals = (_OPEN + quote, _CLOSE + quote)
                suffix = text[offset:offset + len(_CLOSE) + 1].lower()
                for literal in literals:
                    if suffix.startswith(literal):
                        offset += len(literal)
                        break
                else:
                    if not final and any(literal.startswith(suffix) for literal in literals):
                        self._tail = text[index:]
                        return None
            elif tag := _TAG.match(text, index):
                offset = tag.end()
                self._depth += 1 if tag[0][1] != "/" else -1
                if self._depth == 0:
                    return True, text[offset:]
            elif not final:
                suffix = text[index:index + len(_CLOSE)].lower()
                if _OPEN.startswith(suffix) or _CLOSE.startswith(suffix):
                    self._tail = text[index:]
                    return None

        return (False, "") if final else None


def visible_model_text(content: str) -> str:
    paired, rest = _LeadingReasoning().feed(content, final=True)
    return (rest if paired else content).strip()


_P = ParamSpec("_P")
_Chunk = dict[str, Any]


def _resolved_chunks(pending: list[_Chunk], paired: bool, rest: str) -> Iterator[_Chunk]:
    if not paired:
        yield from pending
        return

    for index, chunk in enumerate(pending):
        content = rest if index == len(pending) - 1 else ""
        if content or chunk.get("tool_calls"):
            yield {**chunk, "content": content or None}


def visible_model_stream(
    stream: Callable[_P, AsyncGenerator[_Chunk, None]],
) -> Callable[_P, AsyncGenerator[_Chunk, None]]:
    @wraps(stream)
    async def visible(*args: _P.args, **kwargs: _P.kwargs) -> AsyncGenerator[_Chunk, None]:
        reasoning: _LeadingReasoning | None = _LeadingReasoning()
        pending: list[_Chunk] = []
        async with aclosing(stream(*args, **kwargs)) as upstream:
            async for chunk in upstream:
                content = chunk.get("content") or ""
                if reasoning is None or (not content and not pending):
                    yield chunk
                    continue

                pending.append(chunk)
                result = reasoning.feed(content)
                if result is not None:
                    for resolved in _resolved_chunks(pending, *result):
                        yield resolved
                    pending.clear()
                    reasoning = None

        # An unclosed opener can be literal. Release it on normal completion.
        if pending and reasoning is not None:
            for resolved in _resolved_chunks(pending, *reasoning.feed("", final=True)):
                yield resolved

    return visible
