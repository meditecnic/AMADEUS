"""Separate a leading, paired reasoning block from the answer."""

from __future__ import annotations

import inspect
import re
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing
from functools import wraps
from typing import Any, Literal, ParamSpec, overload

_OPEN = "<think>"
_CLOSE = "</think>"
_EMO = "[emo:"
_TAG = re.compile(r"</?think>", re.IGNORECASE | re.ASCII)
_BACKTICKS = re.compile(r"`+")
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
_SPECIAL = re.compile(f"[<`{''.join(_QUOTES)}]")
# Templates whose generation prompt ends in an open "<think>", so replies carry only the closer:
# MiniMax-M2/M2.1 ("]~b]ai\n<think>\n", chat_template.jinja), Qwen3 *-Thinking-2507 ("<|im_start|>assistant\n<think>\n", tokenizer_config.json).
_OPENS_IN_PROMPT = re.compile(r"(?<![\w-])(?:minimax-m2(?:\.1)?|qwen3[\w.-]*-thinking-2507)(?![\w.-])", re.IGNORECASE)


class _LeadingReasoning:
    def __init__(self, opened_in_prompt: bool = False, plain: set[int] | None = None) -> None:
        self._depth = 0
        self._backticks = 0
        self._span = 0
        self._tail = ""
        self._seen = ""
        self._opened_in_prompt = opened_in_prompt
        self._plain = plain

    @overload
    def feed(self, content: str, *, final: Literal[True]) -> tuple[bool, str]: ...

    @overload
    def feed(self, content: str, *, final: Literal[False] = False) -> tuple[bool, str] | None: ...

    @overload
    def feed(self, content: str, *, final: bool = False) -> tuple[bool, str] | None: ...

    def feed(self, content: str, *, final: bool = False) -> tuple[bool, str] | None:
        """Return (paired block found, following text) once the prefix is resolved."""
        self._seen += content
        result = self._advance(content, final=final)
        if self._plain is not None or result != (False, "") or not self._backticks:
            return result
        return self._reread_without_unpaired_backticks()

    def _reread_without_unpaired_backticks(self) -> tuple[bool, str]:
        plain: set[int] = set()
        while True:
            scan = _LeadingReasoning(self._opened_in_prompt, plain)
            result = scan._advance(self._seen, final=True)
            if not scan._backticks:
                return result
            plain.add(scan._span)

    @overload
    def _advance(self, content: str, *, final: Literal[True]) -> tuple[bool, str]: ...

    @overload
    def _advance(self, content: str, *, final: Literal[False]) -> tuple[bool, str] | None: ...

    @overload
    def _advance(self, content: str, *, final: bool) -> tuple[bool, str] | None: ...

    def _advance(self, content: str, *, final: bool) -> tuple[bool, str] | None:
        text = self._tail + content
        self._tail = ""
        offset = 0
        if self._depth == 0:
            text = text.lstrip()
            opening = text[:len(_OPEN)].lower()
            if opening == _OPEN:
                offset = len(_OPEN)
            elif self._opened_in_prompt and text[:len(_EMO)].lower() == _EMO:
                return False, ""
            elif not final and (_OPEN.startswith(opening) or (self._opened_in_prompt and _EMO.startswith(text.lower()))):
                self._tail = text
                return None
            elif not self._opened_in_prompt:
                return False, ""
            self._depth = 1

        while match := _SPECIAL.search(text, offset):
            index = match.start()
            offset = index + 1
            if backticks := _BACKTICKS.match(text, index):
                end = backticks.end()
                if end == len(text) and not final:
                    self._tail = text[index:]
                    return None
                offset = end
                if index in (self._plain or ()):
                    continue
                count = end - index
                if not self._backticks:
                    self._backticks = count
                    self._span = index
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
        if content or chunk.get("tool_calls") or chunk.get("replay"):
            yield {**chunk, "content": content or None}


def visible_model_stream(
    stream: Callable[_P, AsyncGenerator[_Chunk, None]],
) -> Callable[_P, AsyncGenerator[_Chunk, None]]:
    @wraps(stream)
    async def visible(*args: _P.args, **kwargs: _P.kwargs) -> AsyncGenerator[_Chunk, None]:
        arguments = inspect.signature(stream).bind_partial(*args, **kwargs).arguments
        model = arguments.get("model") or getattr(arguments.get("self"), "model", "")
        reasoning: _LeadingReasoning | None = _LeadingReasoning(bool(_OPENS_IN_PROMPT.search(str(model))))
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
