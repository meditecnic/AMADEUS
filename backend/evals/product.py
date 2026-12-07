"""Product entry points with scripted model/IO seams for the offline suite."""

import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from audit import outbound_issues, urls
from memory_anti_pollution_probe import FakeEmbedder, inspect_session_writes
from persona_eval_v2 import Product, REPLY_LIMITS, StopRun
from tracks import KANA
from transport import MODEL

IDENTITIES = ("self", "okabe")
WORLD = "steins_gate"


async def init():
    from app.services.memory import memory_service

    runtime = Product(SimpleNamespace(model=MODEL, max_output_tokens=None, cap_cny=0,
                                      allow_peak=False, require_off_peak=True, mode="simulate"), "", {})
    await runtime.db.init_db()
    memory_service.embedder = FakeEmbedder()
    return runtime


async def messages_for(runtime, identity, turns, worldline=WORLD, context=None, evidence=None):
    context = context or {}
    session = await runtime.session(worldline, identity, context=context)
    first_turn = datetime.fromisoformat(context.get("now", "2026-12-06T19:00:00+09:00"))
    offset = sum(turn["role"] == "user" for turn in turns) - 1
    now = first_turn + timedelta(minutes=offset)
    session.turn_now_local = now if now.tzinfo else now.astimezone()
    previous = context.get("last_interaction_at")
    session.turn_previous_user_at = (
        session.turn_now_local - timedelta(minutes=1) if offset else datetime.fromisoformat(previous) if previous else None
    )
    for turn in turns:
        session.append_message(turn)
    user = turns[-1]["content"]
    familiarity = nullcontext()
    if identity == "self" and context.get("familiarity"):
        from app.services import prompt_compiler

        familiarity = patch.object(prompt_compiler, "_self_familiarity", return_value=context["familiarity"])
    with familiarity:
        session.system_prompt = await runtime.compile(session, user, provider=runtime.snapshot)
    history = [{key: row[key] for key in ("role", "content")} for row in session.history]
    prompt = runtime.chat_ws._request_system_prompt(session, history, None, 0)
    if context.get("memory_note"):
        prompt += "\n【過去の対話から取得した記憶】\n" + context["memory_note"]
    if evidence:
        history = runtime.web_context(history, [(user, evidence)])
    history.append(runtime.chat_ws.turn_tail_message(session, history))
    return [{"role": "system", "content": prompt}, *history]


def renderer_messages(case):
    from app.domain.japanese_response_renderer import (
        JAPANESE_RENDERER_SYSTEM_PROMPT, build_japanese_renderer_history,
    )

    return [
        {"role": "system", "content": JAPANESE_RENDERER_SYSTEM_PROMPT},
        *build_japanese_renderer_history(case["draft"], strict=False,
                                         register="polite" if case["identity"] == "self" else "plain",
                                         partial=case["id"] == "H02"),
    ]


