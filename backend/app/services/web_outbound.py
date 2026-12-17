"""What one turn may send out to the web (DESIGN O1, O3).

Search words and links come only from the person's own line. A search query the model or the router proposes is cut
down to the words that appear in that line. When none do and the proposal is plain words in another language, the
person's own last question goes instead; a question that carries a number, address or account detail never stands in,
and a proposal with a site filter or an address never gets a stand-in. A lookup the person asked for sends one
clause, the last that asks, never the rest of the line. Links never go out as search words.
A link ends where the person sees it end. It is read at once only when the line asks the assistant to read it; a
model that can call tools may also choose to read it. A line saying not to open or send the link out stops both.
One round of lookups per turn: once outside text has entered the turn, nothing more goes out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from app.agent_tools import WEB_FETCH_TOOL
from app.services.search import SearchEvidenceError, SearchResponse, search_service

WebExecutor = Callable[[str, str], Awaitable[str]]

MAX_LINKS = 3
MAX_QUERY_CHARS = 400
_DENSE = (
    "\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31a0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
    "\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af"
)
_WIDE_MARKS = "\u2000-\u206f\u3000-\u303f\ufe30-\ufe4f\uff00-\uff65\uffe0-\uffef"
_LINK = re.compile(f"https?://[^\\s<>\"'`{_DENSE}{_WIDE_MARKS}]+", re.IGNORECASE)
_LINK_TAIL = ".,;:!?)]}>"
_PIECE = re.compile(f"(?P<dense>[{_DENSE}]+)|(?P<word>[^\\W_{_DENSE}]+)")
_READ_VERB = r"(?:看看|看一下|看下|看一看|瞧瞧|读一下|读读|读下|读一读|阅读|总结|概括|归纳|摘要|翻译|解读)(?![完过了好])"
_CLAUSE_MARKS = "，,。.!！?？;；:："
_READ_ASKED = re.compile(
    rf"(?:帮我|帮忙|替我|给我|请你|请帮|麻烦你|麻烦帮|你)[^{_CLAUSE_MARKS}我自]{{0,12}}?{_READ_VERB}"
    rf"|(?:^|[{_CLAUSE_MARKS}\n])\s*(?:请|麻烦)?{_READ_VERB}"
    r"|(?:讲|写|说)(?:了|的)?(?:什么|啥)|什么内容|内容是(?:什么|啥)"
    r"|読んで(?:くれ|ください|ほしい|みて|$|[\s。、！？!?])|見て(?:くれ|ください|ほしい|みて)"
    r"|要約して|まとめて(?:くれ|ください|ほしい|$|[\s。、！？!?])|何が書いて|何て書いて"
    r"|\b(?:can|could|would|will)\s+you\b[^.!?\n]{0,40}?\b(?:read|open|check|summari[sz]e|translate|look\s+at)\b"
    r"|(?:^|[.!?;:\n])\s*(?:please\s+)?(?:read|open|check|summari[sz]e|translate|look\s+at)\b"
    r"|\bplease\s+(?:read|open|check|summari[sz]e|translate|look\s+at)\b"
    r"|\bwhat\b[^.!?\n]*\bsays?\b|\bwhat'?s\s+(?:this|it|that)\s+about\b|\btl;?dr\b",
    re.IGNORECASE,
)
_READ_DECLINED = re.compile(
    r"(?<![要用])(?:别|不要|不用|勿|不许|不准)(?:去|帮我)?(?:访问|打开|点开|点|看|读|查|抓)|"
    r"(?:别|不要|不许|不准|勿)把[\s\S]{0,40}?(?:发|传|给|贴|泄露)|先记着|先存着|先收着|记一下|存一下|"
    r"開かないで|読まないで|見ないで|アクセスしないで|送らないで|"
    r"\b(?:don'?t|do\s+not|never)\s+(?:open|read|visit|click|fetch|check|send|share|post)\b|"
    r"\bsave\s+(?:this|it)\b|\bfor\s+later\b",
    re.IGNORECASE,
)

def _clause_pattern(marks: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?P<text>(?:[^{marks}\n,.!?;:]|[,.!?;:](?!\s|$))+)(?P<end>[{marks}\n,.!?;:]*)"
    )


_CLAUSE = _clause_pattern("，。！？；：")
_CLAUSE_JA = _clause_pattern("，。！？；：、")
_KANA = re.compile("[\u3040-\u30ff]")
_REQUEST = re.compile(
    r"(?:帮我|帮忙|替我|给我|请|麻烦)[^，。！？；：\n]{0,4}?(?:查|搜)(?![出到过了完着])"
    r"|(?:查|搜)(?:一下|一搜|查|搜|下)|(?:查询|搜索)(?:一下|下)|^\s*(?:查询|搜索)(?![出到过了完着])"
    r"|検索して|調べて|調べる|検索する"
    r"|\b(?:search|look\s+up|google)\b",
    re.IGNORECASE,
)
_NARRATIVE = re.compile(r"(?:查询|查|搜索|搜|検索|調べ)(?:了|到|出|过|完|着)|查出")
_QUESTION = re.compile(
    r"吗|呢|什么|怎么|怎样|如何|哪|几|多少|为什么|是否|有没有|能不能|可不可以|"
    r"何|どう|どこ|いつ|ですか|教えて|\b(?:what|how|where|when|which|why|who)\b",
    re.IGNORECASE,
)
_ID_SHAPES = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|[A-Za-z]{1,6}[-_]?\d{3,}|\d{5,}|[零〇一二三四五六七八九幺]{6,}"
    r"|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][\s·-]?[A-Z0-9]{5,6}"
    r"|\b(?:apt|apartment|room|rm|suite|ste|unit|flat|floor|fl|bldg|building|block|lot|ext)\.?\s*[A-Za-z]?\d"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|\d+\s*(?:号|栋|幢|单元|室|楼|座|弄|巷|层|丁目|番地|番)"
    r"|[零〇一二三四五六七八九十百]+\s*(?:栋|幢|单元|室|楼|弄|巷|丁目|番地|号楼|号院|号室)"
    r"|[A-Za-z]\s*(?:座|栋|楼)|丁目|番地|〒|(?:\bno\.?|#)\s*\d"
    r"|(?:手机|电话|座机|微信|护照|车牌|身份证|银行卡|门牌|房间)(?:号码|号)"
    r"|(?:护照|车牌|微信)\s*[:：]?\s*[A-Za-z0-9_-]{4,}"
    r"|住址|地址|住所|编号|单号|账号|卡号|密码|身份证|番号|パスワード|비밀번호|주소|전화번호|여권"
    r"|\b(?:password|address|passport|ssn|account\s+number|phone\s+number|e-?mail)\b",
    re.IGNORECASE,
)
_PUBLIC_NUMBER = re.compile(
    r"(?<!\d)(?:19|20)\d\d(?!\d)|(?<![A-Za-z0-9_-])[A-Za-z]{2,}\s?v?\d{1,2}(?:\.\d+){0,2}(?![\d._-])"
)
_INDUCED = re.compile(
    r"\bsite\s*:|\binurl\s*:|https?:|@|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b", re.IGNORECASE,
)

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
REPORTED_ONLY_WHEN_ASKED = frozenset({"outbound_closed", "link_not_in_message", "query_not_in_message", "unknown_tool"})


def links_in(text: str) -> list[str]:
    found: list[str] = []
    for match in _LINK.finditer(text or ""):
        link = match.group(0)
        while link[-1] in _LINK_TAIL and not (link[-1] == ")" and link.count("(") >= link.count(")")):
            link = link[:-1]
        if link.split("://", 1)[1] and link not in found:
            found.append(link)
    return found[:MAX_LINKS]


def _lines_without_links(text: str) -> list[str]:
    return [" ".join(_LINK.sub(" ", line).split()) for line in (text or "").splitlines()]


def _dense_spans(run: str, haystack: str) -> Iterator[str]:
    start = 0
    while start < len(run):
        end = len(run)
        while end > start and run[start:end] not in haystack:
            end -= 1
        if end - start > 1 or (end > start and len(run) == 1):
            yield run[start:end]
        start = max(end, start + 1)


def _pieces(token: str, haystack: str) -> Iterator[str]:
    for match in _PIECE.finditer(token):
        if match.lastgroup == "dense":
            yield from _dense_spans(match.group().casefold(), haystack)
        elif match.group().casefold() in haystack:
            yield match.group()


def outbound_query(person: str, proposed: Any) -> str:
    haystack = " ".join(_LINK.sub(" ", person or "").split()).casefold()
    kept: list[str] = []
    for token in _LINK.sub(" ", str(proposed or "")).split():
        if not _PIECE.search(token):
            continue
        pieces = [token] if token.casefold() in haystack else _pieces(token, haystack)
        kept.extend(piece for piece in pieces if piece not in kept)
    return " ".join(kept)[:MAX_QUERY_CHARS]


def _clauses(text: str) -> list[tuple[str, str]]:
    found = []
    for line in _lines_without_links(text):
        pattern = _CLAUSE_JA if _KANA.search(line) else _CLAUSE
        found.extend((match["text"].strip(), match["end"]) for match in pattern.finditer(line) if match["text"].strip())
    return found


def _identifying(text: str) -> bool:
    return bool(_ID_SHAPES.search(text) or re.search(r"[\d０-９]", _PUBLIC_NUMBER.sub(" ", text)))


def asked_query(person: str, asks: Callable[[str], bool]) -> str:
    asked = [text for text, _ in _clauses(person) if asks(text) and not _NARRATIVE.search(text)]
    requests = [text for text in asked if _REQUEST.search(text)]
    return (requests or asked or [""])[-1][:MAX_QUERY_CHARS]


def question_query(person: str) -> str:
    questions = [
        text for text, end in _clauses(person)
        if (("?" in end or "？" in end) or _QUESTION.search(text)) and not _identifying(text)
    ]
    return questions[-1][:MAX_QUERY_CHARS] if questions else ""


def _translated(proposed: Any) -> bool:
    text = str(proposed or "").strip()
    return bool(text) and not _INDUCED.search(text)


def _tool_name(tool: Any) -> str:
    return str(((tool or {}).get("function") or {}).get("name") or "")


def first_round_web_tools(planned: list | None, *, search: bool, read: bool) -> list | None:
    if planned is None:
        return None
    web_capable = any(_tool_name(tool) == "web_search" for tool in planned)
    tools = planned if search else [tool for tool in planned if _tool_name(tool) not in WEB_TOOL_NAMES]
    return [*tools, WEB_FETCH_TOOL] if web_capable and read else tools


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
    asks: Callable[[str], bool] | None = None
    closed: bool = False
    links: list[str] = field(init=False)
    asked_links: list[str] = field(init=False)
    lookups: list[Lookup] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)

    def __post_init__(self) -> None:
        words = _LINK.sub("\n", self.person or "")
        self.links = [] if _READ_DECLINED.search(words) else links_in(self.person)
        self.asked_links = self.links if _READ_ASKED.search(words) else []

    def close(self) -> None:
        """Outside text is in the turn now: nothing more goes out."""
        self.closed = True

    def asked_search(self) -> str:
        return asked_query(self.person, self.asks) if self.asks else ""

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
            proposed = args.get("query")
            query = outbound_query(self.person, proposed) or (question_query(self.person) if _translated(proposed) else "")
            if not query:
                return self._refuse(name, "query_not_in_message")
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
