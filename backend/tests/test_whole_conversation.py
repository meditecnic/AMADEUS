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
    ProviderSnapshot,
    ProviderTask,
)
from app.services.provider_runtime import deepseek_service
from app.services.turn_pipeline.history_compression import schedule_history_compression
from app.services.turn_pipeline.processor import processor_loop
from app.services.turn_pipeline.session_state import SessionState
from foreground_gates import create_selected
from pipeline_patch import patch_pipeline
from test_request_budget import isolated_store, new_session, suppress_auto_title  # noqa: F401

SG = "steins_gate"
RELAY = "https://relay.example/v1"
DOCUMENT = "第1400条 この条文を後で聞く。" + "a" * 240_000


@pytest.fixture
def relay(isolated_store, monkeypatch):  # noqa: F811
    """A relay nobody lists: `ask(session, question)` runs one turn; it answers 400 to requests above
    `characters`, and to any that offers tools once `ask.takes_tools` is off."""
    sent: list[str] = []
    limit = {"characters": 10**9}

    async def handler(request):
        body = request.content.decode()
        sent.append(body)
        if len(body) > limit["characters"] or (not ask.takes_tools and "tools" in json.loads(body)):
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

    async def ask(session, question, characters=10**9, model=name):
        limit["characters"] = characters
        session.provider_id, session.model = "custom:relay", model
        session.append_message({"role": "user", "content": question})
        frames: asyncio.Queue = asyncio.Queue()
        await processor_loop(session, question, frames, 0)
        if session.background_tasks:
            await asyncio.gather(*session.background_tasks)
        return [frames.get_nowait()[1] for _ in range(frames.qsize())]

    ask.sent = sent
    ask.takes_tools = True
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


@pytest.mark.parametrize(("model", "whole"), [
    ("moonshotai/Kimi-K2.6:free", True),  # 256k with most hosts, 64k with one
    ("qwen3-32b", False),
])
async def test_a_known_model_behind_a_relay_gets_what_most_hosts_give_it(relay, model, whole):
    session = await new_session()
    session.history = _with_document()
    await relay(session, "1400条は？", model=model)
    assert (DOCUMENT in relay.sent[0]) is whole and len(relay.sent) == 1


async def test_a_model_that_only_refuses_tools_keeps_the_long_document(relay):
    session = await new_session()
    session.history = _with_document()
    relay.takes_tools = False
    frames = await relay(session, "1400条は？")
    assert DOCUMENT in relay.sent[-1] and frames[-1]["type"] != "error"
    assert _notices(frames) == []
    await relay(session, "続けて。")
    before = len(relay.sent)
    await relay(session, "もう少し。")
    assert len(relay.sent) == before + 1 and DOCUMENT in relay.sent[-1]


async def test_a_model_that_takes_neither_tools_nor_length_still_answers(relay):
    session = await new_session()
    session.history = _with_document()
    relay.takes_tools = False
    frames = await relay(session, "1400条は？", characters=130_000)
    assert frames[-1]["type"] != "error" and DOCUMENT not in relay.sent[-1]
    assert _notices(frames) == ["history_trimmed"]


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


async def _long_conversation() -> tuple[str, str]:
    owner = f"long-{uuid4()}"
    conversation = str((await create_selected(owner, SG))["id"])
    for number in range(6):
        await models.save_message(owner, "user", f"{number}番目" + "実験記録" * 950, SG, conversation_id=conversation)
        await models.save_message(owner, "assistant", f"[EMO:neutral] {number}番目の答えよ。", SG,
                                  conversation_id=conversation)
    return owner, conversation


async def _opened_again(owner, conversation):
    registry.clear()
    return (await refresh_cache(SG, owner, conversation)).cache


async def test_a_long_conversation_without_a_summary_is_all_there_after_a_restart(isolated_store):  # noqa: F811
    owner, conversation = await _long_conversation()
    cache = await _opened_again(owner, conversation)
    assert len(cache.history) == 12 and cache.memory_summary == ""


@pytest.mark.parametrize("answer", ["それまでの要約", "NO_WORKING_CONTEXT"])
async def test_a_restart_goes_on_right_after_what_the_summary_covers(isolated_store, answer):  # noqa: F811
    summarised: list[dict] = []

    class Summariser:
        async def compress_history(self, history, old_summary="", **kwargs):
            summarised.extend(history)
            return answer

    owner, conversation = await _long_conversation()
    slot = await refresh_cache(SG, owner, conversation)
    session = SessionState(owner)
    session.identity_mode = "self"
    await schedule_history_compression(slot, ProviderSnapshot(
        provider_id="test", model_id="test-compression", adapter=Summariser(),
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.COMPRESSION})),
    ), session)
    await asyncio.gather(*session.background_tasks)
    before = list(slot.cache.history)
    cache = await _opened_again(owner, conversation)
    assert cache.history == before
    assert [row["id"] for row in summarised + cache.history] == [
        row["id"] for row in await models.get_messages_after(owner, SG, conversation, 0)
    ]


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
