"""Async cancellable streaming clients, multi-host network guard, and ledger helpers for [610]."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any, Awaitable, Callable

import httpx

import compatible
from persona_eval_v2 import StopRun, USD_CNY, is_peak, request_cost_bound, thinking_payload, utc_now
from pilot610_prompts import GEMINI_COMMANDCODE_MODEL, GEMINI_INPUT_USD, GEMINI_OUTPUT_USD
from transport import ENDPOINT as DEEPSEEK_ENDPOINT, HOST as DEEPSEEK_HOST, MODEL as DEEPSEEK_MODEL, NetworkGuard, price_usage

_QUOTA_ERR_RE = re.compile(r"quota|limit|exceeded|insufficient|credit|balance|budget", re.IGNORECASE)


@dataclass(frozen=True)
class StreamOutcome:
    text: str
    ttft_ms: float | None
    t_start_ms: float
    t_first_token_ms: float | None
    t_end_ms: float
    cost_cny: float
    usage: dict[str, Any] | None
    usage_estimated: bool = False
    cancelled: bool = False
    issue: str | None = None
    finish: str | None = None
    provider: str = ""
    model: str = ""
    reasoning_effort: str | None = None

    def to_call_record(self, role: str) -> dict[str, Any]:
        return {
            "role": role,
            "provider": self.provider,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "t_start_ms": round(self.t_start_ms, 3),
            "t_first_token_ms": round(self.t_first_token_ms, 3) if self.t_first_token_ms is not None else None,
            "t_end_ms": round(self.t_end_ms, 3),
            "ttft_ms": round(self.ttft_ms, 3) if self.ttft_ms is not None else None,
            "cost_cny": self.cost_cny,
            "usage": self.usage,
            "usage_estimated": self.usage_estimated,
            "cancelled": self.cancelled,
            "issue": self.issue,
            "finish": self.finish,
        }


class MultiHostNetworkGuard(NetworkGuard):
    """Allow port-443 access only to an explicit set of model hosts during guarded calls."""

    def __init__(self, hosts: tuple[str, ...]) -> None:
        clean = tuple(dict.fromkeys(h for h in hosts if h))
        super().__init__(clean[0] if clean else DEEPSEEK_HOST)
        self.allowed_hosts = frozenset(clean)
        self._active = True
        self._orig_getaddrinfo = None
        self._state_lock = threading.Lock()
        self._in_flight = 0
        self._allowed_ips: set[str] = set()

    def install(self) -> None:
        self._orig_getaddrinfo = socket.getaddrinfo
        self._active = True

        def resolve(*args, **kwargs):
            result = self._orig_getaddrinfo(*args, **kwargs)
            with self._state_lock:
                if self._in_flight > 0:
                    self._allowed_ips.update(row[4][0] for row in result)
            addresses = self._addresses.get()
            if addresses is not None:
                addresses.update(row[4][0] for row in result)
            return result

        import sys

        sys.addaudithook(self.audit)
        socket.getaddrinfo = resolve

    def enter_model_call(self) -> None:
        with self._state_lock:
            self._in_flight += 1

    def exit_model_call(self) -> None:
        with self._state_lock:
            self._in_flight = max(0, self._in_flight - 1)

    def deactivate(self) -> None:
        self._active = False
        if self._orig_getaddrinfo is not None:
            socket.getaddrinfo = self._orig_getaddrinfo
            self._orig_getaddrinfo = None

    def audit(self, event: str, args: Any) -> None:
        if not self._active:
            return
        if event not in {
            "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
            "socket.connect", "socket.sendto", "socket.sendmsg", "subprocess.Popen", "os.system",
        }:
            return
        addresses = self._addresses.get()
        with self._state_lock:
            in_call = self._in_flight > 0 or addresses is not None
            allowed_ips = set(self._allowed_ips)
        if addresses is not None:
            allowed_ips.update(addresses)
        if in_call:
            if event == "socket.getaddrinfo" and len(args) >= 2:
                raw_host, raw_port = args[0], args[1]
                host = raw_host.decode("ascii", errors="ignore") if isinstance(raw_host, (bytes, bytearray)) else raw_host
                if host in self.allowed_hosts and raw_port in (443, "443", b"443"):
                    return
            if event == "socket.connect" and isinstance(args[1], tuple):
                if args[1][0] in allowed_ips and args[1][1] == 443:
                    return
        self.blocked.append({"event": event})
        raise PermissionError("eval outbound operation blocked")


def _estimate_aborted_usage(messages: list[dict[str, str]], emitted_text: str, elapsed_s: float, max_tokens: int) -> dict[str, int]:
    """Calibrated conservative token estimate when a live stream is aborted before final SSE usage."""
    prompt_bytes = len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))
    prompt_tokens = max(1, (prompt_bytes + 3) // 4 + 16 * len(messages))
    emitted_bytes = len(emitted_text.encode("utf-8"))
    emitted_est = (emitted_bytes + 2) // 3
    pre_emit_est = min(256, int(max(0.0, elapsed_s - 0.3) * 15))
    output_est = max(emitted_est, pre_emit_est)
    completion_tokens = min(max_tokens, max(1, output_est))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def pilot610_ledger_total(path: Path) -> Decimal:
    """Sum settled, aborted, and unsettled reserved charges from a [610] usage ledger."""
    total = Decimal(0)
    pending: dict[int, Decimal] = {}
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line, parse_float=Decimal)
            if not isinstance(row, dict) or type(row.get("call")) is not int:
                raise ValueError("账本行格式无效")
            call_id = row["call"]
            state = row.get("state")
            if state == "reserved":
                if call_id in pending:
                    raise ValueError("重复预留同一调用")
                pending[call_id] = _dec_field(row, "reserved_cny")
            elif state == "settled":
                if call_id not in pending:
                    raise ValueError("结算缺少前置预留")
                pending.pop(call_id)
                total += _dec_field(row, "charged_cny_estimate")
            elif state == "aborted":
                if call_id not in pending:
                    raise ValueError("中止缺少前置预留")
                pending.pop(call_id)
                total += _dec_field(row, "aborted_cost_estimate_cny")
            elif state in {"failed", "usage_rejected"}:
                if call_id not in pending:
                    raise ValueError("失败缺少前置预留")
            else:
                raise ValueError(f"未知账本状态: {state}")
    return total + sum(pending.values(), Decimal(0))


def _dec_field(row: dict[str, Any], key: str) -> Decimal:
    try:
        val = Decimal(str(row[key]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ValueError(f"账本字段 {key} 缺失或无效") from None
    if not val.is_finite() or val < 0:
        raise ValueError(f"账本字段 {key} 为负或非有限数")
    return val


def pilot610_prior_usage(root: Path) -> Decimal:
    """Sum prior cumulative usage under a host root, rejecting linked paths."""
    if not root.exists():
        return Decimal(0)
    total = Decimal(0)
    for directory, files in compatible.ledger_directories(root):
        if "usage.jsonl" not in files:
            continue
        ledger = directory / "usage.jsonl"
        if compatible.linked(ledger) or not ledger.resolve().is_relative_to(root):
            raise ValueError("账本路径非法")
        total += pilot610_ledger_total(ledger)
    return total


class _BaseLiveStreamClient:
    """Shared reservation, fsynced ledger, and cancellable SSE streaming engine."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        endpoint: str,
        key: str,
        guard: MultiHostNetworkGuard,
        price: dict[str, Any],
        cap_cny: Decimal,
        ledger: Path,
        suite: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.endpoint = endpoint
        self._key = key
        self.guard = guard
        self.price = price
        self.cap = cap_cny
        self.ledger = ledger
        self.suite = suite
        self._transport = transport
        self._lock = asyncio.Lock()
        self.spent = Decimal(0)
        self.active_reserved: dict[int, Decimal] = {}
        self.failed_retained = Decimal(0)
        self.sent = 0
        self.settled_count = 0
        self.aborted_count = 0
        self.calls: list[dict[str, Any]] = []

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        thinking: str,
        json_output: bool,
        temperature: float | None,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        raise NotImplementedError

    def _check_window(self) -> bool:
        return False

    def _price_finished(self, usage: dict[str, Any], tier: str, max_tokens: int) -> Decimal:
        raise NotImplementedError

    def _price_aborted(self, est_usage: dict[str, int], tier: str) -> Decimal:
        raise NotImplementedError

    def _write_ledger(self, row: dict[str, Any]) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    async def stream(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        *,
        thinking: str = "high",
        json_output: bool = False,
        temperature: float | None = None,
        cancel_event: asyncio.Event | None = None,
        on_delta: Callable[[str], Awaitable[bool | None] | bool | None] | None = None,
        turn_t0: float | None = None,
    ) -> StreamOutcome:
        clock0 = turn_t0 if turn_t0 is not None else time.perf_counter()
        peak = self._check_window()
        payload, headers = self._build_payload(messages, max_tokens, thinking, json_output, temperature)
        reserve = request_cost_bound(payload, self.price)

        async with self._lock:
            outstanding = self.spent + self.failed_retained + sum(self.active_reserved.values(), Decimal(0))
            if outstanding + reserve > self.cap:
                raise StopRun(f"budget: {self.provider} 余额不足（上限 ¥{self.cap}）")
            self.sent += 1
            call_id = self.sent
            self.active_reserved[call_id] = reserve
            meta = {
                "suite": self.suite,
                "call": call_id,
                "provider": self.provider,
                "model": self.model,
                "endpoint": self.endpoint,
                "reasoning_effort": payload.get("reasoning_effort"),
                "reserved_cny": str(reserve),
            }
            self.calls.append(meta)
            self._write_ledger({"state": "reserved", **meta})

        t_start = time.perf_counter()
        t_start_ms = (t_start - clock0) * 1000
        text = ""
        t_first_ms: float | None = None
        ttft_ms: float | None = None
        usage: dict[str, Any] | None = None
        finish: str | None = None
        cancelled = False
        token = self.guard._addresses.set(set())
        self.guard.enter_model_call()

        async def _consume_http() -> None:
            nonlocal text, t_first_ms, ttft_ms, usage, finish, cancelled
            backoffs = (0.5, 1.5)
            for attempt in range(len(backoffs) + 1):
                blocked_before = len(self.guard.blocked)
                received_any = False
                try:
                    async with httpx.AsyncClient(
                        transport=self._transport,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=90.0,
                    ) as client:
                        async with client.stream("POST", self.endpoint, json=payload, headers=headers) as response:
                            if response.status_code >= 400:
                                raw_err = (await response.aread())[:2048].decode("utf-8", errors="replace")
                                detail = f"HTTP {response.status_code}"
                                if response.status_code == 422 and "cmd_zdr_no_providers" in raw_err:
                                    detail = "HTTP 422 (cmd_zdr_no_providers)"
                                elif response.status_code in {402, 403, 429} or _QUOTA_ERR_RE.search(raw_err):
                                    detail = f"HTTP {response.status_code} (quota_or_rate_limit)"
                                async with self._lock:
                                    self.active_reserved.pop(call_id, None)
                                    self.failed_retained += reserve
                                    meta["error"] = detail
                                    self._write_ledger({"state": "failed", **meta})
                                raise StopRun(f"transport: {self.provider} {detail}; reservation retained")

                            async for raw_line in response.aiter_lines():
                                received_any = True
                                if cancel_event is not None and cancel_event.is_set():
                                    cancelled = True
                                    break
                                if not raw_line.startswith("data:"):
                                    continue
                                data_str = raw_line[5:].lstrip(" ")
                                if not data_str:
                                    continue
                                if data_str == "[DONE]":
                                    break
                                packet = json.loads(data_str)
                                if not isinstance(packet, dict):
                                    raise ValueError("unexpected SSE packet type")
                                if packet.get("error"):
                                    err = packet["error"]
                                    code = err.get("code") or err.get("type") if isinstance(err, dict) else "stream_error"
                                    raise ValueError(f"stream error ({code})")
                                usage = packet.get("usage") or usage
                                for choice in packet.get("choices") or []:
                                    if not isinstance(choice, dict):
                                        raise TypeError("unexpected choice type")
                                    delta = choice.get("delta") or {}
                                    if not isinstance(delta, dict):
                                        raise TypeError("unexpected delta type")
                                    content = delta.get("content")
                                    if isinstance(content, list):
                                        content = "".join(
                                            part.get("text", "") if isinstance(part, dict) else str(part)
                                            for part in content
                                        )
                                    elif content is not None and not isinstance(content, str):
                                        raise TypeError("unexpected content type")
                                    if content:
                                        text += content
                                        now = time.perf_counter()
                                        if t_first_ms is None:
                                            t_first_ms = (now - clock0) * 1000
                                            ttft_ms = (now - t_start) * 1000
                                        if on_delta is not None:
                                            keep = on_delta(content)
                                            if asyncio.iscoroutine(keep):
                                                keep = await keep
                                            if keep is False:
                                                cancelled = True
                                                break
                                    finish = choice.get("finish_reason") or finish
                                if cancelled:
                                    break
                    return
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                    if (
                        received_any
                        or attempt >= len(backoffs)
                        or len(self.guard.blocked) > blocked_before
                        or (cancel_event is not None and cancel_event.is_set())
                    ):
                        raise
                    await asyncio.sleep(backoffs[attempt])

        try:
            if cancel_event is None:
                await _consume_http()
            elif cancel_event.is_set():
                cancelled = True
            else:
                http_task = asyncio.create_task(_consume_http())
                watch_task = asyncio.create_task(cancel_event.wait())
                done, _ = await asyncio.wait({http_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
                if watch_task in done and http_task not in done:
                    cancelled = True
                    http_task.cancel()
                    await asyncio.gather(http_task, return_exceptions=True)
                else:
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)
                    await http_task
        except asyncio.CancelledError:
            cancelled = True
        except StopRun:
            raise
        except (httpx.HTTPError, ValueError, TypeError, PermissionError, AttributeError, KeyError) as exc:
            detail = compatible._describe_error(exc, self._key)
            async with self._lock:
                self.active_reserved.pop(call_id, None)
                self.failed_retained += reserve
                meta["error"] = detail
                self._write_ledger({"state": "failed", **meta})
            raise StopRun(f"transport: {self.provider} {detail}; reservation retained") from None
        finally:
            self.guard.exit_model_call()
            self.guard._addresses.reset(token)

        t_end = time.perf_counter()
        t_end_ms = (t_end - clock0) * 1000
        tier = "peak" if peak or is_peak(utc_now()) else "off_peak"

        if cancelled:
            est_usage = usage if isinstance(usage, dict) else _estimate_aborted_usage(
                messages, text, t_end - t_start, max_tokens
            )
            est_cost = min(reserve, self._price_aborted(est_usage, tier))
            async with self._lock:
                self.active_reserved.pop(call_id, None)
                self.spent += est_cost
                self.aborted_count += 1
                meta.update(
                    usage=est_usage,
                    usage_estimated=not isinstance(usage, dict),
                    aborted_cost_estimate_cny=str(est_cost),
                    finish="cancelled",
                )
                self._write_ledger({"state": "aborted", **meta})
            return StreamOutcome(
                text=text,
                ttft_ms=ttft_ms,
                t_start_ms=t_start_ms,
                t_first_token_ms=t_first_ms,
                t_end_ms=t_end_ms,
                cost_cny=float(est_cost),
                usage=est_usage,
                usage_estimated=not isinstance(usage, dict),
                cancelled=True,
                issue="cancelled",
                finish="cancelled",
                provider=self.provider,
                model=self.model,
                reasoning_effort=payload.get("reasoning_effort"),
            )

        if self._key and self._key in text:
            raise StopRun("transport: unsafe response withheld")
        if not isinstance(usage, dict):
            async with self._lock:
                self.active_reserved.pop(call_id, None)
                self.failed_retained += reserve
                meta["error"] = "usage_missing"
                self._write_ledger({"state": "failed", **meta})
            raise StopRun(f"usage: {self.provider} 未返回用量，保守保留预留后停止")

        cost = self._price_finished(usage, tier, max_tokens)
        async with self._lock:
            self.active_reserved.pop(call_id, None)
            self.spent += cost
            self.settled_count += 1
            meta.update(
                usage=compatible.numeric_usage(usage, self._key),
                tier=tier,
                charged_cny_estimate=str(cost),
                finish=finish or "incomplete",
            )
            self._write_ledger({"state": "settled", **meta})
            if cost > reserve or self.spent + self.failed_retained > self.cap:
                raise StopRun(f"budget: {self.provider} 实际用量超过预留或上限")

        issue = None if finish == "stop" else ("truncated" if finish == "length" else "incomplete")
        return StreamOutcome(
            text=text,
            ttft_ms=ttft_ms,
            t_start_ms=t_start_ms,
            t_first_token_ms=t_first_ms,
            t_end_ms=t_end_ms,
            cost_cny=float(cost),
            usage=compatible.numeric_usage(usage, self._key),
            usage_estimated=False,
            cancelled=False,
            issue=issue,
            finish=finish,
            provider=self.provider,
            model=self.model,
            reasoning_effort=payload.get("reasoning_effort"),
        )

    def report(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "cap_cny": float(self.cap),
            "estimated_cny": float(self.spent),
            "retained_failed_reserve_cny": float(self.failed_retained),
            "unsettled_reserve_cny": float(sum(self.active_reserved.values(), Decimal(0))),
            "requests_sent": self.sent,
            "requests_settled": self.settled_count,
            "requests_aborted": self.aborted_count,
        }


class LiveDeepSeekStreamClient(_BaseLiveStreamClient):
    """Direct DeepSeek streaming client enforcing off-peak window and cumulative CNY cap."""

    def __init__(
        self,
        *,
        key: str,
        guard: MultiHostNetworkGuard,
        price: dict[str, Any],
        cap_cny: Decimal,
        ledger: Path,
        suite: str = "pilot610",
        allow_peak: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.allow_peak = allow_peak
        super().__init__(
            provider="deepseek",
            model=DEEPSEEK_MODEL,
            endpoint=DEEPSEEK_ENDPOINT,
            key=key,
            guard=guard,
            price=price,
            cap_cny=cap_cny,
            ledger=ledger,
            suite=suite,
            transport=transport,
        )

    def _check_window(self) -> bool:
        peak = is_peak(utc_now())
        if peak and not self.allow_peak:
            raise StopRun("peak: 已进入工作日峰价时段，按靶场规矩停机")
        return peak

    def _build_payload(self, messages, max_tokens, thinking, json_output, temperature):
        temp = temperature if temperature is not None else (0.1 if json_output else 0.75)
        payload = thinking_payload(
            {
                "model": self.model,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                "max_tokens": max_tokens,
                "temperature": temp,
                "stream": True,
                "stream_options": {"include_usage": True},
            },
            thinking,
        )
        if json_output:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": "Bearer " + self._key}
        return payload, headers

    def _price_finished(self, usage, tier, max_tokens):
        return price_usage(usage, self.price, tier, max_tokens)

    def _price_aborted(self, est_usage, tier):
        row = self.price["schedule"][tier]
        return (
            Decimal(est_usage["prompt_tokens"]) * Decimal(str(row["input"]))
            + Decimal(est_usage["completion_tokens"]) * Decimal(str(row["output"]))
        ) * USD_CNY / Decimal(1_000_000)


class LiveCommandCodeStreamClient(_BaseLiveStreamClient):
    """Command Code streaming client with mandatory x-cmd-zdr: 1 and list-price hard cap."""

    def __init__(
        self,
        *,
        key: str,
        guard: MultiHostNetworkGuard,
        cap_cny: Decimal,
        ledger: Path,
        model: str = GEMINI_COMMANDCODE_MODEL,
        input_usd: Decimal = Decimal(GEMINI_INPUT_USD),
        output_usd: Decimal = Decimal(GEMINI_OUTPUT_USD),
        suite: str = "pilot610",
        send_effort: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.profile = compatible.Profile(
            provider="commandcode",
            base=compatible.COMMAND,
            model=model,
            env="COMMANDCODE_API_KEY",
            input_rate=input_usd,
            output_rate=output_usd,
            effort=send_effort,
        )
        price = {"currency": "USD", "input": input_usd, "output": output_usd}
        super().__init__(
            provider="commandcode",
            model=model,
            endpoint=self.profile.endpoint,
            key=key,
            guard=guard,
            price=price,
            cap_cny=cap_cny,
            ledger=ledger,
            suite=suite,
            transport=transport,
        )

    def _build_payload(self, messages, max_tokens, thinking, json_output, temperature):
        payload = compatible.payload_for(self.profile, messages, max_tokens, thinking, json_output, temperature)
        headers = {
            "Authorization": "Bearer " + self._key,
            "x-cmd-zdr": "1",
        }
        return payload, headers

    def _price_finished(self, usage, tier, max_tokens):
        ins, outs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if any(type(n) is not int or n < 0 for n in (ins, outs)) or outs > max_tokens:
            raise StopRun("usage: Command Code 返回用量不一致")
        return (ins * self.profile.input_rate + outs * self.profile.output_rate) * USD_CNY / Decimal(1_000_000)

    def _price_aborted(self, est_usage, tier):
        return (
            Decimal(est_usage["prompt_tokens"]) * self.profile.input_rate
            + Decimal(est_usage["completion_tokens"]) * self.profile.output_rate
        ) * USD_CNY / Decimal(1_000_000)


@dataclass(frozen=True)
class ScriptedReply:
    chunks: tuple[str, ...]
    initial_delay_s: float = 0.0
    chunk_delay_s: float = 0.0
    cost_cny: float = 0.01
    aborted_cost_cny: float | None = None
    finish: str = "stop"
    issue: str | None = None
    prompt_tokens: int = 500
    completion_tokens: int = 80


class FakeStreamingClient:
    """Deterministic offline mock streaming client supporting mid-stream cancellation and timing."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        handler: Callable[[list[dict[str, str]], dict[str, Any]], ScriptedReply],
    ) -> None:
        self.provider = provider
        self.model = model
        self.endpoint = f"mock://{provider}/{model}"
        self._handler = handler
        self.calls: list[dict[str, Any]] = []
        self.spent = Decimal(0)

    async def stream(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        *,
        thinking: str = "high",
        json_output: bool = False,
        temperature: float | None = None,
        cancel_event: asyncio.Event | None = None,
        on_delta: Callable[[str], Awaitable[bool | None] | bool | None] | None = None,
        turn_t0: float | None = None,
    ) -> StreamOutcome:
        clock0 = turn_t0 if turn_t0 is not None else time.perf_counter()
        t_start = time.perf_counter()
        t_start_ms = (t_start - clock0) * 1000
        spec = self._handler(
            messages,
            {"max_tokens": max_tokens, "thinking": thinking, "json_output": json_output, "temperature": temperature},
        )
        self.calls.append({"messages": messages, "thinking": thinking, "json_output": json_output, "max_tokens": max_tokens})

        text = ""
        t_first_ms: float | None = None
        ttft_ms: float | None = None
        cancelled = False

        async def _sleep_cancellable(seconds: float) -> bool:
            if seconds < 0:
                return cancel_event is not None and cancel_event.is_set()
            if seconds == 0:
                if cancel_event is not None and cancel_event.is_set():
                    return True
                await asyncio.sleep(0)
                return cancel_event is not None and cancel_event.is_set()
            if cancel_event is None:
                await asyncio.sleep(seconds)
                return False
            if cancel_event.is_set():
                return True
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=seconds)
                return True
            except TimeoutError:
                return cancel_event.is_set()

        try:
            if await _sleep_cancellable(spec.initial_delay_s):
                cancelled = True
            else:
                for chunk in spec.chunks:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    text += chunk
                    now = time.perf_counter()
                    if t_first_ms is None and chunk:
                        t_first_ms = (now - clock0) * 1000
                        ttft_ms = (now - t_start) * 1000
                    if on_delta is not None:
                        keep = on_delta(chunk)
                        if asyncio.iscoroutine(keep):
                            keep = await keep
                        if keep is False:
                            cancelled = True
                            break
                    if await _sleep_cancellable(spec.chunk_delay_s):
                        cancelled = True
                        break
        except asyncio.CancelledError:
            cancelled = True

        t_end = time.perf_counter()
        t_end_ms = (t_end - clock0) * 1000

        if cancelled:
            cost = spec.aborted_cost_cny if spec.aborted_cost_cny is not None else round(spec.cost_cny * 0.35, 6)
            self.spent += Decimal(str(cost))
            return StreamOutcome(
                text=text,
                ttft_ms=ttft_ms,
                t_start_ms=t_start_ms,
                t_first_token_ms=t_first_ms,
                t_end_ms=t_end_ms,
                cost_cny=cost,
                usage={"prompt_tokens": spec.prompt_tokens, "completion_tokens": max(1, len(text))},
                usage_estimated=True,
                cancelled=True,
                issue="cancelled",
                finish="cancelled",
                provider=self.provider,
                model=self.model,
                reasoning_effort=thinking,
            )

        self.spent += Decimal(str(spec.cost_cny))
        return StreamOutcome(
            text=text,
            ttft_ms=ttft_ms,
            t_start_ms=t_start_ms,
            t_first_token_ms=t_first_ms,
            t_end_ms=t_end_ms,
            cost_cny=spec.cost_cny,
            usage={
                "prompt_tokens": spec.prompt_tokens,
                "completion_tokens": spec.completion_tokens,
                "total_tokens": spec.prompt_tokens + spec.completion_tokens,
            },
            usage_estimated=False,
            cancelled=False,
            issue=spec.issue,
            finish=spec.finish,
            provider=self.provider,
            model=self.model,
            reasoning_effort=thinking,
        )

    def report(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "estimated_cny": float(self.spent),
            "requests_sent": len(self.calls),
        }
