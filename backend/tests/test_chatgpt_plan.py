"""Signing in with ChatGPT and asking on its plan, against a server that refuses what OpenAI's documentation refuses."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.security.sealed_file import RecordInMemory, SealedFile
from app.services import chatgpt_account as accounts
from app.services.chatgpt_account import AccountChanged, ChatGPTAccount, SignInOver, chatgpt_account
from app.services.chatgpt_plan import ChatGPTPlanAdapter
from app.services import credentials
from app.services.provider_adapters import ProviderRequestError
from app.services.provider_runtime import deepseek_service
from app.services.reply_ending import ReplyCutOff
from chatgpt_server import LIMIT, SCOPES, OpenAI, calls, completed, failed, said, sign, signing_key
from contract_validator import validate_http_response

TOOL = {"type": "function", "function": {
    "name": "recall_memory", "description": "Look back.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
}}
ASK = [{"role": "user", "content": "test"}]


def veil(data: bytes) -> bytes:
    """Stands in for the encryption of Windows: nothing readable reaches the disk."""
    return bytes(byte ^ 0x5A for byte in data)


@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setattr(chatgpt_account, "_store", RecordInMemory())
    server = OpenAI().install(monkeypatch)
    yield server
    chatgpt_account.current = None


@pytest.fixture
def client(openai):
    from app.main import app

    with TestClient(app, base_url="http://127.0.0.1") as running:
        yield running


def call(client, method: str, path: str, **options) -> dict:
    response = client.request(method, path, **options)
    assert response.status_code == 200, response.text
    validate_http_response(method, path, response.status_code, response.json())
    return response.json()


def account(client) -> dict:
    return call(client, "GET", "/api/providers/chatgpt/account")


def sign_in(client, **body) -> dict:
    status = call(client, "POST", "/api/providers/chatgpt/sign-in", json=body)
    deadline = time.monotonic() + 20
    while status["state"] == "waiting" and time.monotonic() < deadline:
        time.sleep(0.02)
        status = account(client)
    return status


def provider(client) -> dict:
    return next(row for row in client.get("/api/providers").json() if row["id"] == "chatgpt")


# Signing in


def test_one_click_connects_the_account_and_sends_no_paid_request(client, openai):
    assert account(client) == {"state": "signed_out", "email": None, "known": False, "problem": None}
    assert sign_in(client) == {"state": "connected", "email": "one@example.invalid", "known": True, "problem": None}

    asked = openai.authorizations[0]
    assert asked["client_id"] == "dynamic_agent_client" and asked["agent_name_hint"] == "Amadeus"
    assert openai.pages[0][0] == 200 and "连上了" in openai.pages[0][1]
    row = provider(client)
    assert row["configured"] and row["default_model"] == "gpt-6.2-sol"  # The first one listed, not the first by name.
    assert [entry["id"] for entry in row["catalog"]] == ["gpt-6-luna", "gpt-6.2-sol"]
    assert openai.requests == []


def test_saying_no_connects_nothing_and_can_be_changed(client, openai):
    openai.person = "refuses"
    assert sign_in(client)["problem"] == "denied"
    assert "没有连上" in openai.pages[0][1]
    assert not provider(client)["configured"] and openai.seen["POST auth.openai.com/api/accounts/oauth/token"] == 0

    openai.person = "agrees"
    assert sign_in(client)["state"] == "connected"


def test_signed_in_without_leave_to_use_the_plan_asks_for_it_next_time(client, openai):
    openai.person = "identity_only"
    status = sign_in(client)
    assert (status["state"], status["problem"], status["known"]) == ("signed_out", "plan_not_allowed", True)
    assert not provider(client)["configured"] and openai.refresh_tokens == {}

    openai.person = "agrees"
    assert sign_in(client)["state"] == "connected"
    assert openai.authorizations[1]["client_id"] == "oaiapp_1" and openai.authorizations[1]["prompt"] == "consent"


def test_a_forged_answer_neither_ends_nor_enters_the_attempt(client, openai):
    openai.person = "walks_away"
    call(client, "POST", "/api/providers/chatgpt/sign-in", json={})
    asked = openai.authorizations[0]
    port = int(asked["redirect_uri"].split(":")[2].split("/")[0])

    def raw(request: str) -> str:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.sendall(request.encode())
            return b"".join(iter(lambda: connection.recv(4096), b"")).decode()

    state = asked["state"]
    path = f"/auth/callback?code=stolen&client_id=oaiapp_9&state={state}"
    for request in (
        f"GET /auth/callback?code=stolen&client_id=oaiapp_9 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n",
        f"GET /auth/callback?code=stolen&state=guess HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n",
        f"GET {path}&state=guess HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n",
        f"GET {path} HTTP/1.1\r\nHost: evil.example:{port}\r\n\r\n",
        f"GET {path} HTTP/1.1\r\n\r\n",
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n",
        f"GET /elsewhere?state={state} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n",
        "nonsense\r\n\r\n",
    ):
        assert raw(request).startswith("HTTP/1.1 404")
    assert account(client)["state"] == "waiting"

    openai.person = "agrees"
    assert "连上了" in openai.visit(asked)[1]
    assert sign_in_settles(client)["state"] == "connected"


def sign_in_settles(client) -> dict:
    for _ in range(500):
        status = account(client)
        if status["state"] != "waiting":
            break
        time.sleep(0.02)
    return status


def test_a_closed_browser_can_be_left_or_tried_again(client, openai):
    openai.person = "walks_away"
    assert call(client, "POST", "/api/providers/chatgpt/sign-in", json={})["state"] == "waiting"
    assert call(client, "DELETE", "/api/providers/chatgpt/sign-in")["state"] == "signed_out"
    first = openai.authorizations[0]
    with pytest.raises(OSError):
        openai.visit(first, answer={"code": "late", "state": first["state"], "client_id": "oaiapp_9"})

    call(client, "POST", "/api/providers/chatgpt/sign-in", json={})
    openai.person = "agrees"
    assert sign_in(client)["state"] == "connected"  # Replaces the one that nobody answered.
    states = {asked["state"] for asked in openai.authorizations}
    assert len(states) == 3 and len({asked["nonce"] for asked in openai.authorizations}) == 3


def test_nobody_answers_in_time(client, openai, monkeypatch):
    monkeypatch.setattr(accounts, "SIGN_IN_TIMEOUT_SECONDS", 0.1)
    openai.person = "walks_away"
    assert sign_in(client)["problem"] == "timeout"


def test_no_browser_opens(client, openai):
    openai.person = "no_browser"
    assert sign_in(client)["problem"] == "browser"


def _unsigned(claims):
    parts = [{"alg": "none", "kid": "key-1"}, claims]
    return ".".join(base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode() for part in parts) + "."


@pytest.mark.parametrize(("forge", "problem"), [
    (lambda c: sign({**c, "aud": "oaiapp_other"}), "rejected"),
    (lambda c: sign({**c, "aud": [c["aud"], "oaiapp_other"]}), "rejected"),
    (lambda c: sign({**c, "azp": "oaiapp_other"}), "rejected"),
    (lambda c: sign({**c, "iss": "https://auth.openai.com.evil.example"}), "rejected"),
    (lambda c: sign({**c, "nonce": "another"}), "rejected"),
    (lambda c: sign({key: value for key, value in c.items() if key != "nonce"}), "rejected"),
    (lambda c: sign({**c, "sub": ""}), "rejected"),
    (lambda c: sign({**c, "at_hash": "AAAAAAAAAAAAAAAAAAAAAA"}), "rejected"),
    (lambda c: sign({**c, "exp": c["iat"] - 90}), "clock"),
    (lambda c: sign({**c, "iat": c["iat"] + 90}), "clock"),
    (lambda c: sign({**c, "nbf": c["iat"] + 90}), "clock"),
    (lambda c: sign(c, key=735), "rejected"),
    (lambda c: sign(c, header={"kid": "unknown"}), "rejected"),
    (lambda c: sign(c, header={"alg": "HS256"}), "rejected"),
    (lambda c: sign(c)[:-8] + "AAAAAAAA", "rejected"),
    (_unsigned, "rejected"),
    (lambda c: "not-a-token", "rejected"),
])
def test_an_id_token_that_is_not_right_connects_nothing(client, openai, forge, problem):
    openai.id_token = forge
    status = sign_in(client)
    assert (status["state"], status["problem"], status["known"]) == ("signed_out", problem, False)
    assert openai.refresh_tokens == {}  # What was issued meanwhile is given back.


@pytest.mark.parametrize(("key", "header"), [({"use": "enc"}, {}), ({"alg": "PS256"}, {}), ({"kid": None}, {"kid": None})])
def test_a_key_that_is_not_for_signing_id_tokens_signs_none(client, openai, key, header):
    openai.key, openai.id_token = key, lambda claims: sign(claims, header=header)
    assert sign_in(client)["problem"] == "rejected"


def test_the_signature_check_accepts_a_known_good_token():
    from app.services.chatgpt_oauth import _b64decode, _rs256

    # RFC 7515, appendix A.2.
    key = {"e": "AQAB", "n": (
        "ofgWCuLjybRlzo0tZWJjNiuSfb4p4fAkd_wWJcyQoTbji9k0l8W26mPddxHmfHQp-Vaw-4qPCJrcS2mJPMEzP1Pt0Bm4d4QlL-yRT-SFd2lZS-pCgNMs"
        "D1W_YpRPEwOWvG6b32690r2jZ47soMZo9wGzjb_7OMg0LOL-bSf63kpaSHSXndS5z5rexMdbBYUsLA9e-KXBdQOS-UTo7WTBEMa2R2CapHg665xsmtdV"
        "MTBQY4uDZlxvb3qCo5ZwKh9kG4LT6_I5IhlJH7aGhyxXFvUK-DWNmoudF8NAco9_h9iaGNj8q2ethFkMLs91kzk2PAcDTW9gb54h4FRWyuXpoQ")}
    message = (b"eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFtcGxlLmNvbS9pc19yb290"
               b"Ijp0cnVlfQ")
    signature = _b64decode(
        "cC4hiUPoj9Eetdgtv3hF80EGrhuB__dzERat0XF9g2VtQgr9PJbu3XOiZj5RZmh7AAuHIm4Bh-0Qc_lF5YKt_O8W2Fp5jujGbds9uJdbF9CUAr7t1dnZ"
        "cAcQjbKBYNX4BAynRFdiuB--f_nZLgrnbyTyWzO75vRK5h6xBArLIARNPvkSjtQBMHlb1L07Qe7K0GarZRmB_eSN9383LcOLn6_dO--xi12jzDwusC-e"
        "OkHWEsqtFZESc6BfI7noOPqvhJ1phCnvWh6IeYI2w9QOYEUipUTI8np6LbgGY9Fs98rqVt5AXLIhWkWywlVmtVrBp0igcN_IoypGlUPQGe77Rw")
    assert _rs256(key, message, signature)
    assert not _rs256(key, message + b"x", signature)


def test_a_new_registration_must_name_its_client(client, openai):
    openai.callback = lambda answer: {key: value for key, value in answer.items() if key != "client_id"}
    assert sign_in(client)["problem"] == "rejected"
    openai.callback = lambda answer: {**answer, "client_id": "dynamic_agent_client"}
    assert sign_in(client)["problem"] == "rejected"
    assert openai.seen["POST auth.openai.com/api/accounts/oauth/token"] == 0


@pytest.mark.parametrize(("person", "state", "problem"), [("refuses", "signed_out", "denied"), ("agrees", "connected", None)])
async def test_the_first_look_after_the_attempt_knows_how_it_ended(openai, person, state, problem):
    class Slow(RecordInMemory):
        def read(self):
            kept = super().read()
            time.sleep(0.2)  # The attempt ends meanwhile.
            return kept

    async def nothing():
        pass

    openai.person = person
    account = ChatGPTAccount(Slow())
    await account.sign_in(another=False, then=nothing)
    while (status := await account.status())["state"] == "waiting":
        pass
    assert (status["state"], status["problem"]) == (state, problem)


# Signing out, coming back, another account


def test_signing_out_ends_it_at_openai_and_the_way_back_is_the_same_registration(client, openai):
    sign_in(client)
    first = credentials.credential_store.get("chatgpt")
    status = call(client, "DELETE", "/api/providers/chatgpt/account")
    assert status == {"state": "signed_out", "email": "one@example.invalid", "known": True, "problem": None}
    assert openai.refresh_tokens == {} and not provider(client)["configured"]

    assert sign_in(client)["state"] == "connected"
    again = openai.authorizations[1]
    assert again["client_id"] == "oaiapp_1" and "agent_name_hint" not in again and "prompt" not in again
    assert again["ext_agent_host_id"] == openai.authorizations[0]["ext_agent_host_id"]
    assert credentials.credential_store.get("chatgpt") != first


def test_signing_out_without_a_confirmation_says_so_and_still_forgets_the_tokens(client, openai, monkeypatch):
    monkeypatch.setattr(accounts.oauth.time, "sleep", lambda _seconds: None)
    sign_in(client)
    openai.down.add("auth.openai.com/api/accounts/oauth/revoke")
    status = call(client, "DELETE", "/api/providers/chatgpt/account")
    assert (status["state"], status["problem"]) == ("signed_out", "not_revoked")
    assert openai.seen["POST auth.openai.com/api/accounts/oauth/revoke"] == 3
    kept = json.dumps(chatgpt_account._store.read())
    assert not [secret for secret in openai.secrets if secret in kept]


def test_another_account_has_to_be_asked_for(client, openai):
    sign_in(client)
    refused = client.post("/api/providers/chatgpt/sign-in", json={"another": True})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "already_signed_in"
    call(client, "DELETE", "/api/providers/chatgpt/account")

    openai.subject, openai.email = "user-two", "two@example.invalid"
    status = sign_in(client)
    assert (status["state"], status["problem"], status["email"]) == ("signed_out", "different_account", "one@example.invalid")
    assert openai.refresh_tokens == {}

    status = sign_in(client, another=True)
    assert (status["state"], status["email"]) == ("connected", "two@example.invalid")
    assert openai.authorizations[-1]["client_id"] == "dynamic_agent_client"


def test_a_return_that_names_another_client_is_refused(client, openai):
    sign_in(client)
    call(client, "DELETE", "/api/providers/chatgpt/account")
    openai.callback = lambda answer: {**answer, "client_id": "oaiapp_7"}
    assert sign_in(client)["problem"] == "rejected"


def test_a_key_cannot_be_put_in_the_place_of_the_sign_in(client):
    for method, options in (("POST", {"json": {"api_key": "sk-anything"}}), ("DELETE", {})):
        answer = client.request(method, "/api/providers/chatgpt/credentials", **options)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "sign_in_required")
    assert client.post("/api/providers/connect", json={"provider_id": "chatgpt", "api_key": "sk-anything"}).status_code == 422
    assert credentials.credential_store.get("chatgpt") is None


# The tokens


@pytest.fixture
async def signed_in(openai, tmp_path):
    """An account on the disk, and another run of the app that opens the same file."""
    store = SealedFile(lambda: tmp_path / "auth" / "chatgpt.bin", veil, veil)
    account = ChatGPTAccount(store)

    async def nothing():
        pass

    async def connect(**options):
        await account.sign_in(another=options.get("another", False), then=nothing)
        for _ in range(1000):
            status = await account.status()
            if status["state"] != "waiting":
                return status
            await asyncio.sleep(0.01)

    account.connect = connect
    account.next_run = lambda: ChatGPTAccount(store)
    assert (await connect())["state"] == "connected"
    return account


def adapter(account) -> ChatGPTPlanAdapter:
    return ChatGPTPlanAdapter(account=account, message_builder=deepseek_service.build_persona_messages)


@pytest.fixture
def clock(monkeypatch):
    real, ahead = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: real() + ahead[0])

    def pass_time(seconds):
        ahead[0] += seconds

    return pass_time


async def test_many_requests_at_once_renew_the_token_once(signed_in, openai, clock):
    first = await signed_in.access_token(signed_in.current)
    clock(3400)
    tokens = await asyncio.gather(*(signed_in.access_token(signed_in.current) for _ in range(12)))
    assert openai.renewals == 1 and len(set(tokens)) == 1 and tokens[0] != first
    assert await signed_in.next_run().access_token(signed_in.current) == tokens[0]


async def test_the_token_is_not_renewed_before_openai_allows_it(openai, clock, signed_in):
    openai.earliest_refresh_at = time.time() + 3400 + 3500
    clock(3400)
    renewed = await signed_in.access_token(signed_in.current)
    clock(3400)
    assert await signed_in.access_token(signed_in.current) == renewed and openai.renewals == 1
    clock(150)
    assert await signed_in.access_token(signed_in.current) != renewed and openai.renewals == 2


async def test_a_token_that_is_turned_down_early_is_renewed_all_the_same(signed_in, openai, clock):
    openai.earliest_refresh_at = time.time() + 3400 + 3000
    clock(3400)
    await signed_in.access_token(signed_in.current)
    openai.forget_access_tokens()
    assert await adapter(signed_in).translate_to_zh("はい。", api_key=signed_in.current, model="gpt-6.2-sol") == "はい。"
    assert openai.renewals == 2


async def test_a_renewal_without_leave_to_use_the_plan_ends_it_and_says_so(signed_in, openai, clock):
    openai.scopes = "email openid profile offline_access"
    clock(3400)
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).translate_to_zh("はい。", api_key=signed_in.current, model="gpt-6.2-sol")
    assert refused.value.ending.reason == "sign_in_again" and openai.requests == []
    status = await signed_in.status()
    assert (status["state"], status["problem"]) == ("sign_in_again", "plan_not_allowed")
    assert openai.refresh_tokens == {}

    openai.scopes = SCOPES
    assert (await signed_in.connect())["state"] == "connected"
    assert openai.authorizations[-1]["prompt"] == "consent"


async def test_a_clock_turned_back_does_not_keep_an_old_token(signed_in, openai, clock):
    clock(-90_000)
    await signed_in.access_token(signed_in.current)
    assert openai.renewals == 1


async def test_a_token_that_is_turned_down_is_renewed_and_the_request_sent_once_more(signed_in, openai):
    openai.forget_access_tokens()
    assert await adapter(signed_in).translate_to_zh("はい。", api_key=signed_in.current, model="gpt-6.2-sol") == "はい。"
    assert openai.renewals == 1 and openai.seen["POST api.openai.com/v1/responses"] == 2


async def test_a_token_that_stays_turned_down_is_not_asked_with_forever(signed_in, openai):
    openai.refusal = lambda body: (401, {"detail": "Unauthorized"})
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).translate_to_zh("はい。", api_key=signed_in.current, model="gpt-6.2-sol")
    assert refused.value.ending.reason == "sign_in_again"
    assert openai.seen["POST api.openai.com/v1/responses"] == 2 and openai.renewals == 1


async def test_a_sign_in_that_openai_ended_is_said_once_and_not_asked_again(signed_in, openai, clock):
    openai.refresh_tokens.clear()  # Disconnected in the settings of ChatGPT.
    clock(3400)
    connection = signed_in.current
    for _ in range(3):
        with pytest.raises(SignInOver):
            await signed_in.access_token(connection)
    status = await signed_in.status()
    assert (status["state"], status["problem"], status["known"]) == ("sign_in_again", "ended", True)
    assert openai.seen["POST auth.openai.com/api/accounts/oauth/token"] == 2  # The code, and one renewal.

    assert (await signed_in.connect())["state"] == "connected"
    assert openai.authorizations[-1]["client_id"] == "oaiapp_1" and signed_in.current == connection


async def test_an_outage_keeps_the_sign_in(signed_in, openai, clock):
    openai.down.add("auth.openai.com/api/accounts/oauth/token")
    token = await signed_in.access_token(signed_in.current)
    clock(3400)
    assert await signed_in.access_token(signed_in.current) == token
    assert await signed_in.access_token(signed_in.current) == token
    assert openai.seen["POST auth.openai.com/api/accounts/oauth/token"] == 2  # Not with every request.
    clock(400)
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).translate_to_zh("はい。", api_key=signed_in.current)
    assert refused.value.ending.reason == "provider_down" and openai.requests == []
    openai.down.clear()
    assert await signed_in.access_token(signed_in.current) != token


async def test_a_renewed_token_that_cannot_be_stored_is_not_lost(signed_in, openai, clock, monkeypatch):
    clock(3400)
    with monkeypatch.context() as full_disk:
        full_disk.setattr(SealedFile, "write", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        renewed = await signed_in.access_token(signed_in.current)
    assert await signed_in.access_token(signed_in.current) == renewed
    assert await signed_in.next_run().access_token(signed_in.current) == renewed and openai.renewals == 1


async def test_stopping_a_reply_does_not_stop_the_renewal_it_was_waiting_for(signed_in, openai, clock, monkeypatch):
    clock(3400)
    renew = openai.token
    monkeypatch.setattr(openai, "token", lambda form: (time.sleep(0.3), renew(form))[1])
    waiting = asyncio.create_task(signed_in.access_token(signed_in.current))
    await asyncio.sleep(0.1)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await signed_in.next_run().access_token(signed_in.current)
    assert openai.renewals == 1


async def test_a_record_that_cannot_be_read_is_not_a_sign_in(signed_in, tmp_path):
    (tmp_path / "auth" / "chatgpt.bin").write_bytes(b"from another computer")
    later = signed_in.next_run()
    later.restore()
    assert later.current is None
    status = await later.status()
    assert (status["state"], status["problem"]) == ("signed_out", "storage")


RUN = """
import http.client, os, sys
sys.path[:0] = [{backend!r}, {tests!r}]
import httpx
from pathlib import Path
from app.security import sealed_file
from app.services import chatgpt_account as accounts
from test_chatgpt_plan import veil

