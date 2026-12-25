"""The provider `chatgpt`: OpenAI's public Responses API, paid by the ChatGPT plan of the person who signed in.

It takes what a request for an API key contains and leaves out what that route turns down
(https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations, read 2026-12-25). It never falls back
to a key, another provider or a request without tools.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx

from app.services.chatgpt_account import PROVIDER_ID, AccountChanged, ChatGPTAccount, SignInOver
from app.services.chatgpt_oauth import RESOURCE, RefreshDelayed
from app.services.model_headers import model_headers
from app.services.model_response import visible_model_text
from app.services.model_usage import in_background
from app.services.provider_adapters import (
    OpenAIResponsesAdapter,
    ProviderRequestError,
    _adapter_client,
    iter_provider_lines,
)
from app.services.reply_ending import MissingKeyError, ReplyEnding

_NOT_ON_THE_PLAN = {
    "background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation", "multi_agent",
    "previous_response_id", "prompt", "prompt_cache_retention", "safety_identifier", "service_tier", "temperature",
    "top_logprobs", "top_p", "truncation", "user",
}
_REASONS = {
    "subscription_sharing_usage_limit_exceeded": "plan_limit",
    "subscription_sharing_user_not_eligible": "plan_refused",
    "subscription_sharing_route_not_supported": "plan_refused",
    "chatpass_v2_scope_not_authorized": "plan_refused",
    "chatpass_v2_invalid_authorization_context": "plan_refused",
    "subscription_sharing_invalid_user": "sign_in_again",
    "subscription_sharing_usage_unavailable": "provider_down",
    "subscription_sharing_user_unavailable": "provider_down",
}


# What ends by itself is asked about again after a while; anything else waits until the person's own request goes well.
_PASSING = {"unreachable", "provider_down", "rate_limited", "timeout"}
_WAITS = _PASSING | {"plan_limit", "plan_refused", "sign_in_again"}
REST_SECONDS = 300


class PlanRequestError(ProviderRequestError):
    """She keeps her tools: a refusal of them is told, never answered with a request without them."""

    may_drop_tools = False

    def __init__(self, status_code: int, body: str = "", key: str | None = None, *, reason: str | None = None) -> None:
        super().__init__(PROVIDER_ID, status_code, body, key)
        self.code = _code(body)
        reason = reason or _REASONS.get(self.code)
        if reason is None and status_code == 401:
            reason = "sign_in_again"
        elif reason is None and status_code == 403 and not self.code:
            reason = "plan_refused"  # Turned away before the Responses API: the region, or a policy.
        if reason is not None:
            self.ending = ReplyEnding(reason, self.ending.detail)
        self.waits = self.ending.reason in _WAITS


def _code(body: str) -> str:
    try:
        answer = json.loads(body)
    except ValueError:
        return ""
    error = answer.get("error", answer) if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else ""


@dataclass(frozen=True, slots=True)
class _Rest:
    """The plan said no: until `ends`, work in the background is answered here and sends nothing."""

    connection: str
    reason: str
    status: int
    ends: float


class ChatGPTPlanAdapter(OpenAIResponsesAdapter):
    """`api_key` is the connection id of a sign-in, never a token."""

    provider_id = PROVIDER_ID
    base_url = RESOURCE
    model = ""

    def __init__(self, *, account: ChatGPTAccount, **options) -> None:
        super().__init__(**options)
        self._account = account
        self.listed: tuple[str, ...] = ()
        self._resting: _Rest | None = None

    async def _token(self, connection: str | None, *, rejected: str | None = None) -> str:
        if not connection:
            raise MissingKeyError("not signed in to ChatGPT")
        try:
            return await self._account.access_token(connection, rejected=rejected)
        except SignInOver:
            raise PlanRequestError(401, reason="sign_in_again") from None
        except AccountChanged:
            raise _of_another_account() from None
        except (RefreshDelayed, OSError):
            raise PlanRequestError(503, reason="provider_down") from None

    async def _send(self, client: httpx.AsyncClient, connection: str | None, method: str, path: str, **options):
        """The answer to a request that carries the token of this moment, renewed once if it is turned down."""
        turned_down, refusal = None, None
        while True:
            token = await self._token(connection, rejected=turned_down)
            if refusal is not None and token == turned_down:
                raise refusal
            request = client.build_request(
                method, f"{self.base_url}{path}",
                headers={**model_headers(), "Authorization": f"Bearer {token}"}, **options,
            )
            try:
                async with self._account.reading(connection):
                    response = await client.send(request, stream=True)
            except AccountChanged:
                raise _of_another_account() from None
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError):
                raise PlanRequestError(503, reason="unreachable") from None
            if response.status_code == 200:
                return response
            try:
                await response.aread()
            finally:
                await response.aclose()
            refusal = PlanRequestError(response.status_code, response.text, token)
            of_the_plan = refusal.code.startswith(("subscription_sharing_", "chatpass_"))
            if response.status_code != 401 or of_the_plan or turned_down is not None:
                raise refusal
            turned_down = token

    @asynccontextmanager
    async def _open(self, payload: dict[str, Any], api_key: str | None):
        async with _adapter_client(self) as (client, options):
            response = await self._send(client, api_key, "POST", "/responses", json=_for_the_plan(payload), **options)
            try:
                yield response
            finally:
                await response.aclose()

    def _refused(self, response: httpx.Response, body: str, api_key: str | None) -> ProviderRequestError:
        return PlanRequestError(response.status_code, body, response.request.headers["Authorization"].removeprefix("Bearer "))

    async def _lines(self, response: httpx.Response, api_key: str | None) -> AsyncIterator[str]:
        lines = iter_provider_lines(response)
        while True:
            try:
                async with self._account.reading(api_key):
                    line = await anext(lines, None)
            except AccountChanged:
                raise _of_another_account() from None
            if line is None:
                return
            yield line

    async def _reply(self, payload: dict[str, Any], api_key: str | None, *, whole: bool):
        rest = self._resting
        if rest is not None and rest.connection == api_key and time.monotonic() < rest.ends and in_background():
            raise PlanRequestError(rest.status, reason=rest.reason)
        # Only `response.completed` says that a request on the plan went well.
        try:
            async with aclosing(super()._reply(payload, api_key, whole=True)) as chunks:
                async for chunk in chunks:
                    yield chunk
        except PlanRequestError as refusal:
            if refusal.waits and api_key:
                ends = time.monotonic() + REST_SECONDS if refusal.ending.reason in _PASSING else math.inf
                self._resting = _Rest(api_key, refusal.ending.reason, refusal.status_code, ends)
            raise
        self._resting = None

    async def _complete_text(
        self, messages: list[dict], *, api_key: str | None, model: str | None, json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> str:
        """The route only streams, so the whole answer is read before any of it counts."""
        payload = self._text_request(messages, model=model, json_mode=json_mode, reasoning_effort=reasoning_effort)
        async with aclosing(self._reply(payload, api_key, whole=True)) as chunks:
            return visible_model_text("".join([chunk["content"] async for chunk in chunks if chunk["content"]]))

    async def list_models(self, api_key: str | None = None) -> list[str | dict[str, Any]]:
        async with _adapter_client(self, 20.0) as (client, options):
            response = await self._send(client, api_key, "GET", "/models", **options)
            try:
                await response.aread()
                rows = response.json().get("models", [])
            finally:
                await response.aclose()
        models: list[str | dict[str, Any]] = [
            {"id": row["slug"], "display_name": row.get("display_name")} for row in rows
            if isinstance(row, dict) and row.get("visibility") == "list" and isinstance(row.get("slug"), str)
        ]
        if self._resting is not None and self._resting.reason == "sign_in_again":
            self._resting = None
        self.listed = tuple(row["id"] for row in models if isinstance(row, dict))
        return models


def _of_another_account() -> PlanRequestError:
    return PlanRequestError(409, reason="interrupted")


def _for_the_plan(payload: dict[str, Any]) -> dict[str, Any]:
    body = {name: value for name, value in payload.items() if name not in _NOT_ON_THE_PLAN and value not in ("", None)}
    if body.get("tools"):
        body["tools"] = [{
            "type": "namespace", "name": "amadeus", "description": "What can be done on this computer.",
            "tools": body["tools"],
        }]
    return {**body, "store": False, "stream": True}
