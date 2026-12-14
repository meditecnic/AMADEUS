"""Provider-specific transport for the ordinary v0.2 comparison panel."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from functools import cache
import gzip
import json
import math
import os
from pathlib import Path
import stat
import re
import time
from urllib.parse import urlsplit

import httpx

from persona_eval_v2 import StopRun, USD_CNY, request_cost_bound
from tracks import Completion
from transport import DeepSeek, read_stream

META = "https://api.meta.ai/v1"
COMMAND = "https://api.commandcode.ai/provider/v1"
PRESET_KEYS = {"meta": "META_API_KEY", "commandcode": "COMMANDCODE_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
DEFAULT_LIMIT = Decimal("2")
META_LIMIT = Decimal("5")
COMMANDCODE_LIMIT = Decimal("290")
COMMANDCODE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODELS_DEV = Path(__file__).resolve().parents[1] / "characters" / "models-dev-v2.json.gz"
MAX_RETRIES = 3
MAX_RETRY_WAIT_SECONDS = 60.0
RETRYABLE_EXCEPTIONS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
SCRIPT_ERRORS = re.compile(r"stream ended without DONE|stream error(?: \([A-Za-z0-9_.:-]{1,64}\))?"
                           r"|unexpected (?:SSE packet|delta|content|choice) type")
# Explicit IDs keep new/unreviewed fixture families out of this panel.
PANEL = {
    "dual": {f"D{i:02}" for i in range(1, 25)},
    "memory": {f"M{i}" for i in range(1, 11)},
    "legacy_memory": {"keep_fact_01", "keep_fact_02"},
    "fabrication": {f"F{i}" for i in range(1, 13)},
    "probes": {"P03", "P08", "P14", "P15", "P17", "P33", "P38", "P46", "P51", "P52"},
    "regressions": {"zh-science-evidence-first", "mundane-conversation-stays-mundane"},
    "historical": {"H01", "H02", "H03"},
}


def panel(data, *, extra_dual_ids=()):
    extra = set(extra_dual_ids or ())
    return {
        **{
            name: [
                case for case in data[name]
                if case["id"] in (ids | extra if name == "dual" else ids)
            ]
            for name, ids in PANEL.items()
        },
        "recall": data["recall"],
    }


@dataclass(frozen=True)
class Profile:
    provider: str
    base: str
    model: str
    env: str
    input_rate: Decimal
    output_rate: Decimal
    effort: bool

    @property
    def host(self):
        return urlsplit(self.base).hostname

    @property
    def endpoint(self):
        return self.base + "/chat/completions"


def profile(args, error):
    fields = (args.base_url, args.model, args.key_env, args.input_usd, args.output_usd, args.send_effort)
    if args.provider == "deepseek":
        if any(x is not None for x in fields):
            error("compatible-provider options require --provider other than deepseek")
        return None
    preset = args.provider == "meta"
    base = {"meta": META, "commandcode": COMMAND}.get(args.provider, args.base_url)
    if not base or (args.provider != "compatible" and args.base_url not in (None, base)):
        error("use the preset's exact base or --provider compatible with --base-url")
    # No userinfo, arbitrary ports, query, fragment, dot segments or local IP literals.
    base = base.rstrip("/")
    if not re.fullmatch(r"https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(?:/[A-Za-z0-9_-]+)*", base):
        error("base must be an HTTPS DNS host with an optional plain API path")
    if args.provider == "compatible" and urlsplit(base).hostname in {urlsplit(META).hostname, urlsplit(COMMAND).hostname,
                                                                     "api.deepseek.com"}:
        error("use the named preset for this host")
    model = args.model or ("muse-ember-1.1" if preset else "")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./:-]{0,199}", model):
        error("provide a plain model ID using --model")
    preset_env = PRESET_KEYS.get(args.provider)
    if preset_env and args.key_env not in (None, preset_env):
        error("use the preset key environment variable for this provider")
    if args.provider == "compatible" and args.key_env in PRESET_KEYS.values():
        error("a reserved key environment variable cannot be used with a custom provider")
    env = args.key_env or preset_env
    if not env or not re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", env):
        error("--key-env must name a provider API key environment variable")
    default_rates = preset and model == "muse-ember-1.1"
    rates = (args.input_usd if args.input_usd is not None else Decimal(".07") if default_rates else None,
             args.output_usd if args.output_usd is not None else Decimal(".35") if default_rates else None)
    if any(x is None or not x.is_finite() or x <= 0 for x in rates):
        error("positive, finite input and output USD list rates per million tokens required")
    if default_rates and rates != (Decimal(".07"), Decimal(".35")):
        error("Meta Ember must use its dispatch list price, not its promotional charge")
    if args.provider == "commandcode" and commandcode_reasoning(model) == (False, []):
        error(f"Command Code model {model} can neither turn thinking off nor lower it")
    return Profile(args.provider, base, model, env, *rates, preset or bool(args.send_effort))


def add_options(parser):
    parser.add_argument("--provider", choices=("deepseek", "meta", "commandcode", "compatible"), default="deepseek")
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--key-env", help="environment variable NAME, never the credential")
    parser.add_argument("--input-usd", type=Decimal, help="list USD per million input tokens")
    parser.add_argument("--output-usd", type=Decimal, help="list USD per million output tokens")
    parser.add_argument("--send-effort", action="store_true", default=None,
                        help="opt into top-level reasoning_effort on other compatible endpoints")


@cache
def commandcode_reasoning(model):
    with gzip.open(MODELS_DEV, "rt", encoding="utf-8") as stream:
        rows = json.load(stream)["providers"]["commandcode"]["models"]
    row = rows.get(model) or {}
    api = row.get("api", {}).get("chat-completions") or {}
    reasoning = api.get("capabilities", {}).get("reasoning", row.get("capabilities", {}).get("reasoning", {}))
    levels = [level for level in COMMANDCODE_EFFORTS if level in reasoning.get("effort", ())]
    return reasoning.get("toggle") is True, levels


def disabled_effort(profile):
    if profile.provider != "commandcode":
        return "minimal"
    toggle, levels = commandcode_reasoning(profile.model)
    return "off" if toggle else levels[0]


def payload_for(profile, messages, limit, thinking, json_output, temperature):
    payload = {"model": profile.model,
               "messages": [{k: m[k] for k in ("role", "content")} for m in messages],
               "max_tokens": limit, "temperature": temperature if temperature is not None else .1 if json_output else .75,
               "stream": True, "stream_options": {"include_usage": True}}
    if thinking == "disabled" or (profile.effort and thinking != "default"):
        effort = disabled_effort(profile) if thinking == "disabled" else thinking
        allowed = ("off", *COMMANDCODE_EFFORTS) if profile.provider == "commandcode" else (
            "minimal", "low", "medium", "high", "max")
        if effort not in allowed:
            raise StopRun("unsupported reasoning effort")
        payload["reasoning_effort"] = effort
    if json_output:
        payload["response_format"] = {"type": "json_object"}
    return payload


def numeric_usage(value, secret):
    """Keep numeric usage evidence, never arbitrary provider text or credentials."""
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return value
    if isinstance(value, dict):
        return {k: n for k, v in value.items()
                if isinstance(k, str) and secret not in k and (n := numeric_usage(v, secret)) is not None}
    if isinstance(value, list):
        return [n for v in value if (n := numeric_usage(v, secret)) is not None]
    return None


def _is_retryable_status(status_code):
    return status_code == 429 or 500 <= status_code < 600


def _retry_delay(response, attempt):
    if response is not None:
        raw = (response.headers.get("retry-after") or "").strip()
        if raw:
            try:
                seconds = float(raw)
                if math.isfinite(seconds):
                    return min(max(0.0, seconds), MAX_RETRY_WAIT_SECONDS)
            except ValueError:
                try:
                    target = parsedate_to_datetime(raw)
                except (TypeError, ValueError):
                    target = None
                if target is not None:
                    if target.tzinfo is None:
                        target = target.replace(tzinfo=timezone.utc)
                    delta = (target - datetime.now(timezone.utc)).total_seconds()
                    return min(max(0.0, delta), MAX_RETRY_WAIT_SECONDS)
    return min(0.5 * (2 ** attempt), 4.0)


def _zdr_422_detail(response):
    try:
        raw = response.read()[:4096].decode("utf-8", errors="replace")
    except httpx.HTTPError:
        return "HTTP 422"
    if "cmd_zdr_no_providers" in raw:
        return "HTTP 422 (cmd_zdr_no_providers)"
    return "HTTP 422"


def _describe_error(exc, secret):
    """Return a concise, credential-free error summary for stop_reason and usage ledger."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    name = type(exc).__name__
    if not isinstance(exc, httpx.HTTPError):
        detail = str(exc)
        if SCRIPT_ERRORS.fullmatch(detail) and not (secret and secret in detail):
            return f"{name}: {detail}"
        return name
    detail = " ".join(str(exc).split())
    if not detail or re.search(r"bearer|authorization", detail, re.I):
        return name
    if secret and (secret in detail or repr(secret).strip("'\"") in detail):
        return name
    if len(detail) > 120:
        detail = detail[:117] + "..."
    return f"{name}: {detail}"


