"""Trial branch only, never for main: how many requests may be made on a person's ChatGPT plan, all together.

Every POST to api.openai.com that is not paid for with an API key of the person counts, whoever makes it: her words,
subtitles, memory, titles, a retry. It is written down
before it leaves, so neither a crash nor a failure takes it back. At the limit nothing leaves this computer; the caller
gets a 429 as from a service whose allowance is used up. Scripts, the installed copy and every library on this computer
share one count, which lies outside the data directory. A count that cannot be read stops everything.

    python trial/plan.py       what was sent so far, by purpose

AMADEUS_TRIAL_REQUESTS=15 lowers the limit for one run; nothing raises it. Clients that are not httpx are not seen.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import httpx
import portalocker

LIMIT = 200
HOST = "api.openai.com"
logger = logging.getLogger(__name__)


def book() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "amadeus-trial-openai-requests.json"


def limit() -> int:
    lowered = os.environ.get("AMADEUS_TRIAL_REQUESTS")
    return min(LIMIT, int(lowered)) if lowered else LIMIT


def _purpose() -> str:
    from app.services.model_usage import _context

    return _context.get()[3]


def take(count: int = 1) -> dict | None:
    """Write down one more request and return the count; None when the limit is reached. 0 only reads."""
    path = book()
    with portalocker.Lock(path.with_suffix(".lock"), "w", timeout=30):
        kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"sent": 0, "for": {}}
        if count and kept["sent"] + count > limit():
            return None
        if count:
            kept["sent"] += count
            kept["for"][_purpose()] = kept["for"].get(_purpose(), 0) + count
        if count or not path.exists():
            temporary = path.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(kept, file)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        return kept


def refusal(request: httpx.Request) -> httpx.Response | None:
    if request.url.host != HOST or request.method != "POST":
        return None
    if request.headers.get("authorization", "").startswith("Bearer sk-"):
        return None
    try:
        if take():
            return None
        why = f"This trial may send {limit()} requests on the plan, and they are used up."
    except Exception as exc:
        why = f"The count of this trial cannot be read ({type(exc).__name__}), so nothing is sent."
    logger.warning("trial request not sent: %s", why)
    return httpx.Response(429, json={"error": {"code": "trial_request_limit", "message": why}}, request=request)


def install() -> None:
    """On every httpx client of this process, made before or after."""
    send, asend = httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request
    if getattr(send, "trial_requests", False):
        return

    def counted(self, request):
        return refusal(request) or send(self, request)

    async def acounted(self, request):
        return refusal(request) or await asend(self, request)

    counted.trial_requests = True
    httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request = counted, acounted
    if os.environ.get("AMADEUS_TRIAL"):
        take(0)  # An installed copy shows by this file that it counts (packaging/windows/install_smoke.py).