mode, address = sys.argv[1], sys.argv[2]
def handle(self, request):
    request.read()
    link = http.client.HTTPConnection("127.0.0.1", int(address), timeout=20)
    link.request(request.method, request.url.path, request.content, {{"Content-Type": request.headers.get("content-type", "")}})
    answer = link.getresponse()
    return httpx.Response(answer.status, content=answer.read(), headers={{"content-type": "application/json"}})
httpx.HTTPTransport.handle_request = handle
if mode == "dies_before_storing":
    sealed_file._replace = lambda *_: os._exit(7)
store = sealed_file.SealedFile(lambda: Path(sys.argv[3]), veil, veil)
account = accounts.ChatGPTAccount(store)
account.restore()
token = account._access_token(account.current, None)
if mode == "dies_after_storing":
    os._exit(7)
print(token)
"""


@pytest.fixture
def runs(openai, tmp_path):
    """Starts other processes of the app that share the file and reach the same server."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    import httpx

    class Relay(BaseHTTPRequestHandler):
        def do_POST(self):
            content = self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(0.2)  # Long enough for the others to arrive.
            answer = openai.handle(httpx.Request("POST", f"https://auth.openai.com{self.path}", content=content, headers={
                "Content-Type": self.headers["Content-Type"]}))
            self.send_response(answer.status_code)
            self.end_headers()
            self.wfile.write(answer.content)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tests = Path(__file__).parent
    script = tmp_path / "run.py"
    script.write_text(RUN.format(backend=str(tests.parent), tests=str(tests)), encoding="utf-8")

    def start(mode="lives"):
        return subprocess.Popen(
            [sys.executable, str(script), mode, str(server.server_port), str(tmp_path / "auth" / "chatgpt.bin")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "NO_PROXY": "*"},
        )

    yield start
    server.shutdown()
    server.server_close()


