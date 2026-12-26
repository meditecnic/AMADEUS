"""Whole turns on a ChatGPT plan: /ws/chat, the real turn engine and the real background worker, OpenAI played.

What is asked of them: she keeps her tools, a refusal is told and not asked around, and what runs in the background
waits with her instead of trying again and again.
"""

import json
import time

import pytest
from chatgpt_server import LIMIT, OpenAI, completed, said
from foreground_gates import Peer, auth, send

from app.security.sealed_file import RecordInMemory
from app.services import chatgpt_plan
from app.services.chatgpt_account import chatgpt_account
from app.services.memory_v11 import jobs
from tests.contract_validator import validate_http_response, validate_ws_frame

MODEL = "gpt-6.2-sol"
FACT = "用户最爱喝焙茶"


def kind(body: dict) -> str:
    if body.get("tools"):
        return "her words"
    if body.get("text"):
        return "memory" if "observations" in body["instructions"] else "json"
    return "subtitle"


def play(body: dict) -> list[dict]:
    if kind(body) == "memory":
        semantic = {"subject": "user", "relation": "likes", "object": "焙茶"}
        answer = {"observations": [{
            "observation_ref": "o1", "display_text": FACT, "semantic": semantic, "evidence_kind": "direct_user",
            "memory_class": "stable_candidate", "confidence": 0.95, "topic_label": "偏好",
        }], "operations": [{
            "op": "CREATE", "observation_ref": "o1", "target_fact_id": None, "expected_version": None,
            "fact_text": FACT, "reason_code": "direct_durable_statement",
        }]}
        return [said(json.dumps(answer, ensure_ascii=False)), completed()]
    return [said({"her words": "[EMO:neutral] ふうん、焙じ茶ね。", "json": '{"title": "茶"}', "subtitle": "嗯，焙茶啊。"}[kind(body)]),
            completed()]


@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setattr(chatgpt_account, "_store", RecordInMemory())
    server = OpenAI().install(monkeypatch)
    server.answer = play
    yield server
    chatgpt_account.current = None


@pytest.fixture
def her(openai, app_client, monkeypatch):
    monkeypatch.setattr(jobs, "WAIT_SECONDS", 0)
    assert app_client.post("/api/providers/chatgpt/sign-in", json={}).status_code == 200
    until(lambda: app_client.get("/api/providers/chatgpt/account").json()["state"] == "connected")
    with app_client.websocket_connect("/ws/chat?session_id=plan-person") as session:
        peer = Peer(session)
        peer.client = app_client
        peer.send({"type": "auth", "client": "desktop", "conversation_id": None, "conversation_mode": "draft",
                   "enable_tts": False, "worldline": "steins_gate", "provider_id": "chatgpt", "model": MODEL})
        assert peer.expect("session.ready")["provider_id"] == "chatgpt"
        yield peer


def until(true, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def talk(peer: Peer, text: str) -> dict:
    """The frame that ends the turn: one is for a reply, the other for a turn that got none."""
    accepted = send(peer, text)
    assert accepted["type"] == "turn.accepted", accepted
    done = peer.next(15)
    while done["type"] not in {"turn.completed", "turn.history_saved"}:
        done = peer.next(15)
    validate_ws_frame("/ws/chat", "server_to_client", done)
    return done


def asked(openai, what: str) -> int:
    return sum(kind(body) == what for body in openai.requests)


def test_she_talks_and_remembers_on_the_plan(her, openai):
    assert "ending" not in talk(her, "我最爱喝焙茶")
    until(lambda: asked(openai, "memory") == 1 and asked(openai, "subtitle") >= 1)
    assert not any(openai.refused)


def test_what_went_out_is_counted_by_purpose_and_never_priced(her, openai):
    talk(her, "我最爱喝焙茶")
    until(lambda: asked(openai, "memory") == 1 and asked(openai, "subtitle") >= 1)

    def counted():
        response = her.client.get("/api/data/usage?range=all")
        validate_http_response("GET", "/api/data/usage", response.status_code, response.json())
        return response.json()

    until(lambda: sum(row["calls"] for row in counted()["plan"]) == len(openai.requests))
    report = counted()
    calls = {row["purpose"]: row["calls"] for row in report["plan"]}
    assert (calls["chat"], calls["memory"], calls["translation"]) == (1, 1, asked(openai, "subtitle"))
    assert report["groups"] == [] and report["unpriced_models"] == [] and report["totals_by_currency"] == {}


def test_what_waited_for_one_account_is_never_done_on_the_next_one(her, openai):
    limit = (429, {"error": {"code": LIMIT, "message": "limit"}})
    openai.refusal = lambda body: None if kind(body) == "her words" else limit
    talk(her, "我最爱喝焙茶")
    until(lambda: asked(openai, "memory") + asked(openai, "subtitle") + asked(openai, "json") >= 1)
    account = "/api/providers/chatgpt/account"
    her.client.delete(account)
    openai.subject, openai.email, openai.refusal = "user-two", "two@example.invalid", lambda body: None
    openai.requests.clear()
    assert her.client.post("/api/providers/chatgpt/sign-in", json={"another": True}).status_code == 200
    until(lambda: her.client.get(account).json()["email"] == "two@example.invalid")

    scope = "session_id=plan-person&worldline=steins_gate&identity_mode=okabe"

    def left_undone() -> list[dict]:
        return her.client.get(f"/api/memory/status?{scope}").json()["failed_jobs"]

    until(left_undone)
    assert openai.requests == []
    # It is not lost: the person may ask for it, and then it is the new account's work.
    her.client.post(f"/api/memory/jobs/{left_undone()[0]['job_id']}/retry?{scope}")
    until(lambda: asked(openai, "memory") == 1 and not left_undone())


def test_a_refused_tool_is_told_and_she_never_answers_without_it(her, openai):
    openai.refusal = lambda body: (400, {"error": {"code": "subscription_sharing_unsupported_capability", "message": "no tools"}})
    ending = talk(her, "我最爱喝焙茶")["ending"]
    assert ending["reason"] == "provider_error" and "no tools" in ending["detail"]
    assert [kind(body) for body in openai.requests] == ["her words"]


def test_at_the_limit_everything_waits_and_goes_on_when_the_plan_does(her, openai):
    limit = (429, {"error": {"code": LIMIT, "message": "limit"}})
    openai.refusal = lambda body: None if kind(body) == "her words" else limit
    talk(her, "我最爱喝焙茶")
    until(lambda: asked(openai, "memory") + asked(openai, "subtitle") + asked(openai, "json") >= 1)
    openai.refusal = lambda body: limit
    assert talk(her, "再说一句")["ending"]["reason"] == "plan_limit"
    before = len(openai.requests)
    time.sleep(5)  # The worker looks every two seconds.
    assert len(openai.requests) == before

    openai.refusal = lambda body: None
    answered: list[dict] = []
    openai.answer = lambda body: (answered.append(body), play(body))[1]
    assert "ending" not in talk(her, "现在呢？")
    # What was said while the plan was used up is remembered now, and has not become a failure to look after.
    until(lambda: any(kind(body) == "memory" and "我最爱喝焙茶" in json.dumps(body["input"], ensure_ascii=False)
                      and "现在呢" not in json.dumps(body["input"], ensure_ascii=False) for body in answered))
