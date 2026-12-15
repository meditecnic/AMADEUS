"""What one turn may send out to the web (DESIGN O1, O3).

Search words and links come only from the person's own line: a search query the model proposes is used only when
every word of it is in that line, otherwise the line itself is sent; a link is read only when it appears verbatim in
the line. One round of lookups per turn: once outside text has entered the turn, nothing more goes out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent_tools import WEB_FETCH_TOOL, WEB_SEARCH_TOOL
from app.services.search import SearchEvidenceError, SearchResponse, search_service

WebExecutor = Callable[[str, str], Awaitable[str]]

MAX_LINKS = 3
MAX_QUERY_CHARS = 400
_LINK = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_LINK_TAIL = ".,;:!?)]}>…。，、；：！？）」』】》"
_WORD = re.compile(r"[0-9a-z]+")
_CJK_RUN = re.compile(
    "[\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af]+"
)

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
REPORTED_ONLY_WHEN_ASKED = frozenset({"outbound_closed", "link_not_in_message", "unknown_tool"})


def links_in(text: str) -> list[str]:
    found: list[str] = []
    for match in _LINK.finditer(text or ""):
        link = match.group(0).rstrip(_LINK_TAIL)
        if "://" in link and link.split("://", 1)[1] and link not in found:
            found.append(link)
    return found[:MAX_LINKS]


def _grounded(proposal: str, person: str) -> bool:
    haystack = person.casefold()
    lowered = proposal.casefold()
    for word in _WORD.findall(lowered):
        if word not in haystack:
            return False
    for run in _CJK_RUN.findall(lowered):
        pieces = [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
        if any(piece not in haystack for piece in pieces):
            return False
    return bool(_WORD.search(lowered) or _CJK_RUN.search(lowered))


def outbound_query(person: str, proposed: Any) -> str:
    line = " ".join((person or "").split())[:MAX_QUERY_CHARS]
    proposal = " ".join(str(proposed or "").split())[:MAX_QUERY_CHARS]
    return proposal if proposal and _grounded(proposal, line) else line


def _tool_name(tool: Any) -> str:
    return str(((tool or {}).get("function") or {}).get("name") or "")


def first_round_web_tools(planned: list | None, *, search: bool, read: bool) -> list | None:
    if planned is None:
        return None
    web_capable = any(_tool_name(tool) == "web_search" for tool in planned)
    tools = [tool for tool in planned if _tool_name(tool) not in WEB_TOOL_NAMES]
    if web_capable and search:
        tools.append(WEB_SEARCH_TOOL)
    if web_capable and read:
        tools.append(WEB_FETCH_TOOL)
    return tools


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


@dataclass(slots=True)
class Lookup:
    tool: str
    query: str
    response: SearchResponse | None


@dataclass(slots=True)
class Refusal:
    tool: str
    reason: str
    hint: str | None = None


@dataclass
class TurnOutbound:
    person: str
    execute: WebExecutor
    closed: bool = False
    links: list[str] = field(init=False)
    lookups: list[Lookup] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.links = links_in(self.person)

    def close(self) -> None:
        """Outside text is in the turn now: nothing more goes out (O3)."""
        self.closed = True

    def can_search(self) -> bool:
        return not self.closed and search_service.can_search()

    def can_read_links(self) -> bool:
        return not self.closed and bool(self.links) and search_service.can_fetch()

    async def run(self, name: str, arguments: Any) -> str | None:
        args = _arguments(arguments)
        if self.closed:
            return self._refuse(name, "outbound_closed")
        if name == "web_search":
            if not search_service.can_search():
                return self._unavailable(name, "no_search_service")
            query = outbound_query(self.person, args.get("query"))
            sent = {"query": query}
        elif name == "web_fetch":
            query = str(args.get("url") or "").strip()
            if query not in self.links:
                return self._refuse(name, "link_not_in_message")
            if not search_service.can_fetch():
                return self._unavailable(name, "no_fetch_service")
            sent = {"url": query}
        else:
            return self._refuse(name, "unknown_tool")
        try:
            body = await self.execute(name, json.dumps(sent, ensure_ascii=False))
        except SearchEvidenceError as exc:
            return self._refuse(name, exc.reason, exc.hint)
        self.lookups.append(Lookup(name, query, getattr(body, "response", None)))
        return body

    def _unavailable(self, name: str, reason: str) -> None:
        if not search_service.is_enabled():
            return self._refuse(name, "search_disabled")
        return self._refuse(name, reason, search_service.lookup_hint())

    def _refuse(self, name: str, reason: str, hint: str | None = None) -> None:
        self.refusals.append(Refusal(name, reason, hint))
        return None

    def sources(self) -> list[dict[str, Any]]:
        return [
            {"title": lookup.query, "kind": "sources", "query": lookup.query, "via": lookup.response.via,
             "untrusted": True, "items": list(lookup.response.items)}
            for lookup in self.lookups if lookup.response is not None
        ]


def refusal_status(refusal: Refusal) -> dict[str, str]:
    return {
        "type": "status", "dsk": "thinking", "state": "thinking", "tts": "idle",
        "tool": refusal.tool,
        "reason": refusal.hint or "lookup_failed",
    }