class Compatible(DeepSeek):
    """Reuse the guarded thread and fsynced reservation mechanism, not DeepSeek billing."""

    def __init__(self, key, guard, profile, cap, ledger, suite, *, transport=None):
        self.transport = transport
        self.profile = profile
        self.retained_reserve = Decimal(0)
        price = {"currency": "USD", "input": profile.input_rate, "output": profile.output_rate}
        super().__init__(key, guard, price, cap, False, ledger, suite)

    def record_call(self, state, **extra):
        with self.ledger.open("a", encoding="utf-8") as stream:
            row = {"suite": self.suite, "call": self.sent, "state": state, **self.calls[-1], **extra}
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def _complete(self, messages, limit, visible, thinking, json_output, temperature, tools=None, tool_choice=None):
        if tools or tool_choice is not None:
            raise StopRun("compatible panel does not support tool calls")
        p = self.profile
        payload = payload_for(p, messages, limit, thinking, json_output, temperature)
        reserve = request_cost_bound(payload, self.price)
        if self.pending or self.spent + self.retained_reserve + reserve > self.cap:
            raise StopRun("budget: insufficient list-price balance or unsettled request")
        self.pending = reserve
        retry_reserve = Decimal(0)
        retry_reasons = []
        self.sent += 1
        self.calls.append({"endpoint": p.endpoint, "model": p.model, "reasoning_effort": payload.get("reasoning_effort"),
                           "reserved_cny": str(reserve),
                           "input_usd_per_million": str(p.input_rate), "output_usd_per_million": str(p.output_rate),
                           "usd_cny": str(USD_CNY)})
        self.record_call("reserved")
        for attempt in range(MAX_RETRIES + 1):
            started = time.perf_counter()
            retry_wait = None
            blocked = len(self.guard.blocked)
            try:
                headers = {"Authorization": "Bearer " + self._key}
                if p.provider == "commandcode":
                    headers["x-cmd-zdr"] = "1"
                with httpx.Client(transport=self.transport, trust_env=False, follow_redirects=False, timeout=90) as client:
                    with client.stream("POST", p.endpoint, json=payload, headers=headers) as response:
                        if response.status_code == 422:
                            detail = _zdr_422_detail(response)
                            if attempt:
                                self.calls[-1]["retries"] = attempt
                                self.calls[-1]["retry_reasons"] = retry_reasons
                            self.calls[-1]["error"] = detail
                            self.record_call("failed")
                            raise StopRun(f"transport: {detail}; reservation retained")
                        if _is_retryable_status(response.status_code) and attempt < MAX_RETRIES:
                            reason = f"HTTP {response.status_code}"
                            if 500 <= response.status_code < 600:
                                if self.spent + self.retained_reserve + self.pending + reserve > self.cap:
                                    if attempt:
                                        self.calls[-1]["retries"] = attempt
                                    if retry_reasons:
                                        self.calls[-1]["retry_reasons"] = retry_reasons
                                    self.calls[-1]["error"] = reason
                                    self.record_call("failed")
                                    raise StopRun(f"budget: insufficient balance for retry after {reason}; reservation retained")
                                self.pending += reserve
                                retry_reserve += reserve
                                self.record_call("retry_reserved", retry_reserved_cny=str(reserve))
                            retry_reasons.append(reason)
                            retry_wait = _retry_delay(response, attempt)
                        else:
                            response.raise_for_status()
                            text, ttft, raw, finish = read_stream(response.iter_lines(), visible, started)
                if retry_wait is None:
                    if attempt:
                        self.calls[-1]["retries"] = attempt
                        self.calls[-1]["retry_reasons"] = retry_reasons
                    break
            except RETRYABLE_EXCEPTIONS as exc:
                if attempt < MAX_RETRIES and len(self.guard.blocked) == blocked:
                    retry_reasons.append(_describe_error(exc, self._key))
                    retry_wait = _retry_delay(None, attempt)
                else:
                    detail = _describe_error(exc, self._key)
                    if attempt:
                        self.calls[-1]["retries"] = attempt
                        self.calls[-1]["retry_reasons"] = retry_reasons
                    self.calls[-1]["error"] = detail
                    self.record_call("failed")
                    raise StopRun(f"transport: {detail}; reservation retained") from None
            except (httpx.HTTPError, ValueError, TypeError, PermissionError, AttributeError, KeyError) as exc:
                detail = _describe_error(exc, self._key)
                if attempt:
                    self.calls[-1]["retries"] = attempt
                    self.calls[-1]["retry_reasons"] = retry_reasons
                self.calls[-1]["error"] = detail
                self.record_call("failed")
                raise StopRun(f"transport: {detail}; reservation retained") from None
            time.sleep(retry_wait)
        if not isinstance(raw, dict):
            self.calls[-1]["error"] = "usage_missing"
            self.record_call("failed")
            raise StopRun("usage: missing; reservation retained")
        ins, outs = raw.get("prompt_tokens"), raw.get("completion_tokens")
        self.calls[-1]["usage"] = numeric_usage(raw, self._key)
        details = raw.get("completion_tokens_details")
        reasons = [raw[k] for k in ("reasoning_tokens",) if k in raw]
        if isinstance(details, dict) and "reasoning_tokens" in details:
            reasons.append(details["reasoning_tokens"])
        total = raw.get("total_tokens", None)
        if (any(type(n) is not int or n < 0 for n in (ins, outs)) or outs > limit
                or ("total_tokens" in raw and (type(total) is not int or total != ins + outs))
                or any(type(n) is not int or not 0 <= n <= outs for n in reasons)):
            self.record_call("usage_rejected")
            raise StopRun("usage: inconsistent; reservation retained")
        cost = (ins * p.input_rate + outs * p.output_rate) * USD_CNY / Decimal(1_000_000)
        self.spent += cost
        self.retained_reserve += retry_reserve
        self.pending = Decimal(0)
        self.priced += 1
        finish = finish if finish in ("length", "stop") else "incomplete"
        self.calls[-1].update(charged_cny_estimate=str(cost), finish=finish)
        if retry_reserve:
            self.calls[-1]["retry_reserved_cny"] = str(retry_reserve)
        self.record_call("settled")
        if cost > reserve or self.spent + self.retained_reserve > self.cap:
            raise StopRun("budget: usage exceeded reserved amount")
        if self._key in text:
            raise StopRun("transport: unsafe response withheld")
        return Completion(text, ttft, float(cost), {"stop": None, "length": "truncated"}.get(finish, "incomplete"))

    def report(self):
        data = super().report()
        data["retry_reserve_cny"] = float(self.retained_reserve)
        data["reasoning_effort_sent"] = dict(Counter(call.get("reasoning_effort") or "omitted" for call in self.calls))
        return {**data, "allowed_hosts": [self.profile.host], "cost_basis": "list_price"}


