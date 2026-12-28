"""Process-local network isolation and an exact-endpoint, budgeted model client."""

import asyncio
from contextvars import ContextVar
from decimal import Decimal
import json
import os
import socket
import sys
import time

import httpx

from persona_eval_v2 import StopRun, USD_CNY, is_peak, request_cost_bound, thinking_payload, utc_now
from tracks import Completion

HOST = "api.deepseek.com"
ENDPOINT = f"https://{HOST}/chat/completions"
MODEL = "deepseek-flash"


_HOOK_INSTALLED = False
_ACTIVE_GUARD = None


def _dispatch_audit(event, args):
    guard = _ACTIVE_GUARD
    if guard is not None:
        guard.audit(event, args)


class NetworkGuard:
    """Install once in the CLI, after its asyncio loop is initialized."""

    def __init__(self, host=HOST):
        self.host = host
        self.blocked = []
        self._addresses = ContextVar("484_model_addresses", default=None)
        self._original_getaddrinfo = None

    def install(self):
        global _ACTIVE_GUARD, _HOOK_INSTALLED
        original = socket.getaddrinfo
        self._original_getaddrinfo = original

        def resolve(*args, **kwargs):
            result = original(*args, **kwargs)
            addresses = self._addresses.get()
            if addresses is not None:
                addresses.update(row[4][0] for row in result)
            return result

        if not _HOOK_INSTALLED:
            sys.addaudithook(_dispatch_audit)
            _HOOK_INSTALLED = True
        _ACTIVE_GUARD = self
        socket.getaddrinfo = resolve

    def uninstall(self):
        global _ACTIVE_GUARD
        if _ACTIVE_GUARD is self:
            _ACTIVE_GUARD = None
        if self._original_getaddrinfo is not None:
            socket.getaddrinfo = self._original_getaddrinfo
            self._original_getaddrinfo = None

    def audit(self, event, args):
        if event not in {
            "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
            "socket.connect", "socket.sendto", "socket.sendmsg", "subprocess.Popen", "os.system",
        }:
            return
        addresses = self._addresses.get()
        if addresses is not None:
            if event == "socket.getaddrinfo" and args[:2] == (self.host, 443):
                return
            if event == "socket.connect" and isinstance(args[1], tuple):
                if args[1][0] in addresses and args[1][1] == 443:
                    return
        self.blocked.append({"event": event})
        raise PermissionError("eval outbound operation blocked")

    def model_call(self, callback):
        token = self._addresses.set(set())
        try:
            return callback()
        finally:
            self._addresses.reset(token)


def reserve_bound(payload, price):
    """Conservatively bound request cost, including tool definitions when present."""
    if not payload.get("tools") and payload.get("tool_choice") is None:
        return request_cost_bound(payload, price)
    base = request_cost_bound(payload, price)
    rates = [price, *[price["schedule"][k] for k in ("peak", "off_peak")]] if price.get("schedule") else [price]
    input_rate = max(Decimal(str(row["input"])) for row in rates)
    extra = len(json.dumps(payload.get("tools") or [], ensure_ascii=False).encode("utf-8"))
    if payload.get("tool_choice") is not None:
        extra += len(json.dumps(payload["tool_choice"], ensure_ascii=False).encode("utf-8"))
    extra += 128
    fx = USD_CNY if price["currency"] == "USD" else Decimal(1)
    return base + (extra * input_rate * fx / Decimal(1_000_000))


