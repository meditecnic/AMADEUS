"""Rate-limited multi-provider web search (Tavily / Firecrawl only; no DDG fallback)."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import re
import time
from typing import Any, Literal

import httpx

from app.db import get_db
from app.services.credentials import credential_store

logger = logging.getLogger(__name__)

SearchProviderId = Literal["tavily", "firecrawl"]

SEARCH_PROVIDERS: tuple[SearchProviderId, ...] = ("tavily", "firecrawl")
# Legacy single-key id remains the Tavily slot so existing installs keep working.
SEARCH_CREDENTIAL_ID = "search.tavily"
SEARCH_CREDENTIAL_BY_PROVIDER: dict[str, str] = {
    "tinyfish": "search.tinyfish",
    "exa": "search.exa",
    "tavily": "search.tavily",
    "firecrawl": "search.firecrawl",
}
SEARCH_ACTIVE_PROVIDER_ID = "search.active_provider"
SEARCH_ORDER_ID = "search.order"

_OUTBOUND_SEARCH_BLOCKED: ContextVar[str | None] = ContextVar("amadeus_outbound_search_blocked", default=None)


@contextmanager
def block_outbound_search(reason: str = "attachment_context"):
    token = _OUTBOUND_SEARCH_BLOCKED.set(reason)
    try:
        yield
    finally:
        _OUTBOUND_SEARCH_BLOCKED.reset(token)


def is_outbound_search_blocked() -> bool:
    return _OUTBOUND_SEARCH_BLOCKED.get() is not None
SEARCH_ENABLED_ID = "search.enabled"

SearchPoolId = Literal["tinyfish", "exa", "tavily", "firecrawl", "gemini_native"]
SEARCH_POOL: tuple[SearchPoolId, ...] = ("tinyfish", "exa", "tavily", "firecrawl", "gemini_native")
SEARCH_KEYED: tuple[SearchPoolId, ...] = ("tinyfish", "exa", "tavily", "firecrawl")


def _allowance(unit: str, period: str, quota: int | None, cost: int = 1) -> dict[str, Any]:
    return {"unit": unit, "cost_per_call": cost, "period": period, "quota": quota,
            "used_local": None, "resets_at": None, "exhausted_until": None}


_MIGRATION_RESERVE = "从旧版升级的那个月，本机用量含迁移预留（按旧版两家合并的次数预留），不是这家实扣。"

# Free allowances as each service published them in 2026-12; the console stays the authority.
SEARCH_POOL_INFO: dict[SearchPoolId, dict[str, Any]] = {
    "tinyfish": {
        "label": "TinyFish", "docs_url": "https://www.tinyfish.ai/", "retains_queries": False,
        "shared_allowance": False,
        "hint": "TinySearch 另有每分钟 30 次、每小时 500 次的限速。",
        "search": _allowance("requests", "day", None), "fetch": _allowance("requests", "day", 1000),
    },
    "exa": {
        "label": "Exa", "docs_url": "https://dashboard.exa.ai/api-keys", "retains_queries": True,
        "shared_allowance": False,
        "hint": "免费层没有零留存，查询可能被 Exa 保留；账户绑卡后超额会扣费。",
        "search": _allowance("requests", "month", 1400), "fetch": None,
    },
    "tavily": {
        "label": "Tavily", "docs_url": "https://app.tavily.com/home", "retains_queries": False,
        "shared_allowance": True,
        "hint": "搜索和读网页共用每月 1,000 credits；账户绑卡后超额会扣费，免费额度按官方控制台为准。" + _MIGRATION_RESERVE,
        "search": _allowance("credits", "month", 1000), "fetch": _allowance("credits", "month", 1000),
    },
    "firecrawl": {
        "label": "Firecrawl", "docs_url": "https://www.firecrawl.dev/app/api-keys", "retains_queries": False,
        "shared_allowance": True,
        "hint": "搜索和读网页共用每月 1,000 credits：搜一次扣 2，读一页扣 1；免费额度按官方控制台为准。" + _MIGRATION_RESERVE,
        "search": _allowance("credits", "month", 1000, 2), "fetch": _allowance("credits", "month", 1000),
    },
    "gemini_native": {
        "label": "Gemini 自带搜索", "docs_url": "https://aistudio.google.com/apikey", "retains_queries": False,
        "shared_allowance": False,
        "hint": "用 Gemini 的密钥，每月 5,000 次免费，用完就停在免费池。",
        "search": _allowance("requests", "month", 5000), "fetch": None,
    },
}
SEARCH_FALLBACK_NOTE = "按顺序试已配好的搜索服务，一家没结果或出错就换下一家。"
SEARCH_ENV_KEYS: dict[str, str] = {
    "tinyfish": "TINYFISH_API_KEY",
    "exa": "EXA_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
}

INJECTION_PATTERNS = re.compile(
    r"(ignore\s+previous|system\s+prompt|prompt\s+leak|output\s+the\s+above|"
    r"you\s+are\s+now|developer\s+mode)",
    re.I,
)

_SEARCH_FAILURE_MESSAGES = {
    "empty_query": "Web Search 没有收到有效查询。",
    "unsafe_query": "Web Search 请求未通过安全校验。",
    "no_results": "Web Search 没有返回可验证的结果，本轮未生成答案。",
    "unavailable": "Web Search 当前不可用，本轮未生成答案。",
}
_WORLD_CUP_RESULT = re.compile(
    r"(?:世界杯|world\s+cup|fifa)"
    r".*(?:冠军|冠军是|winner|champion|won|夺冠|结果|result)",
    re.I,
)
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_RELATIVE_YEAR = re.compile(r"今年|本届|this\s+year|current", re.I)


class SearchEvidenceError(RuntimeError):
    """A stable, redacted failure raised when search produced no usable evidence."""

    def __init__(self, code: str):
        self.code = code if code in _SEARCH_FAILURE_MESSAGES else "unavailable"
        super().__init__(_SEARCH_FAILURE_MESSAGES[self.code])


_ALLOWANCE_SPENT = {402, 432, 433}


def _period(period: str, moment: datetime) -> tuple[str, str]:
    """The ledger key of the period holding `moment`, and when the next one starts (UTC)."""
    if period == "day":
        start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        return start.date().isoformat(), (start + timedelta(days=1)).isoformat()
    start = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    following = (start + timedelta(days=32)).replace(day=1)
    return start.strftime("%Y-%m"), following.isoformat()


def _bucket(provider: str, capability: str) -> str:
    """The ledger row an allowance is counted in: one row for both uses where the service shares them."""
    return "shared" if SEARCH_POOL_INFO[provider]["shared_allowance"] else capability


def _key_tag(api_key: str) -> str:
    """Which key the service judged: a short digest, never the key itself."""
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


def normalize_search_provider(value: str | None) -> SearchProviderId:
    candidate = (value or "").strip().lower()
    if candidate in SEARCH_PROVIDERS:
        return candidate  # type: ignore[return-value]
    return "tavily"


def prepare_search_query(query: str, now: datetime | None = None) -> str:
    """Resolve current World Cup questions to a precise, authoritative query."""

    normalized = " ".join((query or "").split())
    if not _WORLD_CUP_RESULT.search(normalized):
        return normalized
    if re.search(r"历史|历届|all[- ]time|history", normalized, re.I):
        return normalized
    year_match = _YEAR.search(normalized)
    year = year_match.group(1) if year_match else str((now or datetime.now()).year)
    return (
        f"{year} FIFA World Cup final winner champion official result "
        "site:fifa.com"
    )


@dataclass(slots=True)
class SearchResponse:
    query: str
    source: str
    evidence: str
    degraded_reason: str | None = None
    cached: bool = False

    @property
    def failure_code(self) -> str | None:
        """Return a stable failure code instead of treating status text as evidence."""

        if self.degraded_reason in {"empty_query", "unsafe_query"}:
            return self.degraded_reason
        if self.source == "none":
            return "unavailable"
        if not self.evidence.strip() or self.evidence.strip().casefold() == "no results.":
            return "no_results"
        return None

    def render(self) -> str:
        suffix = f"\n[degraded: {self.degraded_reason}]" if self.degraded_reason else ""
        return f"[source: {self.source}]\n{self.evidence}{suffix}"


class SearchService:
    def __init__(self):
        self.minute_limit = 3
        self._calls: deque[float] = deque()
        self._cache: dict[str, tuple[float, SearchResponse]] = {}
        self._lock = asyncio.Lock()
        self._client: httpx.AsyncClient | None = None
        self._usage_cache: tuple[float, object] | None = None

    @staticmethod
    def configured_key(provider: str) -> str:
        """Read the latest write-only credential without requiring a restart."""

        cred_id = SEARCH_CREDENTIAL_BY_PROVIDER[provider]
        try:
            stored = credential_store.get(cred_id)
        except (OSError, ValueError):
            # Credential Manager read failures surface as OSError (WinError);
            # a bad id or undecodable blob as ValueError. Fall back to env.
            stored = None
        return stored or os.getenv(SEARCH_ENV_KEYS[provider], "")

    def _sending_key(self, provider: str) -> str:
        """Gemini's own search goes out under the model's key, which this service does not hold."""
        return self.configured_key(provider) if provider in SEARCH_CREDENTIAL_BY_PROVIDER else ""

    @staticmethod
    def _stored(key: str) -> str | None:
        try:
            return credential_store.get(key)
        except (OSError, ValueError):
            # Same store failure modes as configured_key: fall back to defaults.
            return None

    def get_order(self) -> list[SearchPoolId]:
        stored = self._stored(SEARCH_ORDER_ID)
        order = [item for item in (stored or "").split(",") if item in SEARCH_POOL]
        if not order:
            legacy = normalize_search_provider(self._stored(SEARCH_ACTIVE_PROVIDER_ID))
            order = [item for item in SEARCH_POOL if item != legacy]
            order.insert(order.index("tavily") if legacy == "firecrawl" else order.index("firecrawl"), legacy)
        return list(dict.fromkeys(order + [item for item in SEARCH_POOL if item not in order]))

    @staticmethod
    def set_order(order: list[str]) -> None:
        if sorted(order) != sorted(SEARCH_POOL):
            raise ValueError("order must list every search service once")
        credential_store.set(SEARCH_ORDER_ID, ",".join(order))

    def is_enabled(self) -> bool:
        return self._stored(SEARCH_ENABLED_ID) != "0"

    @staticmethod
    def set_enabled(enabled: bool) -> None:
        credential_store.set(SEARCH_ENABLED_ID, "1" if enabled else "0")

    def get_active_provider(self) -> SearchProviderId:
        return self._provider_order()[0]

    def promote(self, provider: SearchProviderId) -> None:
        """Try `provider` before the other open services, leaving the rest of the order where it was."""
        order = self.get_order()
        slots = [index for index, item in enumerate(order) if item in SEARCH_PROVIDERS]
        ranked = [provider, *(order[index] for index in slots if order[index] != provider)]
        for index, item in zip(slots, ranked):
            order[index] = item
        self.set_order(order)

    def fallback_candidates(self) -> list[SearchProviderId]:
        """Every service one search may reach, in the order it tries them."""
        return [provider for provider in self._provider_order() if self.provider_configured(provider)]

    def provider_configured(self, provider: str) -> bool:
        return bool(self.configured_key(provider))

    def any_paid_provider_configured(self) -> bool:
        return any(self.provider_configured(provider) for provider in SEARCH_PROVIDERS)

    def credentials_changed(self) -> None:
        """Discard results and usage state tied to the previous credential."""

        self._cache.clear()
        self._usage_cache = None

    @staticmethod
    def _model_key_configured(provider_id: str) -> bool:
        try:
            return credential_store.get(provider_id) is not None
        except (OSError, ValueError):
            return False

    def settings_snapshot(self) -> dict[str, Any]:
        providers: dict[str, Any] = {}
        for pool_id in SEARCH_POOL:
            info = SEARCH_POOL_INFO[pool_id]
            if pool_id == "gemini_native":
                configured = self._model_key_configured("gemini")
            else:
                configured = self.provider_configured(pool_id)
            providers[pool_id] = {
                "id": pool_id,
                "label": info["label"],
                "configured": configured,
                "available": pool_id in SEARCH_PROVIDERS,
                "docs_url": info["docs_url"],
                "hint": info["hint"],
                "retains_queries": info["retains_queries"],
                "shared_allowance": info["shared_allowance"],
                "sends_to": None,
                "search": dict(info["search"]) if info["search"] else None,
                "fetch": dict(info["fetch"]) if info["fetch"] else None,
            }
        active = self.get_active_provider()
        return {
            "enabled": self.is_enabled(),
            "active_provider": active,
            "provider": active,
            "fallback": None,
            "fallback_note": SEARCH_FALLBACK_NOTE,
            "order": self.get_order(),
            "providers": providers,
            "keyless_fallback": {"enabled": False, "available": False, "scope": "no_key_only",
                                 "sends_to": "tavily", "retains_queries": True},
            "deepseek_search_fallback": {"enabled": False, "visible": self._model_key_configured("deepseek"),
                                         "available": False, "sends_to": "deepseek"},
            "model_native_paid_fallback": {"enabled": False, "available": False},
            "configured": self.any_paid_provider_configured(),
        }

    async def snapshot(self) -> dict[str, Any]:
        """The settings with each service's allowance as counted on this machine this period."""
        snapshot = self.settings_snapshot()
        now = datetime.now(timezone.utc)
        db = await get_db("steins_gate", "control")
        try:
            for pool_id, state in snapshot["providers"].items():
                for capability in ("search", "fetch"):
                    allowance = state[capability]
                    if allowance is None:
                        continue
                    period_key, resets_at = _period(allowance["period"], now)
                    used, exhausted_until = await self._ledger(
                        db, pool_id, capability, period_key, now, self._sending_key(pool_id))
                    allowance.update(used_local=used, resets_at=resets_at, exhausted_until=exhausted_until)
        finally:
            await db.close()
        return snapshot

    async def _ledger(self, db, provider: str, capability: str, period_key: str,
                      moment: datetime, api_key: str) -> tuple[int, str | None]:
        """Units used this period, and until when the service refuses `api_key`."""
        row = await (await db.execute(
            "SELECT units, exhausted_until, exhausted_key FROM search_ledger "
            "WHERE provider_id=? AND capability=? AND period_key=?",
            (provider, _bucket(provider, capability), period_key),
        )).fetchone()
        if row is None:
            return 0, None
        spent = row[1] and row[1] > moment.isoformat() and _key_tag(api_key) in (row[2] or "").split(",")
        return int(row[0]), row[1] if spent else None

    async def start(self) -> None:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=20.0, follow_redirects=True)

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    def _provider_order(self) -> list[SearchProviderId]:
        return [item for item in self.get_order() if item in SEARCH_PROVIDERS]  # type: ignore[misc]

    async def search(self, query: str) -> SearchResponse:
        blocked_reason = _OUTBOUND_SEARCH_BLOCKED.get()
        if blocked_reason is not None:
            return SearchResponse(
                query,
                "none",
                "Web Search is disabled while external attachment content is in context.",
                blocked_reason,
            )
        query = " ".join((query or "").split())
        if not query:
            return SearchResponse(query, "none", "No query provided.", "empty_query")
        if INJECTION_PATTERNS.search(query):
            return SearchResponse(
                query,
                "none",
                "Search query rejected by the injection filter.",
                "unsafe_query",
            )
        if not self.is_enabled():
            return SearchResponse(query, "none", "Web Search is turned off in settings.", "search_disabled")
        provider_query = prepare_search_query(query)
        key = f"{self.get_active_provider()}::{query.casefold()}"
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            response = cached[1]
            return SearchResponse(
                response.query,
                response.source,
                response.evidence,
                response.degraded_reason,
                True,
            )
        await self.start()

        last_reason: str | None = None
        for provider in self._provider_order():
            api_key = self.configured_key(provider)
            if not api_key:
                last_reason = f"{provider}_key_missing"
                continue
            sent_at = datetime.now(timezone.utc)
            allowed, reason = await self._consume_search_credit(provider, moment=sent_at, api_key=api_key)
            if not allowed:
                last_reason = reason or "rate_limited"
                continue
            try:
                if provider == "tavily":
                    response = await self._tavily(provider_query, api_key)
                else:
                    response = await self._firecrawl(provider_query, api_key)
                if response.failure_code is None:
                    self._cache[key] = (time.monotonic() + 600, response)
                    return SearchResponse(
                        query,
                        response.source,
                        response.evidence,
                        response.degraded_reason,
                    )
                last_reason = response.degraded_reason or response.failure_code
            except Exception as exc:
                # Broad on purpose: HTTP/JSON/response-shape errors of any type
                # fail closed to the next provider or a degraded response.
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in _ALLOWANCE_SPENT:
                    await self._mark_exhausted(provider, api_key, sent_at)
                elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    await self._refund(provider, sent_at)
                last_reason = f"{provider}_error:{type(exc).__name__}"

        # No DuckDuckGo (or other free HTML) degradation path — fail closed.
        reason = last_reason or "no_paid_provider"
        response = SearchResponse(
            query,
            "none",
            "Web Search unavailable: configure Tavily or Firecrawl.",
            reason,
        )
        self._cache[key] = (time.monotonic() + 120, response)
        return response

    async def _consume_search_credit(self, provider: str, capability: str = "search",
                                     moment: datetime | None = None,
                                     api_key: str | None = None) -> tuple[bool, str | None]:
        """Local rate limit, then the service's own free allowance for this period, counted per service."""
        async with self._lock:
            now = time.monotonic()
            while self._calls and now - self._calls[0] >= 60:
                self._calls.popleft()
            if len(self._calls) >= self.minute_limit:
                return False, "minute_limit"
            allowance = SEARCH_POOL_INFO[provider][capability]
            moment = moment or datetime.now(timezone.utc)
            period_key, _ = _period(allowance["period"], moment)
            db = await get_db("steins_gate", "control")
            try:
                key = self._sending_key(provider) if api_key is None else api_key
                used, exhausted_until = await self._ledger(db, provider, capability, period_key, moment, key)
                if exhausted_until:
                    return False, f"{provider}_exhausted"
                cost = allowance["cost_per_call"]
                if allowance["quota"] is not None and used + cost > allowance["quota"]:
                    return False, f"{provider}_allowance_used"
                await db.execute(
                    """INSERT INTO search_ledger(provider_id,capability,period_key,units,calls) VALUES(?,?,?,?,1)
                       ON CONFLICT(provider_id,capability,period_key)
                       DO UPDATE SET units=units+excluded.units, calls=calls+1""",
                    (provider, _bucket(provider, capability), period_key, cost),
                )
                await db.commit()
            finally:
                await db.close()
            self._calls.append(now)
            return True, None

    async def _refund(self, provider: str, sent_at: datetime, capability: str = "search") -> None:
        """A request that never reached the service gives its units back."""
        allowance = SEARCH_POOL_INFO[provider][capability]
        period_key, _ = _period(allowance["period"], sent_at)
        db = await get_db("steins_gate", "control")
        try:
            await db.execute(
                "UPDATE search_ledger SET units=MAX(units-?,0), calls=MAX(calls-1,0) "
                "WHERE provider_id=? AND capability=? AND period_key=?",
                (allowance["cost_per_call"], provider, _bucket(provider, capability), period_key),
            )
            await db.commit()
        finally:
            await db.close()

    async def _mark_exhausted(self, provider: str, api_key: str, sent_at: datetime, capability: str = "search") -> None:
        """The service refused the key that sent a request: pass that key over for the rest of the request's period."""
        allowance = SEARCH_POOL_INFO[provider][capability]
        period_key, resets_at = _period(allowance["period"], sent_at)
        db = await get_db("steins_gate", "control")
        try:
            await db.execute(
                """INSERT INTO search_ledger(provider_id,capability,period_key,exhausted_until,exhausted_key)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(provider_id,capability,period_key)
                   DO UPDATE SET exhausted_until=excluded.exhausted_until,
                     exhausted_key=CASE WHEN instr(','||COALESCE(exhausted_key,'')||',', ','||excluded.exhausted_key||',')
                                        THEN exhausted_key ELSE trim(COALESCE(exhausted_key,'')||','||excluded.exhausted_key, ',') END""",
                (provider, _bucket(provider, capability), period_key, resets_at, _key_tag(api_key)),
            )
            await db.commit()
        finally:
            await db.close()

    async def _tavily(self, query: str, api_key: str) -> SearchResponse:
        assert self._client is not None
        response = await self._client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "query": query,
                "search_depth": "basic",
                "max_results": 5,
                "include_answer": True,
            },
        )
        response.raise_for_status()
        payload = response.json()
        evidence: list[str] = []
        if payload.get("answer"):
            evidence.append(str(payload["answer"]))
        for item in payload.get("results", [])[:5]:
            evidence.append(
                f"Title: {item.get('title', '')}\n"
                f"URL: {item.get('url', '')}\n"
                f"Content: {item.get('content', '')}"
            )
        return SearchResponse(query, "tavily", "\n\n".join(evidence) or "No results.")

    async def _firecrawl(self, query: str, api_key: str) -> SearchResponse:
        """Firecrawl /v2/search — Bearer auth, returns web hits with snippets/markdown."""
        assert self._client is not None
        response = await self._client.post(
            "https://api.firecrawl.dev/v2/search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={"query": query, "limit": 5},
        )
        response.raise_for_status()
        payload = response.json() if response.content else {}
        evidence = self._format_firecrawl_evidence(payload)
        return SearchResponse(query, "firecrawl", evidence or "No results.")

    @staticmethod
    def _format_firecrawl_evidence(payload: dict[str, Any]) -> str:
        data = payload.get("data", payload)
        rows: list[Any]
        if isinstance(data, dict):
            rows = data.get("web") or data.get("results") or data.get("organic") or []
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        chunks: list[str] = []
        for item in rows[:5]:
            if not isinstance(item, dict):
                continue
            title = item.get("title") or item.get("name") or ""
            url = item.get("url") or item.get("link") or item.get("href") or ""
            content = (
                item.get("description")
                or item.get("snippet")
                or item.get("markdown")
                or item.get("content")
                or item.get("text")
                or ""
            )
            if isinstance(content, str) and len(content) > 1200:
                content = content[:1200] + "…"
            chunks.append(f"Title: {title}\nURL: {url}\nContent: {content}")
        return "\n\n".join(chunks)

    async def health(self) -> dict[str, object]:
        snapshot = await self.snapshot()
        active = self.get_active_provider()
        if self.provider_configured(active):
            primary = active
        elif self.provider_configured("tavily"):
            primary = "tavily"
        elif self.provider_configured("firecrawl"):
            primary = "firecrawl"
        else:
            primary = "none"
        return {
            "ok": True,
            "primary": primary,
            "active_provider": active,
            "tavily_configured": self.provider_configured("tavily"),
            "firecrawl_configured": self.provider_configured("firecrawl"),
            "fallback": None,
            "local_used": {
                pool_id: state["search"]["used_local"] for pool_id, state in snapshot["providers"].items()
            },
            "minute_limit": self.minute_limit,
        }


