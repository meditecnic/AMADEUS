"""What one turn may send out to the web (DESIGN O1, O3).

The model decides when to search and in which words. What bounds it never reads the words: a page opens only by a
complete address the person wrote or a search returned, a turn makes a limited number of lookups, and each one is
shown to the person. An address inside a page or an attachment is never one the model may open, so text from outside
cannot build an address that carries something out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urldefrag, urlsplit, urlunsplit

from app.services.search import SearchEvidenceError, SearchResponse, search_service

WebExecutor = Callable[[str, str], Awaitable[str]]

MAX_LOOKUPS = 8
MAX_QUERY_CHARS = 400
WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})

_RUN = "[^\\s<>\"'`]"
_LINK = re.compile(
    f"https?://(?:(?!https?://){_RUN})+"
    f"|(?<![a-z0-9_.@/-])(?:[a-z0-9-]+\\.)+[a-z]{{2,}}(?::\\d+)?(?:/(?:(?!https?://){_RUN})*)?(?![a-z0-9_@-])",
    re.IGNORECASE,
)
_LINK_TAIL = ".,;:!?)]}>"
_MAX_LINK_CHARS = 2048
_ESCAPE = re.compile("%([0-9a-f]{2})", re.IGNORECASE)
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def written_links(text: str) -> list[str]:
    """Where the person wrote an address, with whatever they typed right after it."""
    found: list[str] = []
    position, text = 0, text or ""
    while match := _LINK.search(text, position):
        run = match.group(0)
        ascii_part = next((index for index, char in enumerate(run) if not char.isascii()), len(run))
        # Text without spaces can hold a second address right after the first.
        position = match.start() + max(ascii_part, 1)
        found.append(run[:_MAX_LINK_CHARS])
    return found


def _readings(run: str) -> Iterator[str]:
    """Chinese and Japanese may be part of an address or the sentence going on: each place it can end is one reading."""
    for end in (len(run), *(index for index, char in enumerate(run) if not char.isascii())):
        link = run[:end]
        while link and link[-1] in _LINK_TAIL and not (link[-1] == ")" and link.count("(") >= link.count(")")):
            link = link[:-1]
        if link:
            yield link if "://" in link else f"https://{link}"


def _escaped(part: str) -> str:
    def spell(match: re.Match) -> str:
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else match[0].upper()

    return quote(_ESCAPE.sub(spell, part), safe="!#$%&'()*+,/:;=?@[]~")


def _address(url: str) -> str:
    """Spellings of one address compare equal; path, query and fragment must otherwise match to the letter."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    if not parts.netloc:
        return ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), _escaped(parts.path) or "/",
                       _escaped(parts.query), _escaped(parts.fragment)))


def _opens(wanted: str, link: str) -> bool:
    """The fragment never leaves the browser, so leaving it out names the same page; adding one does not."""
    address = _address(link)
    return bool(address) and wanted in (address, urldefrag(address).url)


@dataclass(slots=True)
class Lookup:
    tool: str
    query: str
    response: SearchResponse | None


class LookupFailed(Exception):
    """A lookup that brought nothing back; `hint` is set when the person can do something about it."""

    def __init__(self, code: str, *, service: bool = False, hint: str | None = None):
        super().__init__(code)
        self.code = code
        self.service = service
        self.hint = hint


@dataclass
class TurnOutbound:
    execute: WebExecutor
    person: list[str] = field(default_factory=list)
    lookups: list[Lookup] = field(default_factory=list)
    started: int = 0
    results: list[str] = field(default_factory=list)

    @property
    def spent(self) -> bool:
        return self.started >= MAX_LOOKUPS

    def close(self) -> None:
        """The turn has to end: every further lookup is told the limit is reached."""
        self.started = MAX_LOOKUPS

    def take_up(self, lookups: list[Lookup]) -> None:
        """Lookups of the reply before this one that were made for words she did not get to say."""
        for lookup in lookups:
            self._keep(lookup)

    def _keep(self, lookup: Lookup) -> None:
        self.lookups.append(lookup)
        if lookup.tool == "web_search" and lookup.response is not None:
            self.results.extend(item["url"] for item in lookup.response.items)

    def reserve(self, name: str, arguments: dict[str, Any]) -> str:
        """The words or the address this lookup will send out; raises when nothing will go out."""
        target = self._target(name, arguments)
        if self.spent:
            raise LookupFailed("lookup_limit")
        available = search_service.can_search() if name == "web_search" else search_service.can_fetch()
        if not available:
            raise LookupFailed("no_service", service=True, hint=search_service.lookup_hint())
        self.started += 1
        return target

    def _target(self, name: str, arguments: dict[str, Any]) -> str:
        if name == "web_search":
            query = " ".join(str(arguments.get("query") or "").split())[:MAX_QUERY_CHARS]
            if not query:
                raise LookupFailed("empty_query")
            return query
        wanted = _address(str(arguments.get("url") or ""))
        written = (link for line in self.person for run in written_links(line) for link in _readings(run))
        for link in (*self.results, *written) if wanted else ():
            if _opens(wanted, link):
                return link
        raise LookupFailed("unknown_address")

    async def run(self, name: str, target: str) -> str:
        sent = {"query": target} if name == "web_search" else {"url": target if target.isascii() else _address(target)}
        try:
            body = await self.execute(name, json.dumps(sent, ensure_ascii=False))
        except SearchEvidenceError as exc:
            raise LookupFailed(exc.reason, service=True, hint=exc.hint) from exc
        response = getattr(body, "response", None)
        self._keep(Lookup(name, target, response))
        return str(body)

    def sources(self) -> list[dict[str, Any]]:
        return [
            {"title": lookup.query, "kind": "sources", "query": lookup.query, "via": lookup.response.via,
             "untrusted": True, "items": list(lookup.response.items)}
            for lookup in self.lookups if lookup.response is not None
        ]