def output(process) -> str:
    out, error = process.communicate(timeout=50)
    assert process.returncode == 0, error
    return out.strip().splitlines()[-1]


async def test_processes_that_renew_at_the_same_time_do_not_sign_each_other_out(openai, runs, signed_in):
    age(signed_in)
    tokens = [await asyncio.to_thread(output, process) for process in [runs() for _ in range(3)]]
    assert openai.renewals == 1 and len(set(tokens)) == 1 and tokens[0] in openai.access_tokens


def age(account) -> None:
    """The access token is about to end, by the clock of any process."""
    with account._store.locked():
        record = account._store.read()
        record["tokens"]["expires_at"] = time.time() + 60
        account._store.write(record)


async def test_a_power_cut_right_after_a_renewal_keeps_the_new_tokens(openai, runs, signed_in):
    age(signed_in)
    process = runs("dies_after_storing")
    assert await asyncio.to_thread(process.wait, 50) == 7
    assert openai.renewals == 1
    assert await asyncio.to_thread(output, runs()) in openai.access_tokens
    assert openai.renewals == 1


async def test_a_power_cut_before_the_new_tokens_are_stored_leaves_a_whole_file(openai, runs, signed_in):
    age(signed_in)
    process = runs("dies_before_storing")
    assert await asyncio.to_thread(process.wait, 50) == 7
    # OpenAI has already taken the old one back. The next run finds the old record whole and learns that it is over.
    later = signed_in.next_run()
    with pytest.raises(SignInOver):
        await later.access_token(signed_in.current)
    assert (await later.status())["state"] == "sign_in_again"


