"""A limit on what an experiment may spend at DeepSeek.

    python trial/spend.py run <script.py or -m module> [args]   run it with the limit on
    python trial/spend.py                                       what is spent so far, and the limit

The limit follows from trial/which; TRIAL_CAP (yuan) can lower it, never raise it. Every httpx request to
api.deepseek.com is priced, whoever makes it: the backend, a script, an SDK. The most it could cost is set aside before
it leaves. One that does not fit is refused; one that only has to wait for others to be billed waits. A request itself
is never changed: no shorter thinking, no shorter answer. A request that breaks off brings no bill and counts as the most
it could have cost. Before a large batch, or to interrupt her on purpose, name a generous max_tokens (16000, say): then
a stopped run costs the account little.
trial/ledger.json is the account: commit it, so that a new machine goes on counting where the last one stopped. Branches
and worktrees of one clone share a copy in .git, so a checkout cannot bring back an older count. Spend on one machine at
a time. Clients that are not httpx (curl, requests) and child processes are not seen: do not reach DeepSeek through them.

TRIAL_VIA=plan sends the same requests to DeepSeek V4.1 Flash on a Command Code plan (key: COMMANDCODE_API_KEY). They
take from the plan's monthly allowance, counted in US dollars in trial/ledger-plan.json with a limit of its own; TRIAL_PLAN_CAP
lowers it. When it is reached they are refused, never paid for at DeepSeek instead. Only plain talk with deepseek-flash goes
there: another model, DeepSeek's own search and anything else still goes to DeepSeek and into its account.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
import uuid

import httpx

HERE = Path(__file__).resolve().parent
LIMITS = {"her": 50.0, "table": 15.0, "live": 0.0, "chatgpt": 0.0, "whole": 5.0}  # yuan
HOST = "api.deepseek.com"
YUAN = 7.25  # per US dollar, a little above the rate
# Peak US dollars per million tokens: fresh input, cached input, output. Half of it off peak. Checked 2026-12-25.
PRICES = {"deepseek-flash": (0.30, 0.006, 1.20), "deepseek-v4-pro": (1.32, 0.044, 3.96)}
LOOKUPS = {"/v1/tools/search": 0.00075, "/v1/tools/fetch": 0.00075}  # US dollars each
# The plan: what takes the place of a DeepSeek model, its list price at peak, and the most of the allowance to use. Checked
# 2026-12-25. V4.1 Flash Fast is refused there: nobody serves it without keeping what is sent. Without that promise the plan
# would allow more; with it GOAT allows at least $20 a month, and the price can be higher than the list (their Usage page has it).
PLAN_URL = "https://api.commandcode.ai/provider/v1/chat/completions"
PLAN_MODELS = {"deepseek-flash": "deepseek/deepseek-v4.1-flash"}
PRICES["deepseek/deepseek-v4.1-flash"] = (0.30, 0.006, 1.20)
PLAN_LIMIT = 15.0  # US dollars
PLAN_HOST = httpx.URL(PLAN_URL).host
SESSION = str(uuid.uuid4())  # Command Code wants one per conversation; without it a request fails.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError, httpx.UnsupportedProtocol)
refused: list[str] = []  # why requests of this process were not sent; the app itself only sees a failed one


class OverLimit(RuntimeError):
    """The request was not sent: it could go over the limit, or nobody knows what it costs."""


def which() -> str:
    return (HERE / "which").read_text(encoding="utf-8").strip()


def limit(plan: bool = False) -> float:
    most = LIMITS.get(which(), 0.0)
    if plan:
        most = PLAN_LIMIT if most else 0.0
    lowered = os.environ.get("TRIAL_PLAN_CAP" if plan else "TRIAL_CAP")
    return min(most, float(lowered)) if lowered else most


def money(amount: float, plan: bool) -> str:
    return f"${amount:.2f} of the plan" if plan else f"¥{amount:.2f}"


def ledgers(plan: bool = False) -> list[Path]:
    """Where the account is kept: first the copy every branch of this clone shares, then the one to commit."""
    suffix = "-plan" if plan else ""
    if os.environ.get("TRIAL_LEDGER"):
        named = Path(os.environ["TRIAL_LEDGER"])
        return [named.with_name(named.stem + suffix + named.suffix)]
    git = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True)
    shared = [Path(git.stdout.strip()) / f"trial-ledger-{which()}{suffix}.json"] if git.returncode == 0 else []
    return [*shared, HERE / f"ledger{suffix}.json"]


def longest(body: dict) -> int:
    """The most tokens DeepSeek may write, thinking included. Its own limits when the request names none, 2026-12-25."""
    if body.get("max_tokens"):
        return int(body["max_tokens"])
    thinking, effort = (body.get("thinking") or {}).get("type"), body.get("reasoning_effort")
    if thinking == "disabled" or (thinking is None and effort == "none"):
        return 8 * 1024
    return (128 if effort == "max" else 64) * 1024


def peak(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return now.weekday() < 5 and (1 <= now.hour < 4 or 6 <= now.hour < 10)


def cost(model: str, fresh: int, cached: int, output: int, dear: bool = True) -> float:
    """In yuan; in US dollars for a model on the plan."""
    prices = PRICES.get(model, max(PRICES.values()))
    dollars = (fresh * prices[0] + cached * prices[1] + output * prices[2]) / 1e6
    return dollars * (1 if model in PLAN_MODELS.values() else YUAN) * (1 if dear else 0.5)


def on_plan(request: httpx.Request) -> httpx.Request:
    """The same request for the plan, or as it is when it cannot go there."""
    if os.environ.get("TRIAL_VIA") != "plan" or not request.url.path.endswith("/chat/completions"):
        return request
    with contextlib.suppress(ValueError):
        body = json.loads(request.content or b"{}")
        if body.get("model") not in PLAN_MODELS or any(tool.get("type") != "function" for tool in body.get("tools") or []):
            return request
        body["model"] = PLAN_MODELS[body["model"]]
        # Said in Command Code's words, as the product does it (backend/app/services/provider_adapters.py).
        thinking = (body.pop("thinking", None) or {}).get("type")
        effort = body.get("reasoning_effort") or "high"
        body["reasoning_effort"] = "off" if thinking == "disabled" or effort == "none" else effort
        return httpx.Request("POST", PLAN_URL, json=body, extensions=request.extensions, headers={
            "authorization": f"Bearer {os.environ.get('COMMANDCODE_API_KEY') or 'no-key'}", "accept": "text/event-stream",
            "user-agent": request.headers.get("user-agent", "trial"), "commandcode-session-id": SESSION, "x-cmd-zdr": "1"})
    return request


@contextlib.contextmanager
def account(plan: bool = False):
    """The ledger, locked for one change. Works between processes on Windows and Linux."""
    books = ledgers(plan)
    lock = books[0].with_suffix(".lock")
    for _ in range(2000):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > 30:
                    lock.unlink()  # left by a process that died
            time.sleep(0.01)
    else:
        raise RuntimeError(f"{lock} stays locked")
    try:
        kept = [json.loads(book.read_text(encoding="utf-8")) for book in books if book.exists()]
        data = max(kept, key=lambda book: book["spent"], default={"spent": 0.0, "unbilled": 0.0, "calls": 0, "held": {}})
        yield data
        for book in books:
            temporary = book.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
            temporary.replace(book)
    finally:
        lock.unlink(missing_ok=True)


class Meter:
    """One request: what is set aside for it, then what it did cost."""

    def __init__(self, request: httpx.Request):
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        path = request.url.path
        self.model = str(body.get("model") or "")
        self.plan = request.url.host == PLAN_HOST
        self.flat = LOOKUPS.get(path, 0.0) * YUAN
        if path.endswith("/chat/completions") and all(tool.get("type") == "function" for tool in body.get("tools") or []):
            self.input, self.output = len(request.content) + 2000, longest(body)  # A token is at least one byte.
            self.most = cost(self.model, self.input, 0, self.output)
        elif self.flat or request.method == "GET":
            self.input = self.output = 0
            self.most = self.flat
        else:
            self.refuse(f"no price is known for {request.method} {path} with these tools")
        self.dear = peak()
        self.id, self.tail, self.done = f"{os.getpid()}-{id(self)}", b"", False

    @staticmethod
    def refuse(why: str):
        refused.append(f"not sent: {why}")
        raise OverLimit(refused[-1])

    def hold(self) -> bool:
        """Set aside the most it could cost. False: it fits once others are billed."""
        cap = limit(self.plan)
        with account(self.plan) as data:
            now = time.time()
            for key in [key for key, row in data["held"].items() if now - row[1] > 1800]:
                gone = data["held"].pop(key)[0]  # Its process was killed.
                data.update(spent=data["spent"] + gone, unbilled=data.get("unbilled", 0) + gone)
            held = sum(row[0] for row in data["held"].values())
            if self.most and data["spent"] + self.most > cap:
                self.refuse(f"{money(data['spent'], self.plan)} spent, up to {money(self.most, self.plan)} more for this one, "
                            f"limit {money(cap, self.plan)} ({which()})")
            if data["spent"] + held + self.most > cap and self.most:
                return False
            data["held"][self.id] = [self.most, now]
        return True

    def see(self, chunk: bytes) -> None:
        self.tail = (self.tail + chunk)[-20000:]

    def settle(self, status: int, sent: bool = True) -> None:
        if self.done:
            return
        self.done = True
        usage = None
        for part in reversed(self.tail.split(b'"usage"')[1:]):
            with contextlib.suppress(ValueError):
                found = json.JSONDecoder().raw_decode(part.decode("utf-8", "ignore").lstrip(": \n"))[0]
                if isinstance(found, dict) and "prompt_tokens" in found:
                    usage = found
                    break
        dear = self.dear or peak()  # The price may change while she answers: count the dearer one.
        if usage:
            cached = usage.get("prompt_cache_hit_tokens") or (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            spent = cost(self.model, usage["prompt_tokens"] - cached, cached, usage["completion_tokens"], dear)
        elif not sent or status >= 400:
            spent = 0.0
        else:  # No bill came. DeepSeek may write on, and charge, after the connection is gone: count the most it could be.
            spent = self.flat or cost(self.model, self.input, 0, self.output, dear)
        with account(self.plan) as data:
            data["held"].pop(self.id, None)
            data["spent"] = round(data["spent"] + spent, 6)
            data["calls"] += 1
            if usage is None and not self.flat:
                data["unbilled"] = round(data.get("unbilled", 0) + spent, 6)


class Counted(httpx.AsyncByteStream, httpx.SyncByteStream):
    def __init__(self, response: httpx.Response, meter: Meter):
        self.stream, self.status, self.meter = response.stream, response.status_code, meter

    async def __aiter__(self):
        async for chunk in self.stream:
            self.meter.see(chunk)
            yield chunk

    def __iter__(self):
        for chunk in self.stream:
            self.meter.see(chunk)
            yield chunk

    async def aclose(self):
        try:
            await self.stream.aclose()
        finally:
            self.meter.settle(self.status)

    def close(self):
        try:
            self.stream.close()
        finally:
            self.meter.settle(self.status)


def install() -> None:
    """Put the limit on every httpx client of this process, made before or after."""
    send, asend = httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request
    if getattr(send, "counted", False):
        return

    def counted(self, request):
        if request.url.host not in (HOST, PLAN_HOST):
            return send(self, request)
        request.read()
        request = on_plan(request)
        request.headers["accept-encoding"] = "identity"
        meter = Meter(request)
        while not meter.hold():
            time.sleep(0.3)
        try:
            response = send(self, request)
        except BaseException as exc:
            meter.settle(0, sent=not isinstance(exc, NOT_SENT))
            raise
        response.stream = Counted(response, meter)
        return response

    async def acounted(self, request):
        if request.url.host not in (HOST, PLAN_HOST):
            return await asend(self, request)
        await request.aread()
        request = on_plan(request)
        request.headers["accept-encoding"] = "identity"
        meter = Meter(request)
        while not meter.hold():
            await asyncio.sleep(0.3)
        try:
            response = await asend(self, request)
        except BaseException as exc:
            meter.settle(0, sent=not isinstance(exc, NOT_SENT))
            raise
        response.stream = Counted(response, meter)
        return response

    counted.counted = True
    httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request = counted, acounted


def main() -> None:
    if sys.argv[1:2] != ["run"]:
        for plan in (False, True):
            with account(plan) as data:
                if plan and not data["calls"]:
                    continue
                print(f"{money(data['spent'], plan)} of {money(limit(plan), plan)} ({which()}) in {data['calls']} requests; "
                      f"{money(data.get('unbilled', 0), plan)} of it is the most that requests without a bill can have cost")
        return
    install()
    target, module = sys.argv[2], sys.argv[2] == "-m"
    sys.argv = sys.argv[3:] if module else sys.argv[2:]
    sys.path.insert(0, os.getcwd() if module else str(Path(target).resolve().parent))
    if module:
        runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
    else:
        runpy.run_path(target, run_name="__main__")


if __name__ == "__main__":
    main()
