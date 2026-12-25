"""OpenAI as the ChatGPT sign-in and plan requests see it, offline: it refuses whatever its documentation refuses.

Rules: https://developers.openai.com/siwc/token-sharing-open-source, read 2026-12-25. The real service may be laxer.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import random
import threading
import time
import webbrowser
from collections import Counter
from functools import lru_cache
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx

ALLOWED = {"model", "input", "instructions", "tools", "tool_choice", "reasoning", "text", "store", "stream", "include",
           "parallel_tool_calls", "prompt_cache_key"}
ITEMS = {"message", "function_call", "function_call_output", "reasoning", "additional_tools"}
SCOPES = "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke"
LIMIT = "subscription_sharing_usage_limit_exceeded"


def violations(body: dict) -> list[str]:
    found = [f"{key} must be {want}" for key, want in (("store", False), ("stream", True)) if body.get(key) is not want]
    found += [f"unsupported {key}" for key in body if key not in ALLOWED]
    if not isinstance(body.get("input"), list):
        return [*found, "input must be an array"]
    for item in body["input"]:
        kind = item.get("type", "message")
        if kind not in ITEMS:
            found.append(f"unsupported item {kind}")
        elif kind == "message" and item.get("role") not in {"user", "assistant", "developer"}:
            found.append(f"unsupported role {item.get('role')}")
        elif kind == "reasoning" and not item.get("encrypted_content"):
            found.append("reasoning without encrypted_content")
    return found + [f"unsupported tool {tool['type']}" for tool in body.get("tools") or [] if tool["type"] != "namespace"]


def said(text: str) -> dict:
    return {"type": "response.output_text.delta", "delta": text}


def completed(**usage) -> dict:
    usage = usage or {"input_tokens": 9000, "output_tokens": 60, "input_tokens_details": {"cached_tokens": 0}}
    return {"type": "response.completed", "response": {"status": "completed", "usage": usage}}


def failed(code: str) -> dict:
    return {"type": "response.failed", "response": {"status": "failed", "error": {"code": code, "message": "no"}}}


def calls(name: str, arguments: str, *, number: int = 1) -> list[dict]:
    call = {"type": "function_call", "id": f"fc_{number}", "call_id": f"call_{number}", "namespace": "amadeus",
            "name": name, "arguments": arguments}
    thought = {"type": "reasoning", "id": f"rs_{number}", "summary": [], "encrypted_content": "sealed"}
    return [
        {"type": "response.output_item.done", "output_index": 0, "item": thought},
        {"type": "response.output_item.added", "output_index": 1, "item": {**call, "arguments": ""}},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "item_id": call["id"], "delta": arguments},
        {"type": "response.output_item.done", "output_index": 1, "item": call},
    ]


class _Stream(httpx.AsyncByteStream):
    def __init__(self, events):
        self._events = events

    async def __aiter__(self):
        if hasattr(self._events, "__aiter__"):
            async for event in self._events:
                yield f"data: {json.dumps(event)}\n\n".encode()
        else:
            for event in self._events:
                yield f"data: {json.dumps(event)}\n\n".encode()


@lru_cache(maxsize=2)
def signing_key(seed: int) -> tuple[int, int]:
    """Modulus and private exponent of a throwaway RSA key."""
    source = random.Random(seed)

    def prime() -> int:
        while True:
            number = source.getrandbits(1024) | (3 << 1022) | 1
            if all(number % small for small in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31)) and pow(2, number - 1, number) == 1 \
                    and number % 65537 != 1:
                return number

    p, q = prime(), prime()
    return p * q, pow(65537, -1, (p - 1) * (q - 1))


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign(claims: dict, *, key: int = 734, header: dict | None = None) -> str:
    modulus, private = signing_key(key)
    head = {"alg": "RS256", "kid": "key-1", "typ": "JWT", **(header or {})}
    message = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message.encode()).digest()
    padded = b"\x00\x01" + b"\xff" * (256 - len(digest) - 3) + b"\x00" + digest
    return f"{message}.{_b64(pow(int.from_bytes(padded), private, modulus).to_bytes(256))}"


class OpenAI:
    """Install it, sign in, ask. `person` is what the one in front of the browser does."""

    def __init__(self, person: str = "agrees") -> None:
        self.person = person  # agrees, refuses, identity_only, walks_away, no_browser
        self.subject, self.email = "user-one", "one@example.invalid"
        self.models = [("gpt-6.2-sol", "Sol", "list"), ("gpt-hidden", "Hidden", "hide"), ("gpt-6-luna", "Luna", "list")]
        self.lifetime, self.earliest_refresh_at = 3600, None
        self.down: set[str] = set()  # paths that answer 503
        self.id_token = lambda claims: sign(claims)
        self.key: dict = {}  # changes what the key set says of the signing key
        self.scopes = SCOPES  # what a renewal still grants
        self.callback = lambda answer: answer
        self.answer = lambda body: [said("はい。"), completed()]
        self.refusal = lambda body: None  # (status, body) before a stream opens
        self.clients: dict[str, str] = {}
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, dict] = {}
        self.spent: set[str] = set()
        self.access_tokens: dict[str, float] = {}
        self.secrets: set[str] = set()
        self.authorizations: list[dict[str, str]] = []
        self.pages: list[tuple[int, str]] = []
        self.requests: list[dict] = []
        self.refused: list[list[str]] = []
        self.seen: Counter[str] = Counter()
        self._lock = threading.RLock()

    def install(self, monkeypatch) -> OpenAI:
        guarded = httpx.HTTPTransport.handle_request
        aguarded = httpx.AsyncHTTPTransport.handle_async_request

        def send(transport, request):
            if not request.url.host.endswith("openai.com"):
                return guarded(transport, request)
            request.read()
            return self.handle(request)

        async def asend(transport, request):
            if not request.url.host.endswith("openai.com"):
                return await aguarded(transport, request)
            await request.aread()
            return self.handle(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", asend)
        monkeypatch.setattr(webbrowser, "open", self.browser)
        return self

    def _secret(self, kind: str) -> str:
        value = f"{kind}-{len(self.secrets)}-{base64.b32encode(random.randbytes(15)).decode().lower()}"
        self.secrets.add(value)
        return value

    # The browser

    def browser(self, url: str, *_args) -> bool:
        address = urlsplit(url)
        assert f"{address.scheme}://{address.netloc}{address.path}" == "https://auth.openai.com/api/accounts/authorize"
        pairs = parse_qsl(address.query, strict_parsing=True)
        asked = dict(pairs)
        assert len(asked) == len(pairs)
        self.authorizations.append(asked)
        if self.person == "no_browser":
            return False
        if self.person != "walks_away":
            threading.Thread(target=lambda: self.pages.append(self.visit(asked)), daemon=True).start()
        return True

    def answer_for(self, asked: dict[str, str]) -> dict[str, str]:
        assert asked["response_type"] == "code" and asked["code_challenge_method"] == "S256"
        assert asked["resource"] == "https://api.openai.com/v1" and asked["ext_agent_host_id"].startswith("urn:uuid:")
        assert set(asked["scope"].split()) == set(SCOPES.split())
        if self.person == "refuses":
            return {"error": "access_denied", "state": asked["state"]}
        new = asked["client_id"] == "dynamic_agent_client"
        assert new == ("agent_name_hint" in asked)
        client_id = f"oaiapp_{len(self.clients) + 1}" if new else asked["client_id"]
        if new:
            self.clients[client_id] = self.subject
        code = self._secret("code")
        self.codes[code] = {**asked, "client_id": client_id}
        return {"code": code, "scope": SCOPES, "state": asked["state"], **({"client_id": client_id} if new else {})}

    def visit(self, asked: dict[str, str], *, answer: dict | None = None) -> tuple[int, str]:
        address = urlsplit(asked["redirect_uri"])
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=30)
        try:
            query = urlencode(self.callback(self.answer_for(asked)) if answer is None else answer)
            connection.request("GET", f"{address.path}?{query}")
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    # The servers

    def handle(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            path = f"{request.url.host}{request.url.path}"
            self.seen[f"{request.method} {path}"] += 1
            if path in self.down:
                return httpx.Response(503, text="<html>down</html>")
            if path == "auth.openai.com/.well-known/jwks.json":
                modulus, _ = signing_key(734)
                return httpx.Response(200, json={"keys": [
                    {"kty": "RSA", "kid": "key-1", "alg": "RS256", "use": "sig", "n": _b64(modulus.to_bytes(256)), "e": "AQAB", **self.key},
                ]})
            if path == "auth.openai.com/api/accounts/oauth/token":
                return self.token(_form(request))
            if path == "auth.openai.com/api/accounts/oauth/revoke":
                form = _form(request)
                assert form["token_type_hint"] == "refresh_token" and form["client_id"].startswith("oaiapp_")
                self.refresh_tokens.pop(form["token"], None)
                return httpx.Response(200)
            assert request.url.host == "api.openai.com"
            token = request.headers["authorization"].removeprefix("Bearer ")
            if self.access_tokens.get(token, 0) <= time.time():
                return httpx.Response(401, json={"detail": "Unauthorized"})
            if (request.method, request.url.path) == ("GET", "/v1/models"):
                return httpx.Response(200, json={"models": [
                    {"slug": slug, "display_name": name, "visibility": visibility} for slug, name, visibility in self.models
                ]})
            assert (request.method, request.url.path) == ("POST", "/v1/responses")
            return self.respond(json.loads(request.content))

    def token(self, form: dict[str, str]) -> httpx.Response:
        assert form["resource"] == "https://api.openai.com/v1" and form["client_id"] != "dynamic_agent_client"
        if form["grant_type"] == "authorization_code":
            asked = self.codes.pop(form["code"], None)
            challenge = _b64(hashlib.sha256(form["code_verifier"].encode()).digest())
            if asked is None or asked["code_challenge"] != challenge or asked["client_id"] != form["client_id"] \
                    or asked["redirect_uri"] != form["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            scope = "email openid profile" if self.person == "identity_only" else SCOPES
            now = int(time.time())
            claims = {"iss": "https://auth.openai.com", "aud": form["client_id"], "sub": self.subject, "email": self.email,
                      "nonce": asked["nonce"], "iat": now, "exp": now + 3600}
            return self._grant(form["client_id"], scope, claims)
        assert form["grant_type"] == "refresh_token"
        if form["refresh_token"] in self.spent:
            return httpx.Response(400, json={"error": {"code": "refresh_token_reused", "message": "used"}})
        family = self.refresh_tokens.pop(form["refresh_token"], None)
        if family is None or family["client_id"] != form["client_id"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.spent.add(form["refresh_token"])
        return self._grant(form["client_id"], self.scopes)

    def _grant(self, client_id: str, scope: str, claims: dict | None = None) -> httpx.Response:
        access, refresh = self._secret("access"), self._secret("refresh")
        at_hash = _b64(hashlib.sha256(access.encode()).digest()[:16])
        self.access_tokens[access] = time.time() + self.lifetime
        self.refresh_tokens[refresh] = {"client_id": client_id, "scope": scope}
        return httpx.Response(200, json={
            "access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": self.lifetime,
            "scope": scope,
            **({} if claims is None else {"id_token": self.id_token({**claims, "at_hash": at_hash})}),
            **({} if self.earliest_refresh_at is None else {"earliest_refresh_at": self.earliest_refresh_at}),
        })

    def respond(self, body: dict) -> httpx.Response:
        self.requests.append(body)
        wrong = violations(body)
        self.refused.append(wrong)
        if wrong:
            return httpx.Response(400, json={"error": {
                "code": "subscription_sharing_unsupported_capability", "message": wrong[0], "param": wrong[0].split()[-1],
            }})
        refusal = self.refusal(body)
        if refusal is not None:
            return httpx.Response(refusal[0], json=refusal[1])
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream(self.answer(body)))

    def forget_access_tokens(self) -> None:
        self.access_tokens.clear()

    @property
    def renewals(self) -> int:
        return len(self.spent)


def _form(request: httpx.Request) -> dict[str, str]:
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    return {name: values[0] for name, values in parse_qs(request.content.decode(), strict_parsing=True).items()}
