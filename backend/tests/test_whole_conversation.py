"""A conversation goes to the model word for word as long as it fits, and the person hears when it no longer does."""

import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app import models
from app.services.conversation_slots import refresh_cache, registry
from app.services.model_catalog import model_catalog
from app.services.provider_adapters import OpenAICompatibleAdapter
from app.services.provider_registry import (
    ProviderCapabilities,
    ProviderDefinition,
    ProviderRegistry,
    ProviderTask,
)
from app.services.provider_runtime import deepseek_service
from app.services.turn_pipeline.processor import processor_loop
from foreground_gates import create_selected
from pipeline_patch import patch_pipeline
from test_request_budget import isolated_store, new_session, suppress_auto_title  # noqa: F401

SG = "steins_gate"
RELAY = "https://relay.example/v1"
DOCUMENT = "第1400条 この条文を後で聞く。" + "a" * 240_000


@pytest.mark.parametrize(("model", "window"), [
    ("gpt-4o", 128_000), ("openai/GPT-4o:free", 128_000), ("no-such-model", None),
])
def test_a_relay_nobody_lists_gets_the_window_its_model_has_elsewhere(model, window):
    assert model_catalog.public_model("custom:relay", model, base_url=RELAY)["context_window"] == window


@pytest.fixture
def relay(isolated_store, monkeypatch):  # noqa: F811
    """A relay with a model nobody lists: `ask(session, limit)` runs one turn; requests above `limit` characters get a 400."""
    sent: list[str] = []
    limit = {"characters": 10**9}

    async def handler(request):
        body = request.content.decode()
        sent.append(body)
        if len(body) > limit["characters"]:
            return httpx.Response(400, json={"error": {"message": "too long"}})
        chunk = json.dumps({"choices": [{"delta": {"content": "確認したわ。"}}]}, ensure_ascii=False)
        return httpx.Response(200, content=f"data: {chunk}\n\ndata: [DONE]\n\n".encode())

    name = f"model-{uuid4().hex[:6]}"
    providers = ProviderRegistry(model_catalog=model_catalog)
    providers.register(ProviderDefinition(
        id="custom:relay", display_name="Relay", default_model=name,
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.CHAT})),
    ), OpenAICompatibleAdapter(
        provider_id="custom:relay", base_url=RELAY, default_model=name,
        message_builder=deepseek_service.build_persona_messages,
        credential_required=False, transport=httpx.MockTransport(handler),
    ))
    patch_pipeline(monkeypatch, "provider_registry", providers)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="SYSTEM"))
    patch_pipeline(monkeypatch, "translate_with_provider", AsyncMock(return_value="翻译"))
    monkeypatch.setattr("app.services.memory_v11.jobs.enqueue_memory_job", AsyncMock())
    suppress_auto_title(monkeypatch)

    async def ask(session, question, characters=10**9):
        limit["characters"] = characters
        session.provider_id, session.model = "custom:relay", name
        session.append_message({"role": "user", "content": question})
        frames: asyncio.Queue = asyncio.Queue()
        await processor_loop(session, question, frames, 0)
        if session.background_tasks:
            await asyncio.gather(*session.background_tasks)
        return [frames.get_nowait()[1] for _ in range(frames.qsize())]

    ask.sent = sent
    return ask


def _with_document() -> list[dict]:
    return [
        {"role": "user", "content": "これを読んで。" + DOCUMENT},
        {"role": "assistant", "content": "[EMO:neutral] 読んだわ。"},
    ]


def _notices(frames) -> list[str]:
    return [frame["reason"] for frame in frames if frame["type"] == "status" and frame.get("reason")]


async def test_a_long_document_is_still_there_for_the_next_question(relay):
    session = await new_session()
    session.history = _with_document()
    frames = await relay(session, "1400条は？")
    assert DOCUMENT in relay.sent[0]
    assert _notices(frames) == []


async def test_a_model_that_refuses_a_long_request_gets_a_shorter_one_from_then_on(relay):
    session = await new_session()
    session.history = _with_document()
    frames = await relay(session, "1400条は？", characters=130_000)
    assert [DOCUMENT in body for body in relay.sent] == [True, False]
    assert frames[-1]["type"] != "error"
    assert _notices(frames) == ["history_trimmed"]

    frames = await relay(session, "続けて。", characters=130_000)
    assert len(relay.sent) == 3 and DOCUMENT not in relay.sent[2]
    assert _notices(frames) == [], "said once"


async def test_a_short_request_that_is_refused_says_nothing_about_length(relay):
    session = await new_session()
    session.history = []
    await relay(session, "こんにちは。", characters=10)
    session.history = _with_document()
    await relay(session, "1400条は？")
    assert DOCUMENT in relay.sent[-1]


async def test_a_hundred_short_turns_are_all_kept(isolated_store):  # noqa: F811
    owner = f"turns-{uuid4()}"
    conversation = str((await create_selected(owner, SG))["id"])
    for number in range(100):
        await models.save_message(owner, "user", f"{number}番目の質問", SG, conversation_id=conversation)
        await models.save_message(owner, "assistant", f"[EMO:neutral] {number}番目の答えよ。", SG,
                                  conversation_id=conversation)
    registry.clear()
    cache = (await refresh_cache(SG, owner, conversation)).cache
    assert len(cache.history) == 200 and cache.history[0]["content"] == "0番目の質問"
