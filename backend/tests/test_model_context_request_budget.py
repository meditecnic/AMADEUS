"""Model limits travel with each turn and bound all chat request paths."""

import pytest

from test_request_budget import (  # noqa: F401
    CALLS,
    CURRENT,
    SYSTEM,
    WEB,
    history,
    isolated_store,
    memory,
    new_session,
    suppress_auto_title,
)

from pipeline_patch import patch_pipeline
from app.services.provider_runtime import deepseek_service
from app.services.provider_runtime import provider_registry
from app.services.search import search_service
from app.services.turn_pipeline.processor import processor_loop
from app.services.model_catalog import ModelCatalog, model_catalog
from app.services.provider_registry import (
    ProviderCapabilities,
    ProviderDefinition,
    ProviderRegistry,
    ProviderTask,
)


def registry_with_model(provider_id="custom", model_id="local-8k", limits=None):
    catalog = ModelCatalog.from_mapping(model_catalog.manifest)
    if limits is not None:
        catalog.reconcile(provider_id, [model_id], [{"id": model_id, **limits}])
    registry = ProviderRegistry(model_catalog=catalog)
    registry.register(ProviderDefinition(
        id=provider_id, display_name="Budget test", default_model=model_id,
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.CHAT})),
    ), object())
    return registry, catalog


@pytest.mark.parametrize("kind", ["static", "discovered", "unknown"])
def test_snapshot_carries_catalog_limits(kind):
    provider, model = ("deepseek", "deepseek-flash") if kind == "static" else ("custom", "local-8k")
    limits = {"context_window": 8192, "max_output_tokens": 1024} if kind == "discovered" else None
    registry, catalog = registry_with_model(provider, model, limits)
    snapshot = registry.snapshot(provider, model)
    expected = catalog.public_model(provider, model)
    assert snapshot.context_window == expected["context_window"]
    assert snapshot.max_output_tokens == expected["max_output_tokens"]
    if kind == "discovered":
        catalog.reconcile(provider, [model], [{"id": model, "context_window": 16384}])
        assert snapshot.context_window == 8192  # Frozen for this turn.
    elif kind == "unknown":
        assert snapshot.context_window is None
        assert snapshot.max_output_tokens is None


def test_snapshot_without_catalog_has_no_limits():
    registry = ProviderRegistry()
    registry.register(ProviderDefinition(
        id="custom", display_name="Budget test", default_model="local-8k",
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.CHAT})),
    ), object())
    snapshot = registry.snapshot("custom")
    assert snapshot.context_window is None
    assert snapshot.max_output_tokens is None


@pytest.mark.parametrize(("window", "catalog_output", "expected", "source"), [
    (None, 1024, 128000, "config"),
    (0, None, 128000, "config"),
    (-1, None, 128000, "config"),
    ("8192", None, 128000, "config"),
    (True, None, 128000, "config"),
    (8192.0, None, 128000, "config"),
    (8192, 1024, 6144, "context_window"),
    (8192, 8192, 5120, "context_window"),
    (8192, None, 5120, "context_window"),
    (131072, 131072, 97280, "context_window"),
    (1048576, 1048576, 128000, "context_window"),
    (200000, None, 128000, "context_window"),
    (1000, None, 2048, "context_window"),
])
def test_effective_budget(window, catalog_output, expected, source):
    from dataclasses import replace
    from app.services.turn_tool_orchestrator import effective_request_budget

    registry, _ = registry_with_model()
    snapshot = replace(registry.snapshot("custom"), context_window=window, max_output_tokens=catalog_output)
    assert effective_request_budget(snapshot) == (expected, source)