class DeepSeek:
    def __init__(self, key, guard, price, cap, allow_peak, ledger, suite):
        self._key = key
        self.guard = guard
        self.price = price
        self.cap = cap
        self.allow_peak = allow_peak
        self.spent = Decimal(0)
        self.pending = Decimal(0)
        self.sent = 0
        self.priced = 0
        self.calls = []
        self.ledger = ledger
        self.suite = suite

    async def complete(
        self,
        messages,
        limit,
        visible,
        *,
        thinking="high",
        json_output=False,
        temperature=None,
        tools=None,
        tool_choice=None,
    ):
        return await asyncio.to_thread(
            self.guard.model_call,
            lambda: self._complete(messages, limit, visible, thinking, json_output, temperature, tools, tool_choice),
        )

    def _complete(self, messages, limit, visible, thinking, json_output, temperature, tools, tool_choice):
        if tools is None and thinking != "disabled" and any(message.get("tool_calls") for message in messages):
            # The app still names its tools after a search. DeepSeek refuses such a history without the reasoning field.
            from app.agent_tools import TRY_CONDITIONS_TOOL, WEB_FETCH_TOOL, WEB_SEARCH_TOOL
            from app.services.provider_wire import shape_chat_tools, with_reasoning_content

            messages = with_reasoning_content(messages)
            tools = shape_chat_tools([WEB_SEARCH_TOOL, WEB_FETCH_TOOL, TRY_CONDITIONS_TOOL], "deepseek")
            tool_choice = "none"
        if temperature is None:
            temperature = 0.1 if json_output else 0.75
        payload = thinking_payload({
            "model": MODEL, "messages": messages, "max_tokens": limit, "temperature": temperature,
            "stream": True, "stream_options": {"include_usage": True},
        }, thinking)
        if json_output:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        started_at = utc_now()
        peak = is_peak(started_at)
        if peak and not self.allow_peak:
            raise StopRun("peak: 已进入工作日峰价时段")
        reserve = reserve_bound(payload, self.price)
        if self.pending or self.spent + reserve > self.cap:
            raise StopRun("budget: 余额不足或上一请求用量未结算")
        self.pending = reserve
        self.sent += 1
        self.calls.append({"endpoint": ENDPOINT, "reserved_cny": str(reserve)})
        self.record_call("reserved")
        started = time.perf_counter()
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=90) as client:
                with client.stream("POST", ENDPOINT, json=payload,
                                   headers={"Authorization": "Bearer " + self._key}) as response:
                    response.raise_for_status()
                    text, ttft, usage, finish, tool_calls, reasoning = read_chat_stream(response.iter_lines(), visible, started)
        except httpx.HTTPStatusError as exc:
            raise StopRun(f"transport: 服务拒绝了请求（HTTP {exc.response.status_code}），保守预留费用后停止") from None
        except (httpx.HTTPError, ValueError, TypeError, PermissionError, AttributeError, KeyError):
            raise StopRun("transport: 请求未完成，保守预留费用后停止") from None
        tier = "peak" if peak or is_peak(utc_now()) else "off_peak"
        cost = price_usage(usage, self.price, tier, limit)
        self.spent += cost
        self.pending = Decimal(0)
        self.priced += 1
        self.calls[-1].update(usage=usage, tier=tier, charged_cny_estimate=str(cost), finish=finish)
        self.record_call("settled")
        if cost > reserve or self.spent > self.cap:
            raise StopRun("budget: 实际用量超过预留")
        valid_stops = {"stop", "tool_calls"} if tools else {"stop"}
        if finish in valid_stops:
            issue = None
        elif finish == "length":
            issue = "truncated"
        else:
            issue = "incomplete"
        return Completion(text, ttft, float(cost), issue, tool_calls, reasoning)

    def record_call(self, state):
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"suite": self.suite, "call": self.sent, "state": state, **self.calls[-1]}) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def report(self):
        return {
            "cap_cny": float(self.cap), "estimated_cny": float(self.spent),
            "unsettled_reserve_cny": float(self.pending), "requests_sent": self.sent,
            "requests_priced": self.priced, "calls": self.calls, "allowed_hosts": [HOST],
        }


def read_chat_stream(lines, visible, started, *, lenient=False):
    text, reasoning, ttft, usage, finish = "", "", None, None, None
    tool_calls_by_index = {}
    prefix = "data:" if lenient else "data: "
    for line in lines:
        if not line.startswith(prefix):
            continue
        payload = line[len(prefix):].lstrip(" ") if lenient else line[len(prefix):]
        if payload == "[DONE]":
            assembled = tuple(tool_calls_by_index[idx] for idx in sorted(tool_calls_by_index))
            return text, ttft, usage, finish, assembled, reasoning
        if lenient and not payload:
            continue
        packet = json.loads(payload)
        if not isinstance(packet, dict):
            raise ValueError("unexpected SSE packet type")
        if packet.get("error"):
            err = packet["error"]
            code = err.get("code") or err.get("type") if isinstance(err, dict) else None
            raise ValueError(f"stream error ({code})" if code else "stream error")
        usage = packet.get("usage") or usage
        for choice in packet.get("choices") or []:
            if not isinstance(choice, dict):
                raise TypeError("unexpected choice type")
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                raise TypeError("unexpected delta type")
            content = delta.get("content")
            if lenient and isinstance(content, list):
                content = "".join(
                    part.get("text", "") if isinstance(part, dict) else str(part)
                    for part in content
                )
            elif content is not None and not isinstance(content, str):
                raise TypeError("unexpected content type")
            text += content or ""
            reasoning += delta.get("reasoning_content") or ""
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                entry = tool_calls_by_index.setdefault(
                    idx,
                    {"index": idx, "id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc.get("id"):
                    entry["id"] = tc["id"]
                if tc.get("type"):
                    entry["type"] = tc["type"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    entry["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    entry["function"]["arguments"] += fn["arguments"]
            finish = choice.get("finish_reason") or finish
            if ttft is None and (visible(text) or tool_calls_by_index):
                ttft = (time.perf_counter() - started) * 1000
    raise ValueError("stream ended without DONE")


def read_stream(lines, visible, started):
    text, ttft, usage, finish, *_ = read_chat_stream(lines, visible, started, lenient=True)
    return text, ttft, usage, finish


def price_usage(usage, price, tier, limit):
    if not isinstance(usage, dict):
        raise StopRun("usage: 服务未返回用量")
    tokens = usage.get("prompt_tokens")
    output = usage.get("completion_tokens")
    cached = usage.get("prompt_cache_hit_tokens", 0)
    if (any(type(value) is not int or value < 0 for value in (tokens, output, cached))
            or cached > tokens or output > limit):
        raise StopRun("usage: 服务用量不符合预算计价合同")
    row = price["schedule"][tier]
    return (
        (tokens - cached) * Decimal(str(row["input"]))
        + cached * Decimal(str(row["cached_input"]))
        + output * Decimal(str(row["output"]))
    ) * USD_CNY / Decimal(1_000_000)
