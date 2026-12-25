"""A limit on what an experiment may spend at DeepSeek.

    TRIAL_CAP=50 python trial/spend.py run <script.py or -m module> [args]   run it with the limit on
    python trial/spend.py                                                    what is spent so far

Every httpx request to api.deepseek.com is priced, whoever makes it: the backend, a script, an SDK. The most it could
cost is set aside before it leaves, and one that does not fit is refused. Without TRIAL_CAP (yuan) nothing goes out.
trial/ledger.json is the account: commit it, so that a new machine goes on counting where the last one stopped.
Clients that are not httpx (curl, requests) and child processes are not seen: do not reach DeepSeek through them.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import runpy
import sys
import time

import httpx

LEDGER = Path(os.environ.get("TRIAL_LEDGER") or Path(__file__).with_name("ledger.json"))
HOST = "api.deepseek.com"
YUAN = 7.25  # per US dollar, a little above the rate
# Peak US dollars per million tokens: fresh input, cached input, output. Half of it off peak. Checked 2026-12-25.
PRICES = {"deepseek-flash": (0.30, 0.006, 1.20), "deepseek-v4-pro": (1.32, 0.044, 3.96)}
OUTPUT_SET_ASIDE = 6000  # tokens, thinking included, when the request names no limit
refused: list[str] = []  # why requests of this process were not sent; the app itself only sees a failed one


class OverLimit(RuntimeError):
    """The request was not sent: it could go over TRIAL_CAP."""


def peak(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return now.weekday() < 5 and (1 <= now.hour < 4 or 6 <= now.hour < 10)


def cost(model: str, fresh: int, cached: int, output: int) -> float:
    prices = PRICES.get(model, max(PRICES.values()))
    dollars = (fresh * prices[0] + cached * prices[1] + output * prices[2]) / 1e6
    return dollars * YUAN * (1 if peak() else 0.5)


@contextlib.contextmanager
def account():
    """The ledger, locked for one change. Works between processes on Windows and Linux."""
    lock = LEDGER.with_suffix(".lock")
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
        data = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {"spent": 0.0, "calls": 0, "estimated": 0, "held": {}}
        yield data
        temporary = LEDGER.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
        temporary.replace(LEDGER)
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
        self.model = str(body.get("model") or "")
        self.input = len(request.content.decode("utf-8", "replace")) if self.model else 0
        limit = body.get("max_completion_tokens") or body.get("max_tokens") or OUTPUT_SET_ASIDE
        self.most = cost(self.model, self.input, 0, int(limit)) if self.model else 0.01
        self.id, self.tail, self.size, self.done = f"{os.getpid()}-{id(self)}", b"", 0, False
        cap = float(os.environ.get("TRIAL_CAP") or 0)
        with account() as data:
            now = time.time()
            for key in [key for key, row in data["held"].items() if now - row[1] > 1800]:
                data["spent"] += data["held"].pop(key)[0]  # Its process died: count the most it could have cost.
                data["estimated"] += 1
            held = sum(row[0] for row in data["held"].values())
            if data["spent"] + held + self.most > cap:
                refused.append(f"not sent: ¥{data['spent']:.2f} spent, ¥{held:.2f} set aside, limit ¥{cap:.2f} (TRIAL_CAP)")
                raise OverLimit(refused[-1])
            data["held"][self.id] = [self.most, now]

    def see(self, chunk: bytes) -> None:
        self.size += len(chunk)
        self.tail = (self.tail + chunk)[-20000:]

    def settle(self, status: int) -> None:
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
        if usage:
            cached = usage.get("prompt_cache_hit_tokens") or 0
            spent = cost(self.model, usage["prompt_tokens"] - cached, cached, usage["completion_tokens"])
        elif not self.model or status >= 400:
            spent = 0.0
        else:  # Broken off before the bill arrived: count what went out and what came back, as if nothing was cached.
            spent = min(self.most, cost(self.model, self.input, 0, self.size // 3))
        with account() as data:
            data["held"].pop(self.id, None)
            data["spent"] = round(data["spent"] + spent, 6)
            data["calls"] += 1
            data["estimated"] += usage is None and spent > 0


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
        if request.url.host != HOST:
            return send(self, request)
        request.read()
        request.headers["accept-encoding"] = "identity"
        meter = Meter(request)
        try:
            response = send(self, request)
        except BaseException:
            meter.settle(599)
            raise
        response.stream = Counted(response, meter)
        return response

    async def acounted(self, request):
        if request.url.host != HOST:
            return await asend(self, request)
        await request.aread()
        request.headers["accept-encoding"] = "identity"
        meter = Meter(request)
        try:
            response = await asend(self, request)
        except BaseException:
            meter.settle(599)
            raise
        response.stream = Counted(response, meter)
        return response

    counted.counted = True
    httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request = counted, acounted


def main() -> None:
    if sys.argv[1:2] != ["run"]:
        with account() as data:
            print(f"¥{data['spent']:.2f} in {data['calls']} requests, {data['estimated']} of them estimated")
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