def linked(path):
    if path.is_symlink():
        return True
    if os.name != "nt":
        return False
    try:
        attrs = path.lstat().st_file_attributes
    except FileNotFoundError:
        return False
    # Junctions and other reparse points are not ordinary billing evidence.
    return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def reject_linked_path(path):
    if any(linked(part) for part in (path, *path.parents)):
        raise ValueError("linked paths are not permitted in billing evidence")


def ledger_directories(root):
    """Reject links in both groups, before descending into any child."""
    reject_linked_path(root)

    def unreadable(exc):
        raise exc

    for dirname, dirs, files in os.walk(root, onerror=unreadable, followlinks=False):
        directory = Path(dirname)
        if any(linked(directory / name) for group in (dirs, files) for name in group):
            raise ValueError("linked entries are not permitted in billing evidence")
        yield directory, files


def prior_usage(root):
    """One host cap for all panels, models and process restarts; fail closed on unreadable files."""
    from budget import ledger_total

    suites = ("all", "baseline", "dual")
    total = dict.fromkeys(suites, Decimal(0))
    for directory, files in ledger_directories(root):
        if "usage.jsonl" not in files:
            continue
        path = directory / "usage.jsonl"
        if linked(path) or not path.resolve().is_relative_to(root):
            raise ValueError("invalid ledger path")
        suite, amount = ledger_total(path, suites, allow_rejected=True)
        if suite not in total:
            raise ValueError("missing compatible ledger suite")
        total[suite] += amount
    return total


def check_billing(root, *, promo, allow_pending=False):
    """List price is computed locally. Only the external bill can verify a promo or quota charge."""
    import json
    from budget import amount

    for directory, files in ledger_directories(root):
        if "usage.jsonl" not in files:
            continue
        receipt = directory / "billing.json"
        if linked(receipt) or not receipt.resolve().is_relative_to(root):
            raise ValueError("invalid billing receipt")
        with receipt.open(encoding="utf-8") as stream:
            row = json.load(stream)
        if not isinstance(row, dict) or row.get("currency") != "CNY":
            raise ValueError("invalid billing receipt")
        if allow_pending and row.get("actual_charge_cny") is None:
            continue
        actual = amount(row, "actual_charge_cny")
        if promo and actual > 0:
            raise ValueError("promotional or quota run incurred a cash charge")
