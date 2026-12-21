from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import InitVar, dataclass, field
from typing import Any

from app.agent_tools import WEB_FETCH_TOOL
from app.services.llm_interface import is_web_evidence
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
_NO_WEB = re.compile(
    r"(?:别|不要|不用|无需|不必|禁止|不准|勿|不许|不需要|不想让你)\s*(?:再|去|帮我|给我|在网上|上网|联网|在线|用工具)*"
    r"(?:搜|查|联网|上网|访问|检索|浏览|用工具)"
    r"|(?:検索|調べ|アクセス)(?:しないで|ないで|は不要|なくて|ずに)|ネットを使わず"
    r"|\b(?:don['’]?t|do not|never|without|no)\s+(?:use\s+)?(?:the\s+)?(?:web\s+)?"
    r"(?:search|look(?:ing)?\s+up|browse|browsing|go online|internet|web\b|googl)", re.I,
)
_ID_SHAPES = re.compile(
    r"@"
    r"|[A-Za-z]{1,6}[-_]?\d{3,}|\d{5,}|[零〇一二三四五六七八九幺]{6,}"
    r"|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][\s·-]?[A-Z0-9]{5,6}"
    r"|\b(?:apt|apartment|room|rm|suite|ste|unit|flat|floor|fl|bldg|building|block|lot|ext)\.?\s*[A-Za-z]?\d"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|\d+\s*(?:号|栋|幢|单元|室|楼|座|弄|巷|层|丁目|番地|番)"
    r"|[零〇一二三四五六七八九十百]+\s*(?:栋|幢|单元|室|楼|弄|巷|丁目|番地|号楼|号院|号室)"
    r"|[A-Za-z]\s*(?:座|栋|楼)|丁目|番地|〒|(?:\bno\.?|#)\s*\d"
    r"|(?:手机|电话|座机|微信|护照|车牌|身份证|银行卡|门牌|房间)(?:号码|号)"
    r"|(?:护照|车牌|微信)\s*[:：]?\s*[A-Za-z0-9_-]{4,}"
    r"|住址|地址|住所|帐号|微信号|邮箱|пароль|编号|单号|账号|卡号|密码|身份证|番号|パスワード|비밀번호|주소|전화번호|여권"
    r"|\b(?:password|address|passport|ssn|account\s+number|phone\s+number|e-?mail)\b",
    re.IGNORECASE,
)
_PUBLIC_NUMBER = re.compile(
    r"(?<!\d)(?:19|20)\d\d(?!\d)|(?<![A-Za-z0-9_-])[A-Za-z]{2,}\s?v?\d{1,2}(?:\.\d+){0,2}(?![\d._-])"
)
_INDUCED = re.compile(
    r"site\s*:|inurl\s*:|https?:|@|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?![a-z])", re.IGNORECASE,
)

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
REPORTED_ONLY_WHEN_ASKED = frozenset({"outbound_closed", "link_not_in_message", "unsafe_query", "unknown_tool"})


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


_DATE = re.compile(r"(?<![\w-])(?:19|20)\d\d[-/.](?:0?[1-9]|1[012])[-/.](?:0?[1-9]|[12]\d|3[01])(?![\d-])")
_CONTACT = re.compile(r"(?<!\S)(?:[\w.+-]+@[\w.-]+|\+?\d{7,15})(?!\S)")
_HEALTH_TERMS = (
    re.compile(r"头疼|头痛|頭痛|頭が痛|headaches?", re.I),
    re.compile(r"糖尿病|diabet(?:es|ic)", re.I),
    re.compile(r"高血压|高血圧|hypertension|high blood pressure", re.I),
    re.compile(r"抑郁|うつ病|depression", re.I),
    re.compile(r"失眠|不眠|insomnia", re.I),
)
_PRIVATE = re.compile(
    r"住在|我住|家在|患有|确诊|我有|我得了|我患|体检|病情|病史|病历|电话|微信|帐号|邮箱|账号|"
    r"住所|診断|비밀번호|пароль|\b(?:i live|i have|diagnosed|account|password)\b", re.I,
)
_LABELLED_DETAIL = re.compile(
    r"(?:账号|帐号|微信|用户名|电话|身份证|护照|邮箱|密码|住址|地址|account|username|address)"
    r"\s*(?:是|为|is|[:：])?\s*([^\s,，。！？；;]+)", re.I,
)
_WORD = re.compile(rf"[{_DENSE}]{{2,}}|[^\W_{_DENSE}]{{3,}}")


def _normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _copies_private_text(token: str, private: str, public: str) -> bool:
    for word in _WORD.findall(_normalized(token)):
        if word in public or re.fullmatch(r"(?:今|明|昨|一)日", word):
            continue
        if re.match(f"[{_DENSE}]", word):
            if word in private:
                return True
            for i in range(len(word) - 2):
                part = word[i:i + 3]
                if part in private and part not in public:
                    return True
        elif re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", private):
            return True
    return False


