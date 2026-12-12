"""Separate leading reasoning from the answer.

Reasoning is a leading `<think>…</think>` block, or text that runs up to a bare
`</think>` when the template omits the opener. A bare closer only counts when the
answer's `[EMO:…]` tag follows it, so a reply that merely mentions the tag stays intact.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing
from functools import wraps
from typing import Any, ParamSpec

_OPEN = "<think>"
_CLOSE = "</think>"
_EMO = "[emo:"
_TAG = re.compile(r"</?think>", re.IGNORECASE | re.ASCII)
_BACKTICKS = re.compile(r"`+")
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
_SPECIAL = re.compile(f"[<`{''.join(_QUOTES)}]")


class _LeadingReasoning:
    def __init__(self, *, ignore_code: bool = False) -> None:
        self._depth = 0
        self._backticks = 0
        self._tail = ""
        self._seen = ""
        self._headless = False
        self._exhausted = False
        self._ignore_code = ignore_code

    def feed(self, content: str, *, final: bool = False) -> tuple[bool, str] | None:
        """Return (reasoning found, following text) once the prefix is resolved."""
        self._seen += content
        result = self._advance(content, final=final)
        if result == (False, "") and self._exhausted and not self._ignore_code:
            return self._retry_ignoring_code()
        return result

    def _retry_ignoring_code(self) -> tuple[bool, str] | None:
        return _LeadingReasoning(ignore_code=True).feed(self._seen, final=True)

    @property
    def may_be_answer(self) -> bool:
        return self._headless

    def _advance(self, content: str, *, final: bool) -> tuple[bool, str] | None:
        text = self._tail + content
        self._tail = ""
        offset = 0
        if self._depth == 0:
            text = text.lstrip()
            opening = text[:len(_OPEN)].lower()
            if opening == _OPEN:
                self._depth = 1
                offset = len(_OPEN)
            else:
                lead = text[:len(_EMO)].lower()
                if lead == _EMO:
                    return False, ""
                if not final and (_OPEN.startswith(opening) or _EMO.startswith(lead)):
                    self._tail = text
                    return None
                self._headless = True
                self._depth = 1

        while match := _SPECIAL.search(text, offset):
            index = match.start()
            offset = index + 1
            if text[index] == "`":
                end = _BACKTICKS.match(text, index).end()
                if end == len(text) and not final:
                    self._tail = text[index:]
                    return None
                offset = end
                if self._ignore_code:
                    continue
                count = end - index
                if not self._backticks:
                    self._backticks = count
                elif count == self._backticks or count > self._backticks >= 3:
                    self._backticks = 0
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
                if self._ignore_code and (text[index - 1:index] == "`" or text[offset:offset + 1] == "`"):
                    continue
                if tag[0][1] != "/":
                    self._depth += not self._headless
                    continue
                self._depth -= 1
                if self._depth:
                    continue
                if not self._headless:
                    return True, text[offset:]
                answer = text[offset:].lstrip()
                if not final and len(answer) < len(_EMO) and _EMO.startswith(answer.lower()):
                    self._depth = 1
                    self._tail = text[index:]
                    return None
                return (True, text[offset:]) if answer[:len(_EMO)].lower() == _EMO else (False, "")
            elif not final:
                suffix = text[index:index + len(_CLOSE)].lower()
                if _OPEN.startswith(suffix) or _CLOSE.startswith(suffix):
                    self._tail = text[index:]
                    return None

        self._exhausted = final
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
            try:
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
            except Exception:
                if pending and reasoning is not None and reasoning.may_be_answer:
                    for resolved in pending:
                        yield resolved
                raise

        # An unclosed opener can be literal. Release it on normal completion.
        if pending and reasoning is not None:
            for resolved in _resolved_chunks(pending, *reasoning.feed("", final=True)):
                yield resolved

    return visible