async def test_a_sign_out_that_was_cut_short_is_finished_by_the_next_run(signed_in, openai):
    signed_in._leave()  # And the power goes before OpenAI hears of it.
    assert openai.refresh_tokens
    later = signed_in.next_run()
    later.restore()
    assert later.current is None and later.finish_leaving()
    assert openai.refresh_tokens == {}


# Requests


async def collect(stream) -> list[dict]:
    return [chunk async for chunk in stream]


async def test_every_kind_of_request_is_one_the_plan_accepts(signed_in, openai):
    plan, options = adapter(signed_in), {"api_key": signed_in.current, "model": "gpt-6.2-sol"}
    history = [
        {"role": "system", "content": "One."}, *ASK, {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [
            {"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
    ]
    await collect(plan.get_chat_stream(history, tools=[TOOL], tool_choice="none", reasoning_effort="low",
                                       max_output_tokens=512, **options))
    await collect(plan.get_chat_stream(ASK, isolated=True, max_output_tokens=512, **options))
    openai.answer = lambda body: [said('{"a"'), said(": 1}"), completed()]
    assert await plan.complete_json(ASK, **options) == {"a": 1}
    openai.answer = lambda body: [said("嗯。"), completed()]
    assert await plan.translate_to_zh("うん。", **options) == "嗯。"
    assert await plan.compress_history(ASK, **options) == "嗯。"
    openai.answer = lambda body: [said('{"items": {"1": "嗯。"}}'), completed()]
    assert await plan.translate_batch_to_zh([(1, "うん。", None)], **options) == {1: "嗯。"}
    assert len(openai.refused) == 6 and not any(openai.refused)
    assert openai.requests[2]["text"] == {"format": {"type": "json_object"}}


async def test_a_look_back_goes_there_and_returns(signed_in, openai):
    plan, options = adapter(signed_in), {"api_key": signed_in.current, "model": "gpt-6.2-sol", "tools": [TOOL]}
    openai.answer = lambda body: [*calls("recall_memory", '{"query": "tea"}'), completed()]
    chunks = await collect(plan.get_chat_stream(ASK, isolated=True, **options))
    called = [chunk["tool_calls"][0] for chunk in chunks if chunk["tool_calls"]]
    assert called[0]["function"]["name"] == "recall_memory"
    assert "".join(part["function"]["arguments"] for part in called) == '{"query": "tea"}'
    items = [item for chunk in chunks if chunk.get("replay") for item in chunk["replay"]["response_items"]]

    openai.answer = lambda body: [said("覚えてるわ。"), completed()]
    history = [*ASK, {"role": "assistant", "content": None, "response_items": items},
               {"role": "tool", "tool_call_id": "call_1", "content": "He likes tea."}]
    await collect(plan.get_chat_stream(history, isolated=True, **options))
    assert [item.get("type", "message") for item in openai.requests[1]["input"]] == [
        "message", "reasoning", "function_call", "function_call_output"]
    assert openai.requests[1]["input"][2]["namespace"] == "amadeus" and not any(openai.refused)


@pytest.mark.parametrize(("events", "reason"), [
    ([said("は"), failed(LIMIT)], "plan_limit"),
    ([failed("subscription_sharing_usage_unavailable")], "provider_down"),
    ([said("は"), {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}}], "length"),
    ([said("は")], "cut"),
])
async def test_an_answer_that_did_not_end_well_is_no_answer(signed_in, openai, events, reason):
    openai.answer = lambda body: events
    plan, options = adapter(signed_in), {"api_key": signed_in.current, "model": "gpt-6.2-sol"}
    for ask in (
        lambda: plan.translate_to_zh("はい。", **options),
        lambda: collect(plan.get_chat_stream(ASK, isolated=True, **options)),
    ):
        with pytest.raises((ProviderRequestError, ReplyCutOff)) as ended:
            await ask()
        assert ended.value.ending.reason == reason


@pytest.mark.parametrize(("status", "body", "reason"), [
    (429, {"error": {"code": LIMIT, "message": "limit"}}, "plan_limit"),
    (403, {"error": {"code": "subscription_sharing_user_not_eligible", "message": "no"}}, "plan_refused"),
    (403, {"detail": "Country, region, or territory not supported"}, "plan_refused"),
    (503, {"detail": "Direct routing is unavailable"}, "provider_down"),
    (400, {"error": {"code": "subscription_sharing_unsupported_capability", "message": "no", "param": "tools"}}, "provider_error"),
])
async def test_a_refusal_is_told_for_what_it_is_and_not_repeated(signed_in, openai, status, body, reason):
    openai.refusal = lambda _body: (status, body)
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).complete_json(ASK, api_key=signed_in.current, model="gpt-6.2-sol")
    assert refused.value.ending.reason == reason and len(openai.requests) == 1
    assert (await signed_in.status())["state"] == "connected"


@pytest.mark.parametrize(("status", "code", "told"), [
    (429, LIMIT, "plan_limit"), (403, "subscription_sharing_user_not_eligible", "plan_refused"),
    (401, "subscription_sharing_invalid_user", "sign_in_again"),
])
def test_the_connection_test_tells_what_the_plan_said(client, openai, status, code, told):
    sign_in(client)
    body = {"model_id": "gpt-6.2-sol"}
    assert client.post("/api/providers/chatgpt/chat-check", json=body).json()["ok"]
    openai.refusal = lambda _body: (status, {"error": {"code": code, "message": "no"}})
    response = client.post("/api/providers/chatgpt/chat-check", json=body)
    assert (response.status_code, response.json()["detail"]) == (status, {"code": told})
    assert len(openai.requests) == 2 and not any(openai.refused)


async def test_what_the_old_account_was_doing_stops_and_never_reaches_the_new_one(signed_in, openai):
    talking = asyncio.Event()

    async def endless(_body=None):
        yield said("は")
        talking.set()
        await asyncio.Event().wait()

    openai.answer = lambda body: endless()
    plan, old = adapter(signed_in), signed_in.current
    speaking = asyncio.create_task(collect(plan.get_chat_stream(ASK, isolated=True, api_key=old, model="gpt-6.2-sol")))
    await asyncio.wait_for(talking.wait(), 5)
    await signed_in.sign_out()
    with pytest.raises(ProviderRequestError) as stopped:
        await asyncio.wait_for(speaking, 5)
    assert stopped.value.ending.reason == "interrupted"

    openai.subject = "user-two"
    assert (await signed_in.connect(another=True))["state"] == "connected"
    before = len(openai.requests)
    with pytest.raises(ProviderRequestError) as refused:
        await plan.translate_to_zh("はい。", api_key=old, model="gpt-6.2-sol")
    assert refused.value.ending.reason == "interrupted" and len(openai.requests) == before
    with pytest.raises(AccountChanged):
        await signed_in.access_token(old)


# Where the tokens must not be


async def test_nothing_that_is_kept_shown_or_logged_repeats_a_token(signed_in, openai, clock, caplog, capsys, tmp_path):
    caplog.set_level(logging.DEBUG)
    openai.refusal = lambda _body: (400, {"error": {"message": f"bad {next(iter(openai.access_tokens))}"}})
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).complete_json(ASK, api_key=signed_in.current, model="gpt-6.2-sol")
    clock(3400)
    await signed_in.access_token(signed_in.current)
    await signed_in.sign_out()
    asked = openai.authorizations[0]
    private = [*openai.secrets, asked["state"], asked["nonce"], openai.email, openai.subject]
    shown = capsys.readouterr()
    for text in (
        str(refused.value), str(refused.value.ending), caplog.text, shown.out, shown.err, " ".join(p[1] for p in openai.pages),
        (tmp_path / "auth" / "chatgpt.bin").read_bytes().decode("latin-1"),
    ):
        assert not [secret for secret in private if secret in text]