def outbound_query(proposed: Any, *, private: str, public: str, protected: str, details: set[str]) -> str:
    if not isinstance(proposed, str) or len(proposed) > MAX_QUERY_CHARS:
        return ""
    text = unicodedata.normalize("NFKC", proposed)
    text = _CONTACT.sub(" ", text)
    if _identifying(_DATE.sub(" ", text)) and _normalized(text).strip("?!。") in private:
        return ""
    if _INDUCED.search(text) or any(unicodedata.category(c) == "Cf" for c in text):
        return ""
    for condition in _HEALTH_TERMS:
        if condition.search(private) and not condition.search(public):
            text = condition.sub(" ", text)
    kept = []
    for word in text.split():
        if _normalized(word).strip(".,!?。、「」()") in details:
            continue
        if _DATE.fullmatch(word):
            kept.append(word)
            continue
        if _copies_private_text(word, protected, public):
            return ""
        if _copies_private_text(word, private, public):
            continue
        if _identifying(word) and _normalized(word) in private and _normalized(word) not in public:
            continue
        kept.append(word)
    query = " ".join(kept)
    checked = _DATE.sub(" ", query)
    if _identifying(checked) or _INDUCED.search(query) or _NO_WEB.search(query) or "_" in query:
        return ""
    return query if any(c.isalpha() for c in query) else ""


def _tool_name(tool: Any) -> str:
    return str(((tool or {}).get("function") or {}).get("name") or "")


def first_round_web_tools(planned: list | None, *, search: bool, read: bool) -> list | None:
    if planned is None:
        return None
    web_capable = any(_tool_name(tool) == "web_search" for tool in planned)
    tools = planned if search else [tool for tool in planned if _tool_name(tool) not in WEB_TOOL_NAMES]
    return [*tools, WEB_FETCH_TOOL] if web_capable and read else tools


def web_arguments(raw: Any) -> dict[str, Any]:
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
    body: str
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
    history: InitVar[list | tuple] = ()
    system: InitVar[str] = ""
    closed: bool = False
    protected: str = field(init=False)
    private: str = field(init=False)
    public: str = field(init=False)
    details: set[str] = field(init=False, default_factory=set)
    links: list[str] = field(init=False)
    asked_links: list[str] = field(init=False)
    lookups: list[Lookup] = field(default_factory=list)
    empty_queries: list[str] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)

    def __post_init__(self, history, system) -> None:
        words = _LINK.sub("\n", self.person or "")
        self.closed = self.closed or bool(_NO_WEB.search(words))
        protected = [system]
        private = []
        public = []
        for row in [*history, {"role": "user", "content": self.person}]:
            content = row.get("content")
            if not isinstance(content, str):
                continue
            if row.get("role") != "user" or is_web_evidence(row):
                protected.append(content)
                continue
            details = _LABELLED_DETAIL.findall(content)
            self.details.update(_normalized(value) for value in details)
            private.extend(details)
            clauses = _clauses(content)
            for clause, _ in clauses:
                incidental = (
                    len(clauses) > 1 and not _REQUEST.search(clause)
                    and any(pattern.search(clause) for pattern in _HEALTH_TERMS)
                )
                if _identifying(clause) or _PRIVATE.search(clause) or incidental or any(value in clause for value in details):
                    private.append(clause)
                else:
                    public.append(clause)
        self.protected = _normalized("\n".join(protected))
        self.private = _normalized("\n".join(private))
        self.public = _normalized("\n".join(public))
        self.links = links_in(self.person) if words.strip() and not _READ_DECLINED.search(words) else []
        self.asked_links = self.links if _READ_ASKED.search(words) else []

    def close(self) -> None:
        self.closed = True

    def asked_search(self) -> str:
        return asked_query(self.person, self.asks) if self.asks else ""

    def query(self, proposed: Any) -> str:
        return outbound_query(proposed, private=self.private, public=self.public, protected=self.protected,
                              details=self.details)

    def can_search(self) -> bool:
        return not self.closed and search_service.can_search()

    def can_read_links(self) -> bool:
        return not self.closed and bool(self.links) and search_service.can_fetch()

    async def run(self, name: str, arguments: Any) -> Lookup | None:
        args = web_arguments(arguments)
        if self.closed:
            return self._refuse(name, "outbound_closed")
        if name == "web_search":
            if not search_service.can_search():
                return self._unavailable(name, "no_search_service")
            query = self.query(args.get("query"))
            if not query:
                return self._refuse(name, "unsafe_query")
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
            if name == "web_search" and exc.reason == "no_results":
                self.empty_queries.append(query)
            return self._refuse(name, exc.reason, exc.hint)
        lookup = Lookup(name, query, str(body), getattr(body, "response", None))
        self.lookups.append(lookup)
        return lookup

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