@pytest.mark.parametrize(("window", "provider", "kind"), [
    (None, "deepseek", "first"),
    (None, "custom", "first"),
    (8192, "deepseek", "first"),
    (8192, "deepseek", "web"),
    (8192, "deepseek", "recall"),
    (8192, "deepseek", "refresh"),
    (8192, "custom", "first"),
], ids=[
    "deepseek-first-unknown", "custom-first-unknown",
    "deepseek-first-8k", "deepseek-web-8k",
    "deepseek-recall-8k", "deepseek-refresh-8k", "custom-first-8k",
])
async def test_model_budget_all_requests(isolated_store, monkeypatch, caplog, window, provider, kind):
    import asyncio
    from copy import deepcopy
    from datetime import datetime
    import json
    from unittest.mock import AsyncMock

    import httpx

    from app import config
    from app.routers import chat_ws
    from app.services import turn_tool_orchestrator as orchestrator
    from app.services.provider_adapters import OpenAICompatibleAdapter

    budget = 32000 if window is None else 6144
    if window is None:
        monkeypatch.setattr(config, "REQUEST_INPUT_BUDGET", budget)
    limits = None if window is None else {"context_window": window, "max_output_tokens": 1024}
    model = "deepseek-flash" if provider == "deepseek" else "local-8k"
    registry, catalog = registry_with_model(provider, model, limits)
    if window is None:
        public_model = catalog.public_model
        monkeypatch.setattr(catalog, "public_model", lambda *args, **options: {
            **public_model(*args, **options), "context_window": None, "max_output_tokens": None,
        })
    session = await new_session()
    session.provider_id = provider
    session.model = model
    session.history = history()
    original = deepcopy(session.history)
    captured = []
    recalled = memory(300)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 4, 12, 0, tzinfo=tz)

    def frame(delta):
        return ("data: " + json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False) + "\n\n").encode("utf-8")

    async def handler(request):
        captured.append(json.loads(request.content))
        if len(captured) == 1 and kind in CALLS:
            delta = {"tool_calls": [{"index": 0, "id": "budget202", "type": "function", "function": CALLS[kind]}]}
        elif len(captured) == 2 and kind == "refresh":
            delta = {"content": "私はAIアシスタントです。"}
        else:
            delta = {"content": "条件を確認するわ。"}
        return httpx.Response(200, content=frame(delta) + b"data: [DONE]\n\n")

    adapter = OpenAICompatibleAdapter(
        provider_id=provider, base_url="https://budget-test.invalid/v1", default_model=model,
        message_builder=deepseek_service.build_persona_messages,
        credential_required=False, transport=httpx.MockTransport(handler),
    )
    definition = next(row for row in provider_registry.list_definitions() if row.id == provider)
    registry.upsert(definition, adapter)
    if provider == "deepseek":
        patch_pipeline(monkeypatch, "deepseek_service", adapter)
    patch_pipeline(monkeypatch, "provider_registry", registry)
    monkeypatch.setattr(orchestrator, "model_catalog", catalog)
    monkeypatch.setattr(type(search_service), "any_paid_provider_configured", lambda self: True)
    monkeypatch.setattr("datetime.datetime", FixedDatetime)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=SYSTEM))
    patch_pipeline(monkeypatch, "execute_tool_call", AsyncMock(return_value=WEB))
    monkeypatch.setattr(config, "HISTORY_COMPRESS_TOKENS", 10**6)
    patch_pipeline(monkeypatch, "translate_with_provider", AsyncMock(return_value="翻译"))
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    monkeypatch.setattr(orchestrator, "execute_recall", AsyncMock(return_value=recalled))
    recheck = AsyncMock(return_value=recalled)
    monkeypatch.setattr(orchestrator, "recheck_recall", recheck)
    suppress_auto_title(monkeypatch)
    with caplog.at_level("INFO", logger=chat_ws.__name__):
        await processor_loop(session, CURRENT, asyncio.Queue(), 0)
    if session.background_tasks:
        await asyncio.gather(*session.background_tasks)

    assert len(captured) == (3 if kind == "refresh" else 2 if kind in CALLS else 1)
    assert f"budget={budget}" in caplog.text
    assert f"source={'config' if window is None else 'context_window'}" in caplog.text
    assert session.history[:-2] == original[:-1]
    for request in captured:
        messages = request["messages"]
        assert orchestrator.request_envelope_tokens(messages, "", "", lambda rows, *_: rows) <= budget
        assert SYSTEM in messages[0]["content"]
        assert any(CURRENT in row["content"] for row in messages if row["role"] == "user")
        said = [{key: value for key, value in row.items() if key != "reasoning_content"} for row in messages]
        kept = [row for row in said if row in original[:-1]]
        assert kept == original[len(original) - 1 - len(kept):-1]
        assert "max_tokens" not in request  # Metadata reserves output without changing output controls.
    results = [row["content"] for request in captured[1:] for row in request["messages"] if row["role"] == "tool"]
    if kind == "web":
        assert len(results) == 1 and WEB in results[0]
    if kind in {"recall", "refresh"}:
        assert results == [recalled.block] * (2 if kind == "refresh" else 1)
        assert recheck.await_count == len(results)
