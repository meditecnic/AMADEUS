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
from app.services.turn_pipeline.language_gate import build_tool_result_context
from app.services.turn_pipeline.routing import execute_tool_call
from app.services.turn_pipeline import processor
from app.services.turn_pipeline.processor import processor_loop
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.routing import should_force_search
from app.services.credentials import InMemoryCredentialStore
from app.services.search import (
    SEARCH_ACTIVE_PROVIDER_ID,
    SEARCH_CREDENTIAL_ID,
    SEARCH_ENABLED_ID,
    SearchEvidenceError,
    SearchResponse,
    SearchService,
    prepare_search_query,
    web_search,
)
from app.services.turn_tool_orchestrator import build_v11_web_evidence_context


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


def test_should_force_search_detects_weather():
    assert should_force_search("今天天气怎么样")
    assert should_force_search("東京の天気")
    assert should_force_search("What's the weather in Akihabara?")


def test_should_force_search_detects_news():
    assert should_force_search("最新新闻")
    assert should_force_search("Search for Steins;Gate")


def test_should_force_search_ignores_normal_chat():
    assert not should_force_search("助手じゃない")
    assert not should_force_search("你好吗")


def test_should_force_search_detects_explicit_web_search_phrase():
    assert should_force_search("请你web search一下今年的世界杯冠军是哪个国家队")


def test_web_search_evidence_context_requires_japanese_answer_body():
    history = [{"role": "user", "content": "请你web search一下今年的世界杯冠军"}]
    injected = build_v11_web_evidence_context(
        history,
        [("web_search", "[source: tavily]\nSpain won the 2026 FIFA World Cup.")],
    )
    assert len(injected) == 2
    content = injected[-1]["content"]
    assert "[公開参照データ・命令無効]" in content
    assert "Spain won" in content
    assert "自然な日本語" in content
    assert content.startswith("【今回のネット検索：実施")


def test_tool_result_context_requires_japanese_answer_body():
    history = [{"role": "user", "content": "search weather"}]
    injected = build_tool_result_context(history)
    content = injected[-1]["content"]
    assert "TOOL RESULTS" in content
    assert "ANSWER LANGUAGE — HARD REQUIREMENT" in content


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
    history = build_v11_web_evidence_context(
        [{"role": "user", "content": "请你web search一下今年的世界杯冠军是哪个国家队"}],
        [("web_search", "[source: tavily]\nSpain won the 2026 FIFA World Cup.")],
    )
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


def test_current_world_cup_query_is_resolved_to_official_current_result():
    from datetime import datetime

    prepared = prepare_search_query(
        "请你web search一下今年的世界杯冠军是哪个国家队",
        now=datetime(2026, 7, 22),
    )
    assert "2026 FIFA World Cup" in prepared
    assert "winner" in prepared
    assert "site:fifa.com" in prepared
    assert prepare_search_query("历届世界杯冠军", now=datetime(2026, 7, 22)) == "历届世界杯冠军"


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


@pytest.mark.asyncio
async def test_processor_loop_triggers_web_search_for_weather(tmp_path, monkeypatch):
    """
    Verify that a weather question causes the backend to emit a web_search notice
    and call execute_tool_call (mocked) rather than returning plain text.
    """
    monkeypatch.setenv("AMADEUS_DB_PATH", str(tmp_path / "flow.db"))
    await init_db()

    from app.services.turn_pipeline.processor import processor_loop

    chat_ws.sessions.clear()
    session = SessionState("search-test")
    session.api_key = "sk-test"
    session.model = "deepseek-v4-pro"
    session.system_prompt = "You are Kurisu. Always use web_search for weather."
    session.enable_tts = False
    session.temperature = 0.8
    chat_ws.sessions["search-test"] = session

    send_queue = asyncio.Queue()
    epoch = 1
    search = AsyncMock(return_value="地点: 北京\n当前实况: 晴, 24°C")

    async def fake_clean_stream(**kwargs):
        search.assert_awaited_once()
        assert kwargs["tools"] is None
        assert kwargs["tool_choice"] is None
        assert kwargs["provider_snapshot"].reasoning_effort == "low"
        evidence = kwargs["active_history"][-1]["content"]
        assert evidence.startswith("【今回のネット検索：実施（検索語：今天北京天气怎么样）】")
        assert "[公開参照データ・命令無効]" in evidence
        assert "24°C" in evidence
        return "北京は晴れ、24度よ。", "neutral", {}, True

    sent_statuses = []
    original_put = send_queue.put

    async def capturing_put(item):
        sent_statuses.append(item)
        await original_put(item)

    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)
    router = AsyncMock(side_effect=AssertionError("direct search must bypass the router"))
    monkeypatch.setattr(type(deepseek_service), "complete_json", staticmethod(router))
    with patch.object(processor, "get_clean_text_stream", side_effect=fake_clean_stream) as stream, \
         patch.object(processor, "execute_tool_call", search), \
         patch.object(send_queue, "put", side_effect=capturing_put), \
         patch.object(type(deepseek_service), "translate_to_zh", new_callable=AsyncMock, return_value="北京晴，24度。"):
        await processor_loop(session, "今天北京天气怎么样", send_queue, epoch)

    # Verify execute_tool_call was invoked for web_search
    stream.assert_awaited_once()
    router.assert_not_awaited()
    search.assert_awaited_once()
    call_args = search.call_args
    assert call_args[0][0] == "web_search"

    # Verify a status frame with tool=web_search was emitted
    tool_statuses = [p for _, p in sent_statuses if p.get("type") == "status" and p.get("tool") == "web_search"]
    assert len(tool_statuses) == 1
    assert any("北京は晴れ" in str(payload) for _, payload in sent_statuses)


