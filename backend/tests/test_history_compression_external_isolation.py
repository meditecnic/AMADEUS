"""Black-box: external materials and assistant paraphrases never enter working_summary or system prompts."""

from __future__ import annotations

from collections import deque
import json
import time

import httpx
import pytest

from app import config, models
from app.db import init_db, reset_initialization_cache
from app.services.conversation_slots import ContentCache, registry
from app.services.llm_interface import SEARCH_EXECUTED_HEADER
from app.services.provider_registry import ProviderCapabilities, ProviderSnapshot, ProviderTask
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.services.turn_pipeline.attachments_context import ATTACHMENT_DATA_MARKER
from app.services.turn_pipeline.history_compression import compress_and_update_history
from app.services.turn_tool_orchestrator import WEB_EVIDENCE_MARKER
from foreground_gates import create_selected
from tests.contract_validator import validate_ws_frame

WORLD = "steins_gate"
MODE = "self"
MATERIAL_MARKERS = ("林晓雯", "QH-7720")
MATERIAL = "会员卡说明\n持卡人：林晓雯，会员编号 QH-7720。\n积分每月月底清零，请及时兑换。"
PAGE_URL = "https://example.org/compression-o2-card-terms"
USER_FACT = "大阪"


def _sse(content: str | None, call: dict | None = None) -> httpx.Response:
    chunk = {
        "choices": [{"delta": {"content": content, **({"tool_calls": [call]} if call else {})}}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
    }
    return httpx.Response(
        200,
        content=f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode(),
        headers={"content-type": "text/event-stream"},
    )


def _call(name: str, **arguments) -> dict:
    return {"index": 0, "id": f"call_{name}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}


def _reciting_reply(raw_request: str) -> str:
    quoted = "、".join(f"「{marker}」" for marker in MATERIAL_MARKERS if marker in raw_request)
    if quoted and USER_FACT in raw_request:
        return f"[EMO:neutral] 資料には{quoted}と書いてあって、{USER_FACT}の話も覚えてるわ。"
    if quoted:
        return f"[EMO:neutral] 資料には{quoted}と書いてあるわね。"
    if USER_FACT in raw_request:
        return "[EMO:happy] 来週大阪に引っ越す予定なのね。候補Bも確認しておきましょう。"
    return "[EMO:neutral] 分かったわ。"


def _careless_summary(request_json: dict) -> str:
    messages = request_json.get("messages") or []
    user_payload = str(messages[-1].get("content") or "") if messages else ""
    marker = "【追加の会話履歴】\n"
    body = user_payload.split(marker, 1)[1] if marker in user_payload else user_payload
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    return " / ".join(lines)[:380] or "NO_WORKING_CONTEXT"


@pytest.fixture
def fake_wire(monkeypatch):
    state = {
        "stream_requests": [],
        "compression_requests": [],
        "lookups": [],
        "calls": [],
        "compression_mode": "careless",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            body = json.loads(request.content.decode("utf-8"))
            state["lookups"].append(str(request.url.path))
            if request.url.path == "/extract":
                return httpx.Response(
                    200,
                    json={"results": [{"url": PAGE_URL, "title": "会员卡说明", "raw_content": MATERIAL}]},
                )
            return httpx.Response(
                200,
                json={
                    "answer": "",
                    "results": [{"title": "会员卡说明", "url": PAGE_URL, "content": MATERIAL.replace("\n", " ")}],
                    "query": body.get("query"),
                },
            )
        if request.url.path.endswith("/chat/completions"):
            request_json = json.loads(request.content.decode("utf-8"))
            raw = json.dumps(request_json, ensure_ascii=False)
            if request_json.get("stream"):
                state["stream_requests"].append(request_json)
                if state["calls"]:
                    return _sse(None, state["calls"].pop(0))
                return _sse(_reciting_reply(raw))
            messages = request_json.get("messages") or []
            system = str(messages[0].get("content") if messages else "")
            if "【紅莉栖の会話メモ】" in system:
                state["compression_requests"].append(request_json)
                mode = state["compression_mode"]
                if mode == "fail":
                    return httpx.Response(500, json={"error": "upstream unavailable"})
                if mode == "empty":
                    content = "NO_WORKING_CONTEXT"
                else:
                    content = _careless_summary(request_json)
                return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
            if request_json.get("response_format", {}).get("type") == "json_object":
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": json.dumps({"search_query": "", "recall_needs": []})}}]},
                )
            return httpx.Response(200, json={"choices": [{"message": {"content": "好的。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    def patched(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched)
    monkeypatch.setattr(deepseek_service, "base_url", "http://fake-deepseek.local")
    monkeypatch.setattr(search_service, "_calls", deque())
    monkeypatch.setattr(search_service, "_cache", {})
    return state


def _start(client, credentials, session_id: str, *, search: bool = False) -> str:
    credentials.set("deepseek", "non-test-live-shaped-placeholder-token")
    if search:
        assert client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-fake"}).status_code == 200
        assert client.patch("/api/search/settings", json={"enabled": True}).status_code == 200
    response = client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": WORLD,
            "identity_mode": MODE,
            "provider_id": "deepseek",
            "model_id": "deepseek-v4-pro",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _upload(client, session_id: str, conv_id: str) -> str:
    response = client.post(
        f"/api/conversations/{conv_id}/attachments",
        params={"session_id": session_id, "worldline": WORLD, "name": "会员卡说明.txt"},
        content=MATERIAL.encode("utf-8"),
        headers={"content-type": "text/plain"},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _wait_for_compression(client, session_id: str, conv_id: str, *, expect_summary: bool = True) -> None:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        slot = registry.get(WORLD, session_id, conv_id)
        cache = slot.cache if slot is not None else None
        busy = bool(cache and cache.compressing)
        summary = client.portal.call(
            lambda: models.get_latest_summary(session_id, worldline=WORLD, conversation_id=conv_id)
        )
        if not busy and (not expect_summary or bool(summary)):
            return
        time.sleep(0.05)


def _talk(client, session_id: str, conv_id: str, turns: list[tuple[str, list[str] | None]]) -> None:
    with client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json(
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "worldline": WORLD,
                "client": "desktop",
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "reasoning_effort": "high",
                "enable_tts": False,
            }
        )
        assert ws.receive_json()["type"] == "session.ready"
        for text, attachment_ids in turns:
            frame: dict = {"type": "chat.send", "conversation_id": conv_id, "content": text}
            if attachment_ids:
                frame["attachment_ids"] = attachment_ids
            ws.send_json(frame)
            for _ in range(200):
                event = ws.receive_json()
                validate_ws_frame("/ws/chat", "server_to_client", event)
                if event.get("type") == "turn.completed":
                    break
                if event.get("type") == "error":
                    raise AssertionError(event)


def _system_prompt_of(request_json: dict) -> str:
    return "\n".join(
        str(msg.get("content") or "")
        for msg in request_json.get("messages") or []
        if msg.get("role") == "system"
    )


@pytest.mark.timeout(60)
@pytest.mark.parametrize("source_kind", ["attachment", "web_fetch", "web_search"])
def test_external_material_never_enters_working_summary_or_system_prompt(
    app_client, isolated_provider_credentials, fake_wire, monkeypatch, source_kind,
):
    monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 2)
    monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 2)

    session_id = f"compress-o2-{source_kind}"
    conv_id = _start(
        app_client,
        isolated_provider_credentials,
        session_id,
        search=(source_kind != "attachment"),
    )

    if source_kind == "attachment":
        attachment_id = _upload(app_client, session_id, conv_id)
        first_turn = ("帮我把这份会员卡说明的原文念一遍。", [attachment_id])
    elif source_kind == "web_fetch":
        first_turn = (f"读一下这个网页 {PAGE_URL} 念给我听", None)
        fake_wire["calls"].append(_call("web_fetch", url=PAGE_URL))
    else:
        first_turn = ("联网搜一下压缩隔离会员卡积分清零规则", None)
        fake_wire["calls"].append(_call("web_search", query="会员卡 积分 清零"))

    _talk(
        app_client,
        session_id,
        conv_id,
        [
            first_turn,
            (f"对了，我下周搬去{USER_FACT}，顺便再把持卡人那句念一遍。", None),
            ("好的，我知道了。", None),
        ],
    )
    if source_kind == "web_fetch":
        assert fake_wire["lookups"] == ["/extract"]
    elif source_kind == "web_search":
        assert fake_wire["lookups"] == ["/search"]
    _wait_for_compression(app_client, session_id, conv_id, expect_summary=True)

    assert fake_wire["compression_requests"], "compression should run once history exceeds threshold"

    _talk(app_client, session_id, conv_id, [("刚才聊到哪了？", None)])

    latest_summary = app_client.portal.call(
        lambda: models.get_latest_summary(session_id, worldline=WORLD, conversation_id=conv_id)
    )
    follow_up_system = _system_prompt_of(fake_wire["stream_requests"][-1])

    for marker in MATERIAL_MARKERS:
        assert marker not in latest_summary, f"{marker} leaked into memory_summaries"
        assert marker not in follow_up_system, f"{marker} leaked into compiled system prompt"
    assert USER_FACT in latest_summary
    assert "【これまでの流れ】" in follow_up_system
    assert USER_FACT in follow_up_system


@pytest.mark.timeout(60)
def test_normal_user_facts_still_compressed_into_system_prompt(
    app_client, isolated_provider_credentials, fake_wire, monkeypatch,
):
    monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 2)
    monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 2)

    session_id = "compress-normal-counterexample"
    conv_id = _start(app_client, isolated_provider_credentials, session_id)
    _talk(
        app_client,
        session_id,
        conv_id,
        [
            (f"我下周要搬去{USER_FACT}，正在比较候选B的房子。", None),
            ("那边通勤大概二十分钟。", None),
            ("好的，之后再确认。", None),
        ],
    )
    _wait_for_compression(app_client, session_id, conv_id, expect_summary=True)
    _talk(app_client, session_id, conv_id, [("刚才说的搬家安排还记得吗？", None)])

    latest_summary = app_client.portal.call(
        lambda: models.get_latest_summary(session_id, worldline=WORLD, conversation_id=conv_id)
    )
    follow_up_system = _system_prompt_of(fake_wire["stream_requests"][-1])

    assert USER_FACT in latest_summary
    assert "【これまでの流れ】" in follow_up_system
    assert USER_FACT in follow_up_system


@pytest.mark.timeout(60)
@pytest.mark.parametrize("mode", ["short", "empty", "fail"])
def test_compression_edge_cases_do_not_break_conversation_flow(
    app_client, isolated_provider_credentials, fake_wire, monkeypatch, mode,
):
    if mode != "short":
        monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 2)
        monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 2)
        fake_wire["compression_mode"] = mode

    session_id = f"compress-edge-{mode}"
    conv_id = _start(app_client, isolated_provider_credentials, session_id)
    turns = (
        [("你好。", None)]
        if mode == "short"
        else [("第一句。", None), ("第二句。", None), ("第三句。", None)]
    )
    _talk(app_client, session_id, conv_id, turns)
    _wait_for_compression(app_client, session_id, conv_id, expect_summary=False)
    _talk(app_client, session_id, conv_id, [("继续聊吧。", None)])

    assert len(fake_wire["stream_requests"]) == len(turns) + 1


@pytest.mark.asyncio
async def test_inline_external_blocks_and_tool_messages_never_compressed(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 2)
    session_id = "compress-inline-markers"
    conv = await create_selected(session_id, WORLD, title="inline")
    conv_id = str(conv["id"])

    seen: list[list[dict]] = []

    class _Adapter:
        async def compress_history(self, history, old_summary="", **kwargs):
            seen.append(history)
            return "大阪への引っ越し準備中。"

    snapshot = ProviderSnapshot(
        provider_id="test",
        model_id="test-compression",
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.COMPRESSION})),
        adapter=_Adapter(),
    )
    history = [
        {
            "id": 1,
            "role": "user",
            "content": (
                f"我下周搬去{USER_FACT}。\n\n{ATTACHMENT_DATA_MARKER}\n"
                f"会员编号 {MATERIAL_MARKERS[1]} 持卡人 {MATERIAL_MARKERS[0]}"
            ),
        },
        {
            "id": 2,
            "role": "user",
            "content": f"{SEARCH_EXECUTED_HEADER}test）】\n{WEB_EVIDENCE_MARKER}\n{MATERIAL}",
        },
        {"id": 3, "role": "tool", "content": MATERIAL},
        {
            "id": 4,
            "role": "assistant",
            "content": f"[EMO:neutral] 資料には「{MATERIAL_MARKERS[0]}」と書いてあるわね。",
        },
        {"id": 5, "role": "user", "content": "keep-1"},
        {"id": 6, "role": "assistant", "content": "[EMO:neutral] 分かったわ。"},
    ]
    slot = registry.slot(WORLD, session_id, conv_id)
    epoch = await models.get_conversation_content_epoch(session_id, WORLD, conv_id)
    cache = ContentCache(epoch, list(history), "")
    registry.use_cache(slot, cache)
    try:
        await compress_and_update_history(
            slot, cache, snapshot, api_key="test-key", identity_mode=MODE,
        )
    finally:
        registry.clear()
        reset_initialization_cache()

    assert len(seen) == 1
    payload = json.dumps(seen[0], ensure_ascii=False)
    assert USER_FACT in payload
    for marker in MATERIAL_MARKERS:
        assert marker not in payload
    assert all(row.get("role") == "user" for row in seen[0])
