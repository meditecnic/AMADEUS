"""Separate answer text from reasoning embedded in model output."""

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
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


class _InlineReasoning:
    def __init__(self) -> None:
        self.prefix_is_answer: bool | None = None
        self._depth = 0
        self._backticks = 0
        self._tail = ""

    def feed(self, content: str, *, final: bool = False, structured: bool = False) -> str:
        text = self._tail + content
        self._tail = ""
        visible: list[str] = []

        def append(part: str) -> None:
            if self._depth == 0:
                visible.append(part)

        offset = 0
        while match := _SPECIAL.search(text, offset):
            index = match.start()
            append(text[offset:index])
            offset = index + 1

            if text[index] == "`":
                end = _BACKTICKS.match(text, index).end()
                if end == len(text) and not final:
                    self._tail = text[index:]
                    break
                count = end - index
                if not self._backticks:
                    self._backticks = count
                elif count == self._backticks or count > self._backticks >= 3:
                    self._backticks = 0
                append(text[index:end])
                offset = end
            elif self._backticks:
                append(text[index])
            elif quote := _QUOTES.get(text[index]):
                if structured and quote == '"' and (quoted := _JSON_STRING.match(text, index)):
                    offset = quoted.end()
                else:
                    literals = (_OPEN + quote, _CLOSE + quote)
                    suffix = text[offset:offset + len(_CLOSE) + 1].lower()
                    for literal in literals:
                        if suffix.startswith(literal):
                            offset += len(literal)
                            break
                    else:
                        if not final and any(literal.startswith(suffix) for literal in literals):
                            self._tail = text[index:]
                            break
                append(text[index:offset])
            elif tag := _TAG.match(text, index):
                offset = tag.end()
                opening = tag[0][1] != "/"
                if self.prefix_is_answer is None:
                    self.prefix_is_answer = opening
                    if not opening:
                        # The model template supplied the opening tag.
                        visible.clear()
                if opening:
                    self._depth += 1
                elif self._depth:
                    self._depth -= 1
            else:
                suffix = text[index:index + len(_CLOSE)].lower()
                if _OPEN.startswith(suffix) or _CLOSE.startswith(suffix):
                    if not final:
                        self._tail = text[index:]
                        break
                    # Keep ordinary trailing punctuation, discard truncated tags.
                    if suffix not in ("<", "</"):
                        if self.prefix_is_answer is None and suffix.startswith("</"):
                            self.prefix_is_answer = False
                            visible.clear()
                        break
                append("<")
        else:
            append(text[offset:])
        return "".join(visible)


def visible_model_text(content: str, *, structured: bool = False) -> str:
    return _InlineReasoning().feed(content, final=True, structured=structured).strip()


_P = ParamSpec("_P")
_Chunk = dict[str, Any]


def _flush_prefix(pending: list[_Chunk], *, keep_text: bool) -> Iterator[_Chunk]:
    for chunk in pending:
        if keep_text and chunk.get("content"):
            yield chunk
        elif chunk.get("tool_calls"):
            yield {**chunk, "content": None}
    pending.clear()


def visible_model_stream(
    stream: Callable[_P, AsyncGenerator[_Chunk, None]],
) -> Callable[_P, AsyncGenerator[_Chunk, None]]:
    @wraps(stream)
    async def visible(*args: _P.args, **kwargs: _P.kwargs) -> AsyncGenerator[_Chunk, None]:
        reasoning = _InlineReasoning()
        pending: list[_Chunk] = []
        async with aclosing(stream(*args, **kwargs)) as upstream:
            async for chunk in upstream:
                content = reasoning.feed(chunk.get("content") or "")
                if reasoning.prefix_is_answer is None and (content or pending):
                    # With an implicit opening tag, all text before the first closing
                    # tag is reasoning. Do not publish it while that is still possible.
                    pending.append({**chunk, "content": content or None})
                    continue

                for earlier in _flush_prefix(pending, keep_text=reasoning.prefix_is_answer is not False):
                    yield earlier
                if content or chunk.get("tool_calls"):
                    yield {**chunk, "content": content or None}

        tail = reasoning.feed("", final=True)
        for chunk in _flush_prefix(pending, keep_text=reasoning.prefix_is_answer is not False):
            yield chunk
        if tail:
            yield {"content": tail, "tool_calls": None}

    return visible
