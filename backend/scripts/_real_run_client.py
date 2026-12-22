"""Budgeted, isolated model client shared by the real-run probes; fake by default, paid HTTP behind a gate."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import socket
import threading
import sys
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit
import urllib.request

import httpx

SCRIPT = Path(__file__).resolve()
BACKEND = SCRIPT.parents[1]
sys.path.insert(0, str(SCRIPT.parent))
sys.path.insert(0, str(BACKEND))
import _real_run_common as isolation  # noqa: E402
from _real_run_common import (  # noqa: E402
    BUILTIN_DEEPSEEK_BASE_URL,
    CURRENCY_CAP_CNY,
    PEAK_CACHE_HIT_CNY_PER_MILLION,
    PEAK_INPUT_CNY_PER_MILLION,
    PEAK_OUTPUT_CNY_PER_MILLION,
    official_deepseek_base_url,
)


class Refused(RuntimeError):
    """Safe error code; never include upstream text or credentials."""


class BudgetExceeded(Refused):
    pass


class AccountingUncertain(Refused):
    """Stop the whole run because provider expenditure cannot be bounded safely."""


class TransportFailed(Refused):
    """Both transport attempts failed; the retained reserves bound expenditure."""


def error_fields(exc: Exception) -> dict:
    detail = str(redact(str(exc)))
    detail = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", detail)
    detail = re.sub(r"Bearer\s+[^\s\"'<>]+", "Bearer [REDACTED]", detail, flags=re.I)
    return {"error_type": str(exc.response.status_code) if isinstance(exc, httpx.HTTPStatusError)
            else type(exc).__name__, "error_detail": detail[:300]}


def network_error(exc: Exception) -> bool:
    return isinstance(exc, httpx.TransportError) or (
        isinstance(exc, httpx.HTTPStatusError) and
        (exc.response.status_code == 429 or 500 <= exc.response.status_code <= 599))


def last_request_error(records: list[dict]) -> dict:
    return next(({key: row[key] for key in ("error_type", "error_detail")}
                 for row in reversed(records) if "error_type" in row), {})


async def request_with_retry(budget, payload, execution_id, records, path, record, send):
    for transport_attempt in (1, 2):
        index = budget.reserve(payload, execution_id, kind=record.get("kind", "memory"),
                               attempt=record.get("attempt", 1), phase=record.get("phase", "memory"))
        row = {**record, "transport_attempt": transport_attempt, "budget_index": index,
               "reserve_cny": budget.state["attempts"][index]["reserve_cny"]}
        records.append(row)
        write_json(path, records)
        try:
            return await send(row), index, row
        except Exception as exc:
            row.update(error_fields(exc))
            if not network_error(exc):
                raise
            # Keep the full reserve charged, including connection failures and
            # HTTP rejections. This annotation only permits the next execution.
            budget.state["attempts"][index]["network_error"] = True
            write_json(budget.path, budget.state)
            if transport_attempt == 2:
                raise TransportFailed("network_retries_exhausted") from None
        finally:
            charge = budget.state["attempts"][index]
            row.update(settled_cny=charge["charge_cny"] if charge["status"] == "settled" else "0",
                       retained_reserve_cny=charge["charge_cny"] if charge["status"] == "reserved" else "0")
            write_json(path, records)
        await asyncio.sleep(5)


@contextmanager
def fake_network_guard():
    """Deny all network; only socketpair's synchronous local setup may connect."""
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    socketpair = socket.socketpair
    local = threading.local()
    loopback = ("127.0.0.1", "::1", b"127.0.0.1", b"::1")

    def check_address(address):
        if not (getattr(local, "socketpair", False) and isinstance(address, tuple)
                and address and address[0] in loopback):
            raise Refused("network_forbidden_in_fake")

    def offline_connect(sock, address):
        check_address(address)
        return connect(sock, address)

    def offline_connect_ex(sock, address):
        check_address(address)
        return connect_ex(sock, address)

    def local_socketpair(*args, **kwargs):
        previous = getattr(local, "socketpair", False)
        local.socketpair = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            local.socketpair = previous

    def forbidden(*_args, **_kwargs):
        raise Refused("network_forbidden_in_fake")

    async def async_forbidden(*_args, **_kwargs):
        raise Refused("network_forbidden_in_fake")

    from asyncio.selector_events import BaseSelectorEventLoop

    with ExitStack() as stack:
        for owner, name, replacement in [
            (socket.socket, "connect", offline_connect),
            (socket.socket, "connect_ex", offline_connect_ex),
            (socket.socket, "sendto", forbidden),
            (socket, "socketpair", local_socketpair),
            (socket, "getaddrinfo", forbidden),
            (BaseSelectorEventLoop, "sock_connect", async_forbidden),
            (BaseSelectorEventLoop, "sock_sendto", async_forbidden),
            (asyncio.BaseEventLoop, "create_datagram_endpoint", async_forbidden),
            (httpx.HTTPTransport, "handle_request", forbidden),
            (httpx.AsyncHTTPTransport, "handle_async_request", async_forbidden),
            (urllib.request, "urlopen", forbidden),
        ]:
            stack.enter_context(patch.object(owner, name, replacement))
        if hasattr(socket.socket, "sendmsg"):
            stack.enter_context(patch.object(socket.socket, "sendmsg", forbidden))
        if sys.platform == "win32":
            from asyncio.proactor_events import BaseProactorEventLoop
            from asyncio.windows_events import IocpProactor
            stack.enter_context(patch.object(BaseProactorEventLoop, "sock_connect", async_forbidden))
            stack.enter_context(patch.object(BaseProactorEventLoop, "sock_sendto", async_forbidden))
            stack.enter_context(patch.object(IocpProactor, "connect", forbidden))
            stack.enter_context(patch.object(IocpProactor, "sendto", forbidden))
        yield


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def redact(value: Any) -> Any:
    # Also remove a provider accidentally echoing the credential into its body.
    secrets = [os.environ[name] for name in isolation.PROVIDER_ENV_KEYS
               if "KEY" in name and os.environ.get(name)]

    def clean(item):
        if isinstance(item, str):
            for secret in secrets:
                # response_sse and tool arguments may contain JSON-escaped text.
                for ensure_ascii in (True, False):
                    item = item.replace(json.dumps(secret, ensure_ascii=ensure_ascii)[1:-1], "[REDACTED]")
                item = item.replace(secret, "[REDACTED]")
            return item
        if isinstance(item, dict):
            return {clean(key): clean(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(child) for child in item]
        return item

    return clean(value)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(redact(value), handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def canonical_base_url(base_url: str) -> str:
    try:
        parts = urlsplit(base_url)
        if not official_deepseek_base_url(base_url):
            raise ValueError
        normalized = urlunsplit((parts.scheme.lower(), (parts.hostname or "").lower(),
                                 parts.path.rstrip("/"), parts.query, parts.fragment))
    except ValueError:
        raise Refused("unofficial_base_url") from None
    if normalized != BUILTIN_DEEPSEEK_BASE_URL:
        raise Refused("unofficial_base_url")
    return normalized


def check_real_gate(transport: str, base_url: str, cap_cny: str | None,
                    environ: dict | None = None) -> None:
    env = os.environ if environ is None else environ
    if transport == "fake":
        return
    if transport != "real":
        raise Refused("unknown_transport")
    if env.get("AMADEUS_B5_REAL_HTTP") != "authorized":
        raise Refused("real_http_not_authorized")
    if not str(env.get("DEEPSEEK_API_KEY", "")).strip():
        raise Refused("real_credential_missing")
    canonical_base_url(base_url)
    try:
        cap = Decimal(cap_cny or "NaN")
    except Exception:
        raise Refused("invalid_cap") from None
    if not cap.is_finite() or not 0 < cap <= CURRENCY_CAP_CNY:
        raise Refused("cap_required_positive_at_most_10_cny")


# Pinned packaging manifest, checked against build_backend.py by AST in tests.
EMBEDDING_FILES = {
    "onnx/model.onnx": "ad8244eea593ae8488cfd821a7d573aa51a350bc817702d6da99f3bccab24f49",
    "onnx/model.onnx_data": "7eeca7c5e63a9047991df400cdd57c3cf05fabc0168700a4ecee42d1eba8093d",
    "tokenizer.json": "98d4a1d32152d6cedf85b5e88f3b205106dca1fe72aaab34e0ac13c238421069",
    "README.md": "9f2433969e7962fffd5cd2bfef18bb319032dc973090d5449628d9bb4d219381",
}


def default_model_dir() -> Path:
    from app.services.memory import EMBEDDING_REVISION
    return (Path.home() / ".cache/huggingface/hub/models--jinaai--jina-embeddings-v5-text-nano-retrieval"
            / "snapshots" / EMBEDDING_REVISION)


def embedding_files(model_dir) -> dict:
    directory = Path(model_dir)
    # Parent only: hash the three inference files once per run, never per worker.
    return {name: sha256(directory / name) if (directory / name).is_file() else None
            for name in EMBEDDING_FILES if name != "README.md"}


def check_embedding_files(transport, files):
    if transport == "real" and files != {k: v for k, v in EMBEDDING_FILES.items() if k != "README.md"}:
        raise Refused("embedding_files_mismatch")


class FakeEmbedder:
    dimensions = 768
    _model = True  # Enables seed indexing; metadata still reports no real model loaded.

    def __init__(self):
        from app.services.memory import EmbeddingAdapter
        self.model_name = EmbeddingAdapter().model_name

    async def encode_passage(self, text):
        values = [byte - 127.5 for i in range(24)
                  for byte in hashlib.sha256(f'{text}:{i}'.encode('utf-8')).digest()]
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]

    encode_query = encode_passage

    def readiness(self):
        return {"ok": True, "loaded": False, "model": self.model_name, "dimensions": self.dimensions}


def load_embedder(plan):
    from app.services.memory import EMBEDDING_REVISION, EmbeddingAdapter
    check_embedding_files(plan['transport'], plan['embedding_files'])
    directory = Path(plan['model_dir'])
    if plan['transport'] == 'fake' and not directory.is_dir():
        embedder, loaded, reason = FakeEmbedder(), False, 'fake-768'
    else:
        try:
            embedder = EmbeddingAdapter(model_dir=directory)
            embedder._load()
            if embedder._model is None:
                raise RuntimeError('not_loaded')
        except Exception:
            raise Refused('local_embedding_unavailable') from None
        loaded, reason = True, 'local_snapshot_loaded'
    return embedder, dict(loaded=loaded, reason=reason, model=embedder.model_name,
                          revision=EMBEDDING_REVISION, dimensions=embedder.dimensions)


def usage_cost(usage: dict) -> Decimal:
    def tokens(key):
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AccountingUncertain("invalid_usage")
        return value

    prompt, output = tokens("prompt_tokens"), tokens("completion_tokens")
    hit = usage.get("prompt_cache_hit_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
    if isinstance(hit, bool) or not isinstance(hit, int) or not 0 <= hit <= prompt:
        raise AccountingUncertain("invalid_cache_usage")
    if "prompt_cache_miss_tokens" in usage and tokens("prompt_cache_miss_tokens") != prompt - hit:
        raise AccountingUncertain("invalid_cache_usage")
    return (Decimal(prompt - hit) * Decimal(str(PEAK_INPUT_CNY_PER_MILLION))
            + Decimal(hit) * Decimal(str(PEAK_CACHE_HIT_CNY_PER_MILLION))
            + Decimal(output) * Decimal(str(PEAK_OUTPUT_CNY_PER_MILLION))) / 1_000_000


def estimate_input_tokens(payload: dict) -> int:
    # UTF-8 bytes conservatively bound byte-level tokens; include tool schemas
    # and a framing allowance. This is a reserve estimate, not billed usage.
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 128


class Budget:
    """Whole-run lease serializes callers; reserve is durable before HTTP."""

    def __init__(self, path: Path, cap_cny: str):
        self.path = path
        self.cap = Decimal(cap_cny)
        if not self.cap.is_finite() or self.cap <= 0:
            raise Refused("invalid_budget_cap")
        if path.exists():
            self.state = read_json(path)
            if Decimal(self.state["cap_cny"]) != self.cap or self.state["version"] != 1:
                raise Refused("budget_configuration_changed")
            # Corrupt/unknown state never resets the amount already reserved.
            for row in self.state["attempts"]:
                amount = Decimal(row["charge_cny"])
                if not amount.is_finite() or amount < 0:
                    raise Refused("invalid_budget_state")
        else:
            self.state = {"version": 1, "cap_cny": str(self.cap), "attempts": []}
            write_json(path, self.state)

    @property
    def committed(self) -> Decimal:
        return sum((Decimal(row["charge_cny"]) for row in self.state["attempts"]), Decimal(0))

    def uncertain(self, execution_id: str | None = None) -> bool:
        return bool(self.state.get("stop_reason")) or any(
            row["status"] == "reserved" and not row.get("network_error")
            for row in self.state["attempts"]
            if execution_id is None or row["execution_id"] == execution_id)

    def amounts(self, execution_id: str | None = None) -> dict:
        rows = [r for r in self.state["attempts"] if execution_id is None or r["execution_id"] == execution_id]
        return {"settled_cny": str(sum((Decimal(r["charge_cny"]) for r in rows if r["status"] == "settled"), Decimal(0))),
                "retained_reserve_cny": str(sum((Decimal(r["charge_cny"]) for r in rows if r["status"] == "reserved"), Decimal(0)))}

    def reserve(self, payload: dict, execution_id: str, *, kind="first", attempt=1, phase="first") -> int:
        reserve = (Decimal(estimate_input_tokens(payload)) * Decimal(str(PEAK_INPUT_CNY_PER_MILLION))
                   + Decimal(payload["max_tokens"]) * Decimal(str(PEAK_OUTPUT_CNY_PER_MILLION))) / 1_000_000
        if self.committed + reserve > self.cap:
            raise BudgetExceeded("not_run_budget")
        index = len(self.state["attempts"])
        self.state["attempts"].append({"execution_id": execution_id, "charge_cny": str(reserve),
                                       "reserve_cny": str(reserve), "status": "reserved",
                                       "kind": kind, "attempt": attempt, "phase": phase})
        write_json(self.path, self.state)
        return index

    def settle(self, index: int, usage: dict | None) -> None:
        if usage is None:
            raise AccountingUncertain("usage_missing_reservation_retained")
        cost = usage_cost(usage)
        row = self.state["attempts"][index]
        row.update(charge_cny=str(cost), status="settled", usage=usage)
        if cost > Decimal(row["reserve_cny"]):
            self.state["stop_reason"] = "usage_exceeded_reservation_stop"
        write_json(self.path, self.state)
        if cost > Decimal(row["reserve_cny"]):
            raise AccountingUncertain("usage_exceeded_reservation_stop")


def execution_accounting(row: dict, run_dir: Path, plan: dict) -> None:
    budget_path = run_dir / "budget.json"
    if budget_path.exists():
        budget = Budget(budget_path, plan["cap_cny"])
        row.update(budget.amounts(row["id"]))
        if budget.uncertain(row["id"]):
            row["stop_run"] = True
    else:
        row["settled_cny"] = str(sum((Decimal(r.get("cost_cny") or "0") for r in row.get("requests", [])), Decimal(0)))
        row["retained_reserve_cny"] = "0"
    row["cost_cny"] = str(Decimal(row["settled_cny"]) + Decimal(row["retained_reserve_cny"]))
    row["actual_cost_cny"] = row["settled_cny"] if plan["transport"] == "real" else "0"


def check_worker_isolation(directory: Path) -> None:
    configured = os.environ.get("AMADEUS_DATA_DIR")
    try:
        valid = bool(configured) and Path(configured).expanduser().resolve() == (directory / "data").resolve()
        # This legacy override takes precedence over AMADEUS_DATA_DIR in app.db.
        # The parent never forwards it; a direct worker must not inherit it.
        valid = valid and not os.environ.get("AMADEUS_DB_PATH")
    except (OSError, ValueError, RuntimeError):
        valid = False
    if not valid:
        raise Refused("worker_data_directory_not_isolated")
