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
    web_search,
)
from tool_turns import searched


@pytest.fixture(autouse=True)
def _clean_sessions():
    """Ensure each test starts with an empty sessions dict (in-place).

    IMPORTANT: use .clear() — never reassign chat_ws.sessions = {}.
    Reassignment replaces the module-level dict object, breaking other
    test modules that captured the original reference via
    ``from app.routers.chat_ws import sessions``.
    """
    chat_ws.sessions.clear()
    yield
    chat_ws.sessions.clear()


def _mock_search_http(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: original_client(*args, **{**kwargs, "transport": transport}),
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


@pytest.mark.parametrize(
    ("query", "expected_city"),
    [
        ("今天北京天气怎么样", "北京"),
        ("東京の天気", "東京"),
        ("Akihabara weather today", "Akihabara"),
        ("今天天气怎么样", "Akihabara"),
    ],
)
def test_weather_query_city_extraction_and_default(query, expected_city):
    seen_urls: list[str] = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "current_condition": [{"temp_C": "22", "weatherDesc": [{"value": "Clear"}]}],
                "weather": [],
            }

    def fake_get(url, timeout=5.0):
        seen_urls.append(url)
        return FakeResponse()

    with patch("app.services.search.httpx.get", side_effect=fake_get):
        result = web_search(query)
    assert seen_urls == [f"http://wttr.in/{expected_city}?format=j1"]
    assert f"地点: {expected_city}" in result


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
    assert "日本語の応答を正しく生成できなかった" not in visible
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

    requests: list[httpx.Request] = []
    _mock_search_http(monkeypatch, lambda request: requests.append(request) or httpx.Response(500))
    service = SearchService()
    try:
        with patch("app.services.search.DDGS") as mock_ddgs:
            response = await service.search("请你web search一下今年的世界杯冠军是哪个国家队")
    finally:
        await service.close()

    assert response.source == "none"
    assert response.failure_code == "unavailable"
    assert any(
        token in (response.degraded_reason or "")
        for token in ("tavily_key_missing", "firecrawl", "no_paid", "key_missing", "no_search_service")
    )
    assert requests == []
    mock_ddgs.assert_not_called()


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
        with patch("app.services.search.DDGS") as mock_ddgs:
            response = await service.search("秋葉原 天気")
    finally:
        await service.close()

    assert response.source == "none"
    assert response.failure_code == "unavailable"
    # After tavily fails, inactive firecrawl is key_missing — still no DDG.
    assert response.degraded_reason in {
        "tavily_error:RuntimeError",
        "firecrawl_key_missing",
    }
    assert seen_hosts == ["api.tavily.com"]
    mock_ddgs.assert_not_called()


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
async def test_weather_search_uses_wttrin(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DB_PATH", str(tmp_path / "test.db"))
    await init_db()

    fake_json = {
        "current_condition": [{"temp_C": "24", "weatherDesc": [{"value": "Sunny"}]}],
        "weather": [
            {
                "date": "2026-06-29",
                "maxtempC": "26",
                "mintempC": "20",
                "hourly": [{"weatherDesc": [{"value": "Clear"}]}],
            }
        ],
    }

    class FakeResponse:
        status_code = 200

        def json(self):
            return fake_json

    with patch("app.services.search.httpx.get", return_value=FakeResponse()):
        result = web_search("今天北京天气怎么样")
        assert "北京" in result
        assert "24" in result
        assert "Sunny" in result or "Clear" in result


@pytest.mark.asyncio
async def test_general_search_uses_ddgs(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DB_PATH", str(tmp_path / "test.db"))
    await init_db()

    fake_result = [{"title": "Steins;Gate", "body": "A visual novel about time travel."}]
    fake_ddgs = MagicMock()
    fake_ddgs.__enter__ = MagicMock(return_value=fake_ddgs)
    fake_ddgs.__exit__ = MagicMock(return_value=False)
    fake_ddgs.text = MagicMock(return_value=fake_result)

    with patch("app.services.search.DDGS", return_value=fake_ddgs):
        result = web_search("Steins;Gate story")
        assert "Steins;Gate" in result
        assert "time travel" in result


# --- Integration test for chat_ws tool-call flow ---


def test_legacy_web_search_handles_missing_ddgs_without_crashing(monkeypatch):
    import builtins
    import app.services.search as search_module

    monkeypatch.setattr(search_module, "DDGS", None)
    real_import = builtins.__import__

    def block_ddgs(name, *args, **kwargs):
        if name in {"ddgs", "duckduckgo_search"}:
            raise ImportError(f"No module named '{name}'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_ddgs)
    result = web_search("Steins;Gate")
    assert result.startswith("Search error:")
    assert "No search results found" in result