async def test_what_the_plan_says_in_a_stream_is_shown_without_the_token(signed_in, openai):
    openai.answer = lambda body: [{"type": "response.failed", "response": {"error": {
        "code": "x", "message": f"bad {next(iter(openai.access_tokens))}"}}}]
    with pytest.raises(ProviderRequestError) as refused:
        await adapter(signed_in).complete_json(ASK, api_key=signed_in.current, model="gpt-6.2-sol")
    assert refused.value.ending.detail == "bad ***"


def test_the_support_archive_leaves_out_a_sign_out_that_is_not_confirmed_yet(client, openai, isolated_user_dirs, monkeypatch):
    sign_in(client)
    refresh, = openai.refresh_tokens
    logs = Path(isolated_user_dirs) / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "backend-stdout.log").write_text(f"seen {refresh} here", encoding="utf-8")
    made = []
    # Between two attempts to tell OpenAI.
    monkeypatch.setattr(accounts.oauth.time, "sleep", lambda _seconds: made.append(client.post("/api/diagnostics/bundle").json()["path"]))
    openai.down.add("auth.openai.com/api/accounts/oauth/revoke")
    call(client, "DELETE", "/api/providers/chatgpt/account")
    with zipfile.ZipFile(made[0]) as archive:
        contents = [archive.read(name) for name in archive.namelist()]
    assert any(b"seen " in content for content in contents)
    assert not any(refresh.encode() in content for content in contents)


