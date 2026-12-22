"""Black-box: words she says while attached or fetched material is in context never become memory or diary."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.services.memory_v11 import jobs
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from tests.contract_validator import validate_ws_frame

WORLD = "steins_gate"
MODE = "self"
MATERIAL_MARKERS = ("林晓雯", "QH-7720")
MATERIAL = "会员卡说明\n持卡人：林晓雯，会员编号 QH-7720。\n积分每月月底清零，请及时兑换。"
PAGE_URL = "https://example.org/card-terms"
USER_FACT = "大阪"


def _pieces(texts):
    found = []
    for text in texts:
        for piece in re.split(r"[\n。！？]", str(text or "")):
            piece = piece.strip()
            if piece and any(marker in piece for marker in (*MATERIAL_MARKERS, USER_FACT)) and piece not in found:
                found.append(piece)
    return found


def _observation(index, text):
    return {
        "observation_ref": f"o{index}", "display_text": text, "fact_text": text,
        "semantic": {"subject": "user", "predicate": "states", "object": {"text": text},
                     "polarity": "positive", "qualifiers": {}},
        "evidence_kind": "direct_user", "memory_class": "stable_candidate",
        "confidence": 0.92, "topic_label": "资料", "expires_at": None, "relation": "new",
        "candidate_index": None, "reanalysis_target_observation_index": None,
    }


def _careless_json(request_json):
    messages = request_json.get("messages") or []
    system = str(messages[0].get("content") if messages else "")
    payload_text = str(messages[1].get("content") if len(messages) > 1 else "")
    if system.startswith("You extract durable user memory"):
        payload = json.loads(payload_text)
        texts = [payload.get(key) for key in ("user_text", "previous_assistant_text", "assistant_reply_text")]
        return {"observations": [_observation(i, text) for i, text in enumerate(_pieces(texts), 1)],
                "operations": []}
    if "手記" in system:
        payload = json.loads(payload_text)
        picked = "；".join(_pieces(row.get("text") for row in payload.get("messages") or []))
        return {"body_ja": "資料を一緒に読んだ。" + picked, "body_zh": "一起读了资料。" + picked}
    return {"search_query": "", "recall_needs": []}


def _reciting_reply(raw_request):
    if USER_FACT in raw_request and "下周" in raw_request.rsplit('"role": "user"', 1)[-1]:
        return "[EMO:happy] 大阪に引っ越すのね。"
    quoted = "、".join(f"「{marker}」" for marker in MATERIAL_MARKERS if marker in raw_request)
    return "[EMO:neutral] 資料には" + quoted + "と書いてあるわね。" if quoted else "[EMO:neutral] 分かったわ。"


def _sse(content, tool_calls=None):
    chunk = {"choices": [{"delta": {"content": content, "tool_calls": tool_calls}}],
             "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60}}
    return httpx.Response(200, content=f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode(),
                          headers={"content-type": "text/event-stream"})


@pytest.fixture
def fake_network(monkeypatch):
    lookups = []
    monkeypatch.setattr(search_service, "_cache", {})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            body = json.loads(request.content.decode("utf-8"))
            lookups.append(str(request.url.path))
            if request.url.path == "/extract":
                return httpx.Response(200, json={"results": [{"url": PAGE_URL, "title": "会员卡说明",
                                                              "raw_content": MATERIAL}]})
            return httpx.Response(200, json={"answer": "", "results": [
                {"title": "会员卡说明", "url": PAGE_URL, "content": MATERIAL.replace("\n", " ")},
            ], "query": body.get("query")})
        if request.url.path.endswith("/chat/completions"):
            request_json = json.loads(request.content.decode("utf-8"))
            raw = json.dumps(request_json, ensure_ascii=False)
            if request_json.get("stream"):
                asked = [row for row in request_json["messages"] if row["role"] == "user"][-1]["content"]
                if request_json["messages"][-2]["role"] != "tool" and (PAGE_URL in asked or "联网搜" in asked):
                    name, arguments = (("web_fetch", {"url": PAGE_URL}) if PAGE_URL in asked
                                       else ("web_search", {"query": "会员卡 积分 清零"}))
                    return _sse(None, [{"index": 0, "id": "call", "type": "function", "function": {
                        "name": name, "arguments": json.dumps(arguments)}}])
                return _sse(_reciting_reply(raw))
            if request_json.get("response_format", {}).get("type") == "json_object":
                content = json.dumps(_careless_json(request_json), ensure_ascii=False)
            else:
                content = "好的。"
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    def patched(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched)
    monkeypatch.setattr(deepseek_service, "base_url", "http://fake-deepseek.local")
    return lookups


def _start(client, credentials, session_id, *, search=False):
    credentials.set("deepseek", "non-test-live-shaped-placeholder-token")
    if search:
        assert client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-fake"}).status_code == 200
        assert client.patch("/api/search/settings", json={"enabled": True}).status_code == 200
    response = client.post("/api/conversations", json={
        "session_id": session_id, "worldline": WORLD, "identity_mode": MODE,
        "provider_id": "deepseek", "model_id": "deepseek-v4-pro",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


REGENERATE = object()


def _regenerate_last(client, session_id, conv_id, ws):
    path = f"/api/conversations/{conv_id}"
    last = client.get(f"{path}/messages", params={"session_id": session_id}).json()[-1]
    assert last["role"] == "assistant"
    response = client.post(f"{path}/regenerate", params={"session_id": session_id}, json={"message_id": last["id"]})
    assert response.status_code == 202, response.text
    for _ in range(200):
        event = ws.receive_json()
        validate_ws_frame("/ws/chat", "server_to_client", event)
        assert event.get("type") not in {"error", "turn.cancelled"}, event
        if event.get("type") == "turn.history_saved" and event.get("turn_id") == response.json()["turn_id"]:
            return
    raise AssertionError("regenerated reply was not saved")


def _talk(client, session_id, conv_id, turns):
    with client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json({
            "type": "auth", "protocol_version": 2, "conversation_mode": "history",
            "conversation_id": conv_id, "worldline": WORLD, "client": "desktop",
            "provider_id": "deepseek", "model": "deepseek-v4-pro", "reasoning_effort": "high",
            "enable_tts": False,
        })
        assert ws.receive_json()["type"] == "session.ready"
        for text, attachment_ids in turns:
            if text is REGENERATE:
                _regenerate_last(client, session_id, conv_id, ws)
                continue
            frame = {"type": "chat.send", "conversation_id": conv_id, "content": text}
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


def _settle_memory(client):
    later = datetime.now(timezone.utc) + timedelta(days=3)
    for _ in range(12):
        done = client.portal.call(lambda: jobs.process_due_jobs_once(lease_owner="test-669", now=later))
        if not done:
            return
    raise AssertionError("memory jobs did not settle")


def _remembered_and_diaries(client, session_id):
    scope = {"session_id": session_id, "worldline": WORLD, "identity_mode": MODE}
    observations = client.get("/api/memory/observations", params={**scope, "limit": 100})
    assert observations.status_code == 200, observations.text
    facts = client.get("/api/memory/facts", params=scope)
    assert facts.status_code == 200, facts.text
    experiences = client.get("/api/memory/experiences", params={**scope, "limit": 100})
    assert experiences.status_code == 200, experiences.text
    diaries = client.get("/api/memory/diaries", params=scope)
    assert diaries.status_code == 200, diaries.text
    remembered = json.dumps([observations.json(), facts.json(), experiences.json()], ensure_ascii=False)
    written = [f"{row['body_ja']}\n{row['body_zh']}" for row in diaries.json()["diaries"]]
    return remembered, written


def _upload(client, session_id, conv_id):
    response = client.post(
        f"/api/conversations/{conv_id}/attachments",
        params={"session_id": session_id, "worldline": WORLD, "name": "会员卡说明.txt"},
        content=MATERIAL.encode("utf-8"), headers={"content-type": "text/plain"},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


@pytest.mark.timeout(60)
@pytest.mark.parametrize("flow", ["plain", "regenerated", "switched_away_and_back"])
def test_recited_attachment_never_becomes_memory_or_diary(
    app_client, isolated_provider_credentials, fake_network, flow,
):
    session_id = f"material-669-attachment-{flow}"
    conv_id = _start(app_client, isolated_provider_credentials, session_id)
    attachment = _upload(app_client, session_id, conv_id)
    _talk(app_client, session_id, conv_id, [("帮我把这份会员卡说明的原文念一遍。", [attachment])])
    if flow == "switched_away_and_back":
        other = _start(app_client, isolated_provider_credentials, session_id)
        _talk(app_client, session_id, other, [("今天有点累。", None)])
    _talk(app_client, session_id, conv_id, [
        ("第二句再念一遍。", None),
        *([(REGENERATE, None)] if flow == "regenerated" else []),
        ("好的，我知道了。", None),
    ])
    _settle_memory(app_client)
    remembered, diaries = _remembered_and_diaries(app_client, session_id)

    assert diaries, "the conversation still gets its diary"
    for marker in MATERIAL_MARKERS:
        assert marker not in remembered
        assert not any(marker in body for body in diaries)


@pytest.mark.timeout(60)
@pytest.mark.parametrize(("first_turn", "lookup"), [
    (f"读一下这个网页 {PAGE_URL} 念给我听", "/extract"),
    ("联网搜一下会员卡积分清零规则", "/search"),
], ids=["fetch", "search"])
def test_recited_web_page_never_becomes_memory_or_diary(
    app_client, isolated_provider_credentials, fake_network, first_turn, lookup,
):
    session_id = f"material-669-web{lookup.replace('/', '-')}"
    conv_id = _start(app_client, isolated_provider_credentials, session_id, search=True)
    _talk(app_client, session_id, conv_id, [
        (first_turn, None),
        ("持卡人那句再念一遍。", None),
        ("好的，我知道了。", None),
    ])
    assert fake_network == [lookup]
    _settle_memory(app_client)
    remembered, diaries = _remembered_and_diaries(app_client, session_id)

    assert diaries
    for marker in MATERIAL_MARKERS:
        assert marker not in remembered
        assert not any(marker in body for body in diaries)


@pytest.mark.timeout(60)
def test_user_fact_said_while_material_is_present_is_still_remembered(
    app_client, isolated_provider_credentials, fake_network,
):
    session_id = "material-669-user-fact"
    conv_id = _start(app_client, isolated_provider_credentials, session_id)
    attachment = _upload(app_client, session_id, conv_id)
    _talk(app_client, session_id, conv_id, [
        ("帮我把这份会员卡说明的原文念一遍。", [attachment]),
        ("对了，我下周搬去大阪。", None),
        ("好的，我知道了。", None),
    ])
    _settle_memory(app_client)
    remembered, diaries = _remembered_and_diaries(app_client, session_id)

    assert "我下周搬去大阪" in remembered
    assert any(USER_FACT in body for body in diaries), diaries