search_service = SearchService()


_WEATHER_KEYWORDS = re.compile(
    r"天气|天気|weather|temperature|forecast|气温|気温|降水|下雨|rain|snow",
    re.I,
)


def _extract_city(query: str) -> str:
    city = query
    for pattern in (
        r"今天|明天|后天|今日|明日|现在|当前|怎么样|如何",
        r"weather|temperature|forecast|today|tomorrow|now|current",
        r"天气|天気|气温|気温|降水|下雨|下雪|rain|snow",
        r"\d{4}[年/\-]\d{0,2}[月/\-]?\d{0,2}日?",
    ):
        city = re.sub(pattern, "", city, flags=re.I)
    city = re.sub(r"[的の，。？！?,.!\s_-]", "", city).strip()
    return city or "Akihabara"


def _legacy_weather(query: str) -> str:
    city = _extract_city(query)
    try:
        response = httpx.get(f"http://wttr.in/{city}?format=j1", timeout=5.0)
        if response.status_code == 200:
            payload = response.json()
            current = payload.get("current_condition", [{}])[0]
            description = (current.get("weatherDesc") or [{}])[0].get("value", "?")
            lines = [
                f"地点: {city}",
                f"当前实况: {description}, {current.get('temp_C', '?')}°C",
                "三天天气预报:",
            ]
            labels = ("今天", "明天", "后天")
            for index, day in enumerate(payload.get("weather", [])[:3]):
                hourly = day.get("hourly") or []
                selected = (
                    hourly[4] if len(hourly) > 4
                    else (hourly[len(hourly) // 2] if hourly else {})
                )
                day_description = (selected.get("weatherDesc") or [{}])[0].get("value", "?")
                lines.append(
                    f" - {day.get('date','')} ({labels[index]}): "
                    f"{day_description}, {day.get('mintempC','?')}°C ~ {day.get('maxtempC','?')}°C"
                )
            return "\n".join(lines)
    except Exception as exc:
        # Broad on purpose: best-effort lookup. HTTP/network errors, invalid
        # URLs, bad JSON, payload-shape errors and outbound transport guards
        # (which raise RuntimeError) must all fall back to the DDG search.
        logger.warning(
            "[Search] legacy weather lookup failed (%s); falling back to DDG",
            type(exc).__name__,
        )
    return _legacy_ddg(f"{city} weather")


# Legacy sync web_search() helper only; chat path never uses DDG.
# Kept as a module attribute so tests can patch app.services.search.DDGS
# without importing ddgs (and its primp/lxml/fake_useragent tree) at startup.
DDGS: Any = None


def _get_ddgs_class() -> Any:
    if DDGS is not None:
        return DDGS
    try:
        from ddgs import DDGS as ddgs_cls
    except ImportError:  # pragma: no cover - compatibility for an old install
        from duckduckgo_search import DDGS as ddgs_cls
    return ddgs_cls


def _legacy_ddg(query: str) -> str:
    try:
        with _get_ddgs_class()() as ddgs:
            results = list(ddgs.text(query, max_results=5))
        if not results:
            return f'No search results found for the query: "{query}".'
        return "\n\n".join(
            f"Title: {row.get('title','')}\nContent: {row.get('body','')}"
            for row in results
        )
    except Exception as exc:
        # Broad on purpose: legacy helper contract returns an error string
        # for any DDG failure instead of raising.
        return f'Search error: {exc}. No search results found for the query: "{query}".'


def web_search(query: str) -> str:
    """Legacy synchronous API retained for scripts/tests; chat uses SearchService."""
    if not query or not query.strip():
        return "No query provided."
    if INJECTION_PATTERNS.search(query):
        return "Error: Query contained forbidden injection patterns."
    if _WEATHER_KEYWORDS.search(query):
        return _legacy_weather(query)
    return _legacy_ddg(query)