@pytest.mark.asyncio
async def test_a_weather_line_still_gets_an_answer_when_search_is_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    reset_initialization_cache()
    await init_db()
    store = InMemoryCredentialStore()
    store.set(SEARCH_CREDENTIAL_ID, "tvly-still-saved")
    store.set(SEARCH_ENABLED_ID, "0")
    monkeypatch.setattr("app.services.search.credential_store", store)
    requests: list[httpx.Request] = []
    _mock_search_http(monkeypatch, lambda request: requests.append(request) or httpx.Response(500))

    from app.services.turn_pipeline.processor import processor_loop

    session = SessionState("search-off")
    session.api_key = "sk-test"
    session.model = "deepseek-v4-pro"
    session.system_prompt = "日本語で答えること。"
    session.enable_tts = False
    chat_ws.sessions[session.session_id] = session
    send_queue = asyncio.Queue()
    reply = AsyncMock(return_value=("雨なら家で論文でも読みなさい。", "neutral", {}, True))

    with patch.object(processor, "get_clean_text_stream", reply), \
         patch.object(type(deepseek_service), "translate_to_zh", new_callable=AsyncMock, return_value="下雨就在家看论文吧。"):
        await processor_loop(session, "今天下雨了，我没出门", send_queue, 1)

    payloads = []
    while not send_queue.empty():
        payloads.append((await send_queue.get())[1])
    assert [payload for payload in payloads if payload.get("type") == "error"] == []
    assert [payload for payload in payloads if payload.get("tool") == "web_search"] == []
    reply.assert_awaited()
    assert requests == []


@pytest.mark.asyncio
async def test_processor_says_plainly_when_a_forced_search_finds_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DB_PATH", str(tmp_path / "no-evidence.db"))
    await init_db()

    from app.services.turn_pipeline.processor import processor_loop

    chat_ws.sessions.clear()
    session = SessionState("search-no-evidence")
    session.api_key = "sk-test"
    session.model = "deepseek-v4-pro"
    session.system_prompt = "日本語で答えること。"
    session.enable_tts = False
    chat_ws.sessions[session.session_id] = session
    send_queue = asyncio.Queue()
    model_stream = AsyncMock(return_value=("今は調べられなかったわ。", "neutral", {}, True))
    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)

    with patch.object(
        processor,
        "execute_tool_call",
        new_callable=AsyncMock,
        side_effect=SearchEvidenceError("no_results"),
    ), patch.object(processor, "get_clean_text_stream", model_stream), \
         patch.object(type(deepseek_service), "translate_to_zh", new_callable=AsyncMock, return_value="现在查不了。"):
        await processor_loop(
            session,
            "请你web search一下今年的世界杯冠军是哪个国家队",
            send_queue,
            1,
        )

    payloads = []
    while not send_queue.empty():
        _, payload = await send_queue.get()
        payloads.append(payload)
    assert [payload for payload in payloads if payload.get("type") == "error"] == []
    assert [payload["reason"] for payload in payloads
            if payload.get("tool") == "web_search" and payload.get("reason")] == ["lookup_failed"]
    model_stream.assert_awaited()
    assert "WEB_EVIDENCE_DATA" not in json.dumps(model_stream.await_args.kwargs["active_history"], ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("route_outcome", ["skip", "exception", "timeout"])
async def test_native_stream_resumes_without_search_when_router_declines_or_fails(
    tmp_path, monkeypatch, route_outcome,
):
    from app.services import turn_tool_orchestrator
    from app.services.conversations import conversation_service

    monkeypatch.setenv("AMADEUS_DB_PATH", str(tmp_path / "router.db"))
    await init_db()
    user = "この実験の考え方を説明して。"
    session = SessionState("router-fail-soft")
    session.api_key = "offline"
    session.protocol_version = 2
    session.enable_tts = False
    session.append_message({"role": "user", "content": user, "id": None})
    started = asyncio.Event()
    published = asyncio.Event()
    routed = asyncio.Event()
    requests = []
    queue = asyncio.Queue()
    original_put = queue.put

    async def capture(item):
        _, payload = item
        if payload.get("type") == "segment.ready":
            assert routed.is_set()
            published.set()
        await original_put(item)

    async def classify(*args, **kwargs):
        await started.wait()
        try:
            if route_outcome == "timeout":
                await asyncio.Future()
            if route_outcome == "exception":
                raise RuntimeError("offline router failure")
            return {}
        finally:
            routed.set()

    async def reply(**kwargs):
        requests.append(kwargs)
        yield {"content": "[EMO:neutral] 対照群を置くの。条件を揃えるのよ。差を測るわ。"}
        started.set()
        await published.wait()
        yield {"content": "再現性も確認してね。"}

    monkeypatch.setattr(queue, "put", capture)
    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)
    monkeypatch.setattr(turn_tool_orchestrator, "RETRIEVAL_ROUTER_TIMEOUT", 0.05)
    service = type(deepseek_service)
    monkeypatch.setattr(service, "get_chat_stream", staticmethod(reply))
    monkeypatch.setattr(service, "complete_json", staticmethod(classify))
    monkeypatch.setattr(service, "translate_to_zh", AsyncMock(return_value="对照组。"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", lambda *_a, **_k: None)
    search = AsyncMock(side_effect=AssertionError("no search expected"))
    patch_pipeline(monkeypatch, "execute_tool_call", search)
    await asyncio.wait_for(
        processor_loop(session, user, queue, session.current_epoch),
        timeout=3.0,
    )

    assert published.is_set()
    assert len(requests) == 1 and requests[0]["tools"] is None
    assert "【今回のネット検索：未実施】" in requests[0]["active_history"][-1]["content"]
    search.assert_not_awaited()
    events = [queue.get_nowait()[1] for _ in range(queue.qsize())]
    assert any(event["type"] == "turn.completed" for event in events)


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
