import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pipeline_patch import patch_pipeline, pipeline_patch
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.db import init_db, reset_initialization_cache
from app.routers import chat_ws
from app.services import chat_sessions
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.routing import execute_tool_call
from app.services.turn_pipeline import processor
from app.services.turn_pipeline.processor import processor_loop
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.credentials import InMemoryCredentialStore
from app.services.search import (
    SEARCH_ACTIVE_PROVIDER_ID,
    SEARCH_CREDENTIAL_ID,
    SEARCH_ENABLED_ID,
    SearchEvidenceError,
    SearchResponse,
    SearchService,
)
from tool_turns import searched


@pytest.fixture(autouse=True)
def _clean_sessions():
    """Ensure each test starts with an empty sessions dict (in-place).

    IMPORTANT: use .clear() — never reassign chat_sessions.sessions = {}.
    Reassignment replaces the module-level dict object, breaking other
    test modules that captured the original reference via
    ``from app.services.chat_sessions import sessions``.
    """
    chat_sessions.sessions.clear()
    yield
    chat_sessions.sessions.clear()


def _mock_search_http(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient
    original_sync_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: original_async_client(*args, **{**kwargs, "transport": transport}),
    )
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: original_sync_client(*args, **{**kwargs, "transport": transport}),
    )


# --- Unit tests for search.py ---


@pytest.mark.asyncio
async def test_tavily_sends_bearer_auth_without_key_in_body(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_ID, "test-key")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    monkeypatch.setattr("app.services.search.credential_store", store)

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.tavily.com/search"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert request.headers["Content-Type"] == "application/json"
        body = json.loads(request.content)
        assert body["query"] == "test query"
        assert "api_key" not in body
        return httpx.Response(200, json={"answer": "Mock answer"})

    _mock_search_http(monkeypatch, respond)
    service = SearchService()
    try:
        response = await service.search("test query")
    finally:
        await service.close()
    assert response == SearchResponse("test query", "tavily", "Mock answer")