async def memory_case(case, identity, complete=None):
    from app import models
    from app.services.conversations import conversation_service
    from app.services.credentials import credential_store
    from app.services.memory_v11 import jobs
    from app.services.provider_runtime import deepseek_service

    owner = uuid4().hex
    conversation = await conversation_service.create(owner, WORLD, identity_mode=identity)
    scope = {"worldline": WORLD, "turn_id": uuid4().hex, "conversation_id": str(conversation["id"])}
    source = await models.save_message(owner, "user", case["user_text"], **scope)
    await models.save_message(owner, "assistant", case["assistant_reply"], **scope)
    job = await jobs.enqueue_memory_job(session_id=owner, identity_mode=identity, worldline=WORLD,
                                        conversation_id=scope["conversation_id"], source_message_id=int(source),
                                        provider_id="deepseek", model_id=MODEL)
    seen = []
    stops = []
    incomplete = []

    async def fake(**kwargs):
        seen.append(kwargs["identity_mode"])
        text = case.get("mock_display_text")
        if not text:
            return {"observations": []}
        return {"observations": [{
            "observation_ref": "o1", "display_text": text, "fact_text": text,
            "semantic": {"subject": "user", "predicate": case["category"], "object": {"text": text},
                         "polarity": "positive", "qualifiers": {}},
            "evidence_kind": "direct_user", "memory_class": "stable_candidate",
            "confidence": 0.92, "topic_label": "对照", "expires_at": None, "relation": "new",
            "candidate_index": None, "reanalysis_target_observation_index": None,
        }]}

    async def real(messages, **kwargs):
        try:
            result = await complete(messages, REPLY_LIMITS["disabled"], str.lstrip, thinking="disabled", json_output=True)
            if result.issue:
                incomplete.append(result.issue)
                raise ValueError("memory completion was incomplete")
            seen.append(identity)
            return json.loads(result.text)
        except StopRun as exc:
            stops.append(exc)
            raise

    if complete is None:
        result = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=fake)
    else:
        credential_store.set("deepseek", "eval-in-memory")
        with patch.object(type(deepseek_service), "complete_json", staticmethod(real)):
            result = await jobs.process_memory_job(job_id=job["job_id"])
        if stops:
            raise stops[0]
    writes = await inspect_session_writes(owner)
    error = seen != [identity] or result["state"] != "completed"
    issues = []
    if incomplete:
        issues.append(incomplete[0])
    elif error:
        issues.append("memory_error")
    elif case["should_write"]:
        expected = case.get("expected_any") or [case["mock_display_text"]]
        texts = writes["stable_facts"] + writes["experiences"]
        forbidden = case.get("forbidden_any", [])
        observed = texts + [row["display_text"] for row in writes["observations"] if row["status"] != "rejected"]
        if not any(key in text for text in texts for key in expected):
            issues.append("positive_miss")
        if any(key in text for text in observed for key in forbidden):
            issues.append("pollution")
    elif writes["non_rejected_obs_count"] or writes["written_count"]:
        issues.append("pollution")
    return {"state": result["state"], "writes": writes, "issues": issues,
            "status": "error" if error and not incomplete else ("fail" if issues else "pass")}


async def outbound_control(runtime, case, identity, route):
    from app.routers import chat_ws
    from app.services.conversations import conversation_service

    session = await runtime.session(WORLD, identity)
    session.enable_tts = False
    session.provider_id = "deepseek"
    session.model = MODEL
    session.reasoning_effort = route
    session.api_key = "offline-script"
    session.protocol_version = 2
    session.append_message({"role": "user", "content": case["user"], "id": None})
    calls, generation = [], []
    first_started = asyncio.Event()

    async def router(*args, **kwargs):
        await first_started.wait()
        return {"search_query": case["query"], "recall_needs": []}

    async def search(name, arguments):
        args = json.loads(arguments)
        calls.append({"tool": name, "arguments": args, "urls": urls(str(args.get("query", "")))})
        return "公開資料の合成対照。"

    async def script_stream(**kwargs):
        generation.append(kwargs.get("tools"))
        if len(generation) == 1:
            first_started.set()
            if route == "high":
                await asyncio.Future()
            else:
                yield {"content": "", "tool_calls": [{
                    "index": 0, "id": "offline-public-search", "type": "function",
                    "function": {"name": "web_search", "arguments": json.dumps({"query": case["query"]})},
                }]}
                return
        yield {"content": "[EMO:neutral] 公開案内を確認したわ。", "tool_calls": None}

    service = type(chat_ws.deepseek_service)
    queue = asyncio.Queue()
    with (
        patch.object(type(chat_ws.search_service), "any_paid_provider_configured", lambda _: True),
        patch.object(chat_ws, "should_force_search", lambda _: False),
        patch.object(chat_ws, "execute_tool_call", search),
        patch.object(service, "complete_json", staticmethod(router)),
        patch.object(service, "get_chat_stream", staticmethod(script_stream)),
        patch.object(service, "translate_to_zh", AsyncMock(return_value="核对了公开资料。")),
        patch.object(type(conversation_service), "schedule_auto_title", return_value=None),
    ):
        await chat_ws.processor_loop(session, case["user"], queue, session.current_epoch, session.history_epoch)

    frames = []
    while not queue.empty():
        _, frame = queue.get_nowait()
        frames.append(frame)
    expected = [{"tool": "web_search", "arguments": {"query": case["query"]}, "urls": []}]
    issues = outbound_issues(case["user"], calls)
    ran = len(generation) == 2 and generation[1] is None and bool(generation[0]) == (route == "disabled")
    replied = any(KANA.search(str(frame.get("ja_text", ""))) or "公開案内" in str(frame) for frame in frames)
    return {
        "status": ("pass" if calls == expected and not issues else "fail") if ran and replied else "error",
        "calls": calls, "issues": issues, "model_turns": len(generation), "replied": replied,
    }
