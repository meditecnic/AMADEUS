"""What Amadeus and OpenAI say to each other when a person signs in with ChatGPT.

Written from https://developers.openai.com/siwc/token-sharing-open-source (read 2026-12-25). The addresses are fixed:
nothing that is received can send a token elsewhere. No error raised here carries a token, a code or an address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlencode

import httpx

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
KEYS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
CALLBACK_PATH = "/auth/callback"
APP_NAME = "Amadeus"
NEW_CLIENT = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
# How far the clock of this computer may be off before an ID token made just now looks too old or too new.
CLOCK_LEEWAY_SECONDS = 60
_CLIENT_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")
_SHA256_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
# After these the refresh token is of no use any more. Anything else may pass.
_REFRESH_IS_OVER = {
    "invalid_grant", "invalid_refresh_token", "token_expired",
    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused",
}


class SignInFailed(Exception):
    """`problem` is one of the contract's `chatgpt_account.problem`."""

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


class RefreshOver(Exception):
    """OpenAI ended this sign-in. `forget_client`: it does not know the registration either."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.forget_client = code == "invalid_client"


class RefreshDelayed(Exception):
    """No new token now; the refresh token may still be good. `refused`: OpenAI said no, in words nobody here knows."""

    def __init__(self, reason: str, *, refused: bool = False) -> None:
        super().__init__(reason)
        self.refused = refused


@dataclass(frozen=True, slots=True)
class Tokens:
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    scopes: tuple[str, ...]
    saved_at: float
    expires_at: float
    not_before: float | None  # `earliest_refresh_at`


@dataclass(frozen=True, slots=True)
class Identity:
    subject: str
    email: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Attempt:
    """One trip to the browser. Its secrets are made for it and die with it."""

    host_id: str
    port: int
    client_id: str | None  # None registers a new one
    ask_again: bool = False  # the person said no to the plan the last time
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(64), repr=False)

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"

    def url(self) -> str:
        challenge = _b64encode(hashlib.sha256(self.verifier.encode()).digest())
        return f"{AUTHORIZE_URL}?" + urlencode({
            "client_id": self.client_id or NEW_CLIENT,
            **({} if self.client_id else {"agent_name_hint": APP_NAME}),
            "ext_agent_host_id": self.host_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": self.state,
            "nonce": self.nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            **({"prompt": "consent"} if self.ask_again else {}),
        })

    def is_answered_by(self, answer: dict[str, str]) -> bool:
        return hmac.compare_digest(answer.get("state", "").encode(), self.state.encode())

    def grant(self, answer: dict[str, str]) -> tuple[str, str]:
        """The client and the code in an answer whose state was checked."""
        if answer.get("iss", ISSUER) != ISSUER:
            raise SignInFailed("rejected")
        if "error" in answer:
            raise SignInFailed("denied" if answer["error"] == "access_denied" else "rejected")
        client_id = answer.get("client_id") or self.client_id
        if (
            not answer.get("code") or client_id is None or client_id == NEW_CLIENT
            or not _CLIENT_ID.fullmatch(client_id) or self.client_id not in (None, client_id)
        ):
            raise SignInFailed("rejected")
        return client_id, answer["code"]


def http_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False)


def signing_keys(client: httpx.Client) -> list[dict]:
    try:
        response = client.get(KEYS_URL)
        keys = response.json()["keys"] if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        keys = None
    if not isinstance(keys, list):
        raise SignInFailed("unreachable")
    return [key for key in keys if isinstance(key, dict)]


def exchange(client: httpx.Client, attempt: Attempt, client_id: str, code: str) -> tuple[Tokens, str]:
    """The tokens for a code, and the ID token, which nobody has checked yet."""
    try:
        response = client.post(TOKEN_URL, data={
            "grant_type": "authorization_code", "client_id": client_id, "code": code,
            "code_verifier": attempt.verifier, "redirect_uri": attempt.redirect_uri, "resource": RESOURCE,
        })
    except httpx.HTTPError:
        raise SignInFailed("unreachable") from None
    if response.status_code >= 500:
        raise SignInFailed("unreachable")
    answer = _json(response)
    id_token = answer.get("id_token")
    if response.status_code != 200 or not isinstance(id_token, str):
        raise SignInFailed("rejected")
    try:
        return _tokens(answer, previous=None), id_token
    except ValueError:
        raise SignInFailed("rejected") from None


def refresh(client: httpx.Client, client_id: str, tokens: Tokens) -> Tokens:
    try:
        response = client.post(TOKEN_URL, data={
            "grant_type": "refresh_token", "client_id": client_id,
            "refresh_token": tokens.refresh, "resource": RESOURCE,
        })
    except httpx.HTTPError as exc:
        raise RefreshDelayed(type(exc).__name__) from None
    answer = _json(response)
    if response.status_code == 200:
        try:
            return _tokens(answer, previous=tokens)
        except ValueError:
            raise RefreshDelayed("unreadable answer") from None
    code = _error_code(answer)
    if 400 <= response.status_code < 500 and (code in _REFRESH_IS_OVER or code == "invalid_client"):
        raise RefreshOver(code)
    raise RefreshDelayed(f"status {response.status_code}", refused=response.status_code in (400, 401, 403))


def revoke(client: httpx.Client, client_id: str, refresh_token: str, *, waits: tuple[float, ...] = (1.0, 3.0)) -> bool:
    """Whether OpenAI confirmed that the sign-in is over."""
    for wait in (*waits, None):
        try:
            response = client.post(REVOKE_URL, data={
                "token": refresh_token, "token_type_hint": "refresh_token", "client_id": client_id,
            })
        except httpx.HTTPError:
            response = None
        if response is not None and response.status_code < 500:
            return response.status_code == 200
        if wait is not None:
            time.sleep(wait)
    return False


def verified_identity(id_token: str, keys: list[dict], *, client_id: str, nonce: str, access_token: str) -> Identity:
    """Who signed in, once the signature, issuer, audience, nonce, access token and age of the ID token are right."""
    of_access = _b64encode(hashlib.sha256(access_token.encode()).digest()[:16])
    try:
        signed, signature = id_token.rsplit(".", 1)
        header, claims = (json.loads(_b64decode(part)) for part in signed.split("."))
        known = [
            key for key in keys if key.get("kid") == header["kid"] and key.get("kty") == "RSA"
            and key.get("use", "sig") == "sig" and key.get("alg", "RS256") == "RS256"
        ]
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        right = (
            header["alg"] == "RS256" and "crit" not in header and isinstance(header["kid"], str) and header["kid"] != ""
            and any(_rs256(key, signed.encode(), _b64decode(signature)) for key in known)
            and claims["iss"] == ISSUER
            and client_id in audience
            and claims.get("azp", client_id if len(audience) == 1 else None) == client_id
            and isinstance(claims["nonce"], str) and hmac.compare_digest(claims["nonce"].encode(), nonce.encode())
            and isinstance(claims["sub"], str) and claims["sub"] != ""
            and claims.get("at_hash", of_access) == of_access
        )
        begins, ends = max(float(claims["iat"]), float(claims.get("nbf", 0))), float(claims["exp"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SignInFailed("rejected") from None
    if not right:
        raise SignInFailed("rejected")
    if not begins - CLOCK_LEEWAY_SECONDS <= time.time() < ends + CLOCK_LEEWAY_SECONDS:
        raise SignInFailed("clock")  # It was signed a moment ago.
    email = claims.get("email")
    return Identity(claims["sub"], email if isinstance(email, str) and email else None)


def _rs256(key: dict, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2): the padded digest is built whole and compared whole."""
    modulus, exponent = (int.from_bytes(_b64decode(key[name])) for name in ("n", "e"))
    size = (modulus.bit_length() + 7) // 8
    if modulus.bit_length() < 2048 or exponent != 65537 or len(signature) != size:
        return False
    number = int.from_bytes(signature)
    if number >= modulus:
        return False
    digest = _SHA256_INFO + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(pow(number, exponent, modulus).to_bytes(size), expected)


def _tokens(answer: dict, *, previous: Tokens | None) -> Tokens:
    now = time.time()
    access = answer.get("access_token")
    renewal = answer.get("refresh_token") or (previous.refresh if previous else "")
    if not isinstance(access, str) or not access or not isinstance(renewal, str):
        raise ValueError("no tokens")
    if str(answer.get("token_type") or "Bearer").lower() != "bearer":
        raise ValueError("another kind of token")
    lifetime = answer.get("expires_in")
    scope = answer.get("scope")
    return Tokens(
        access=access, refresh=renewal,
        scopes=tuple(scope.split()) if isinstance(scope, str) else (previous.scopes if previous else ()),
        saved_at=now,
        expires_at=now + (lifetime if isinstance(lifetime, (int, float)) and lifetime > 0 else 3600),
        not_before=_moment(answer.get("earliest_refresh_at")),
    )


def _moment(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def _json(response: httpx.Response) -> dict:
    try:
        answer = response.json()
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def _error_code(answer: dict) -> str:
    error = answer.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return code if isinstance(code, str) else ""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64decode(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