@pytest.mark.asyncio
async def test_post_search_chinese_draft_retries_to_japanese_without_full_recovery():
    """WEB-SEARCH-LANG-01: Chinese body after evidence must not end as bare recovery."""

    class _SequencedStreamProvider:
        def __init__(self, outputs: list[str]):
            self.outputs = outputs
            self.call_count = 0
            self.prompts: list[str] = []
            self.temperatures: list[float] = []

        async def get_chat_stream(self, **kwargs):
            self.prompts.append(kwargs.get("system_prompt") or "")
            self.temperatures.append(float(kwargs.get("temperature") or 0))
            output = self.outputs[min(self.call_count, len(self.outputs) - 1)]
            self.call_count += 1
            midpoint = max(1, len(output) // 2)
            yield {"content": output[:midpoint], "tool_calls": None}
            yield {"content": output[midpoint:], "tool_calls": None}

    provider = _SequencedStreamProvider(
        [
            "[EMO:intellectual] 根据搜索结果，2026年世界杯冠军是西班牙。",
            "[EMO:intellectual] 検索結果を見る限り、2026年ワールドカップ優勝はスペインと出てるわ。",
        ]
    )
    session = SessionState("web-search-lang")
    session.api_key = "test-key"
    session.system_prompt = "日本語で答えること。"
    session.temperature = 0.4
    history = [
        {"role": "user", "content": "请你web search一下今年的世界杯冠军是哪个国家队"},
        *searched("2026 世界杯 冠军", "[source: tavily]\nSpain won the 2026 FIFA World Cup."),
    ]
    published: list[str] = []

    with pipeline_patch("deepseek_service", provider):
        text, emotion, _, found = await get_clean_text_stream(
            active_history=history,
            memory_summary="",
            session=session,
            on_text_delta=lambda delta, _emotion: published.append(delta),
        )

    visible = "".join(published)
    assert provider.call_count == 2
    from app.domain.japanese_response_renderer import JAPANESE_RENDERER_SYSTEM_PROMPT

    assert provider.prompts[1] == JAPANESE_RENDERER_SYSTEM_PROMPT
    assert provider.temperatures[1] == 0.0
    assert "スペイン" in visible
    assert "根据搜索结果" not in visible
    assert "もう一度試して" not in text
    assert text.strip() == "検索結果を見る限り、2026年ワールドカップ優勝はスペインと出てるわ。"
    assert emotion == "intellectual"
    assert found is True


def test_search_response_requires_real_evidence():
    assert SearchResponse(
        query="世界杯冠军",
        source="duckduckgo",
        evidence="Title: FIFA\nURL: https://example.test\nContent: verified result",
        degraded_reason="tavily_key_missing",
    ).failure_code is None
    assert SearchResponse(
        query="世界杯冠军",
        source="duckduckgo",
        evidence="No results.",
        degraded_reason="tavily_key_missing",
    ).failure_code == "no_results"
    assert SearchResponse(
        query="世界杯冠军",
        source="none",
        evidence="Search unavailable: local path must not leak",
        degraded_reason="duckduckgo_error",
    ).failure_code == "unavailable"


@pytest.mark.asyncio
async def test_keyless_search_fails_closed_without_duckduckgo(tmp_path, monkeypatch):
    """No paid key -> unavailable; DuckDuckGo degradation path is removed."""
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    seen_hosts: list[str] = []
    _mock_search_http(
        monkeypatch,
        lambda request: seen_hosts.append(request.url.host) or httpx.Response(500),
    )
    service = SearchService()
    try:
        response = await service.search("请你web search一下今年的世界杯冠军是哪个国家队")
    finally:
        await service.close()

    assert response.source == "none"
    assert response.failure_code == "unavailable"
    assert any(
        token in (response.degraded_reason or "")
        for token in ("tavily_key_missing", "firecrawl", "no_paid", "key_missing", "no_search_service")
    )
    assert seen_hosts == []


@pytest.mark.asyncio
async def test_paid_provider_failure_does_not_call_duckduckgo(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_ID, "tvly-x")
    store.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    monkeypatch.setattr("app.services.search.credential_store", store)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    seen_hosts: list[str] = []

    def fail_tavily(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        raise RuntimeError("upstream down")

    _mock_search_http(monkeypatch, fail_tavily)
    service = SearchService()
    try:
        response = await service.search("秋葉原 天気")
    finally:
        await service.close()

    assert response.source == "none"
    assert response.failure_code == "unavailable"
    assert response.degraded_reason in {
        "tavily_error:RuntimeError",
        "firecrawl_key_missing",
    }
    assert seen_hosts == ["api.tavily.com"]


@pytest.mark.asyncio
async def test_execute_tool_call_rejects_empty_search_evidence():
    response = SearchResponse(
        query="今年的世界杯冠军",
        source="duckduckgo",
        evidence="No results.",
        degraded_reason="tavily_key_missing",
    )
    with patch(
        "app.services.search.search_service.search",
        new_callable=AsyncMock,
        return_value=response,
    ):
        with pytest.raises(SearchEvidenceError) as caught:
            await execute_tool_call(
                "web_search",
                json.dumps({"query": "今年的世界杯冠军"}, ensure_ascii=False),
            )

    assert caught.value.code == "no_results"
    assert "local path" not in str(caught.value)


@pytest.mark.asyncio
async def test_search_service_state_leak_setup_fills_minute_window(
    tmp_path, monkeypatch, isolated_provider_credentials
):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    isolated_provider_credentials.set(SEARCH_CREDENTIAL_ID, "tvly-leak-setup")
    isolated_provider_credentials.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    _mock_search_http(
        monkeypatch,
        lambda request: httpx.Response(200, json={"answer": "setup answer"}),
    )
    try:
        for index in range(search_service.minute_limit):
            response = await search_service.search(f"leak-check-query-{index}")
            assert response.source == "tavily"
    finally:
        await search_service.close()


@pytest.mark.asyncio
async def test_search_service_state_leak_does_not_block_next_test(
    tmp_path, monkeypatch, isolated_provider_credentials
):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    isolated_provider_credentials.set(SEARCH_CREDENTIAL_ID, "tvly-leak-next")
    isolated_provider_credentials.set(SEARCH_ACTIVE_PROVIDER_ID, "tavily")
    seen_paths: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen_paths.append(str(request.url.path))
        return httpx.Response(200, json={"answer": "fresh answer"})

    _mock_search_http(monkeypatch, respond)
    try:
        fresh = await search_service.search("leak-check-fresh")
        repeated = await search_service.search("leak-check-query-0")
    finally:
        await search_service.close()

    assert fresh.source == "tavily"
    assert fresh.degraded_reason is None
    assert repeated.source == "tavily"
    assert repeated.cached is False
    assert seen_paths == ["/search", "/search"]