def test_no_token_in_the_replies_backups_exports_and_support_archive(client, openai, isolated_user_dirs, monkeypatch):
    root = Path(isolated_user_dirs)
    monkeypatch.setattr(chatgpt_account, "_store", SealedFile(lambda: root / "auth" / "chatgpt.bin", lambda data: data, lambda data: data))
    sign_in(client)
    logs = root / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "backend-stdout.log").write_text(" ".join([*openai.secrets, openai.email]), encoding="utf-8")
    shown = json.dumps(client.get("/api/providers").json()) + json.dumps(account(client))
    assert client.post("/api/data/backups").status_code == 200
    bundle = client.post("/api/diagnostics/bundle")
    assert bundle.status_code == 200, bundle.text

    current = json.loads((root / "auth" / "chatgpt.bin").read_text())["tokens"]
    private = [current["access"], current["refresh"]]
    assert not [secret for secret in private if secret in shown]
    looked_at = 0
    for path in [*(root / "backups").rglob("*"), *(root / "diagnostics").glob("*.zip"), *root.glob("*.sqlite3*")]:
        if not path.is_file():
            continue
        looked_at += 1
        contents = [path.read_bytes()]
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                contents = [archive.read(name) for name in archive.namelist()]
            private = [*private, openai.email]
        assert not [secret for secret in private for content in contents if secret.encode() in content], path
        assert "chatgpt.bin" not in path.name
    assert looked_at > 2


@pytest.mark.skipif(sys.platform != "win32", reason="the encryption of Windows")
def test_windows_seals_the_file_for_this_user(tmp_path):
    store = SealedFile(lambda: tmp_path / "auth" / "chatgpt.bin")
    for value in ("x" * 9000, "second"):
        with store.locked():
            store.write({"secret": value})
            assert store.read() == {"secret": value}
        assert value.encode() not in (tmp_path / "auth" / "chatgpt.bin").read_bytes()
    assert sorted(path.name for path in (tmp_path / "auth").iterdir()) == ["chatgpt.bin", "chatgpt.lock"]


def test_the_test_key_is_a_working_key():
    modulus, private = signing_key(734)
    assert pow(pow(734, private, modulus), 65537, modulus) == 734
