"""What one turn may send out to the web (DESIGN O1, O3).

The model decides when to search and in which words. What bounds it never reads the words: a page opens only by a
complete address the person wrote or a search returned, a turn makes a limited number of lookups, and each one is
shown to the person. An address inside a page or an attachment is never one the model may open, so text from outside
cannot build an address that carries something out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.services.search import SearchEvidenceError, SearchResponse, search_service

WebExecutor = Callable[[str, str], Awaitable[str]]

MAX_LOOKUPS = 8
MAX_QUERY_CHARS = 400
WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})

_DENSE = (
    "\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31a0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
    "\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af"
)
_WIDE_MARKS = "\u2000-\u206f\u3000-\u303f\ufe30-\ufe4f\uff00-\uff65\uffe0-\uffef"
_ENDS = f"\\s<>\"'`{_DENSE}{_WIDE_MARKS}"
_LINK = re.compile(
    f"https?://[^{_ENDS}]+|(?<![a-z0-9_.@/-])(?:[a-z0-9-]+\\.)+[a-z]{{2,}}(?::\\d+)?(?:/[^{_ENDS}]*)?(?![a-z0-9_@-])",
    re.IGNORECASE,
)
_LINK_TAIL = ".,;:!?)]}>"


def links_in(text: str) -> list[str]:
    """Addresses as the person wrote them; one without a scheme is read as https."""
    found: list[str] = []
    for match in _LINK.finditer(text or ""):
        link = match.group(0)
        while link[-1] in _LINK_TAIL and not (link[-1] == ")" and link.count("(") >= link.count(")")):
            link = link[:-1]
        if "://" not in link:
            link = f"https://{link}"
        if link.split("://", 1)[1] and link not in found:
            found.append(link)
    return found


def _address(url: str) -> str:
    """Spellings of one address compare equal; path, query and fragment must match to the letter."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, parts.fragment))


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
    known: dict[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.known = {_address(link): link for line in self.person for link in links_in(line)}

    @property
    def spent(self) -> bool:
        return self.started >= MAX_LOOKUPS

    def target(self, name: str, arguments: dict[str, Any]) -> str:
        """The words or the address this lookup sends out."""
        if name == "web_search":
            query = " ".join(str(arguments.get("query") or "").split())[:MAX_QUERY_CHARS]
            if not query:
                raise LookupFailed("empty_query")
            return query
        link = self.known.get(_address(str(arguments.get("url") or "")))
        if link is None:
            raise LookupFailed("unknown_address")
        return link

    async def run(self, name: str, target: str) -> str:
        if self.spent:
            raise LookupFailed("lookup_limit")
        self.started += 1
        available = search_service.can_search() if name == "web_search" else search_service.can_fetch()
        if not available:
            raise LookupFailed("no_service", service=True, hint=search_service.lookup_hint())
        sent = {"query" if name == "web_search" else "url": target}
        try:
            body = await self.execute(name, json.dumps(sent, ensure_ascii=False))
        except SearchEvidenceError as exc:
            raise LookupFailed(exc.reason, service=True, hint=exc.hint) from exc
        response = getattr(body, "response", None)
        self.lookups.append(Lookup(name, target, response))
        if name == "web_search" and response is not None:
            for item in response.items:
                self.known.setdefault(_address(item["url"]), item["url"])
        return str(body)

    def sources(self) -> list[dict[str, Any]]:
        return [
            {"title": lookup.query, "kind": "sources", "query": lookup.query, "via": lookup.response.via,
             "untrusted": True, "items": list(lookup.response.items)}
            for lookup in self.lookups if lookup.response is not None
        ]
