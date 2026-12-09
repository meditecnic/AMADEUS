"""models.dev capabilities for the API the connection already uses."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
import gzip
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import zlib

import httpx

from app import config
from app.db import get_data_root

CATALOG_URL = "https://models.dev/experimental/v2.0/api.json"
SNAPSHOT = config.CHARACTERS_DIR / "models-dev-v2.json.gz"
MAX_BYTES = 32 * 1024 * 1024
PROTOCOLS = {"chat-completions", "responses", "generate-content"}
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "default")

# magpie internal/catalog/catalog.go and live.go @ 639629cbf746905c34929546a8e878d9e986ed84.
# Connection addresses stay local; catalog endpoints are lookup keys only.
BUILTINS = {
    "deepseek": ("deepseek", "chat-completions"),
    "glm": ("zhipuai", "chat-completions"),
    "openai": ("openai", "responses"),
    "gemini": ("google", "generate-content"),
}


@dataclass(frozen=True, slots=True)
class PublicModel:
    provider: str
    name: str
    text_chat: bool
    context: int | None
    output: int | None
    levels: tuple[str, ...]
    toggle: bool
    default: str | bool | None
    tools: bool | None
    tool_choices: tuple[str, ...]
    temperature: bool | None
    structured_output: bool | None
    reasoning_field: str | None
    max_tokens_field: str | None
    budget: int | None


def _positive_int(value):
    return value if type(value) is int and value > 0 else None


_ENDPOINT_ALIASES = {
    "https://api.deepseek.com/v1": "https://api.deepseek.com",
    "https://api.minimaxi.com/v1": "https://api.minimax.cn/v1",
}


def catalog_endpoint(base_url: str) -> str:
    return _ENDPOINT_ALIASES.get(base_url, base_url)


class PublicCatalog:
    def __init__(self, data: dict, verified_at: str) -> None:
        self.verified_at = verified_at
        self.version = max(1, int(datetime.fromisoformat(verified_at).timestamp()))
        self.models: dict[tuple[str, str], PublicModel] = {}
        self.endpoints: dict[tuple[str, str], PublicModel] = {}
        for provider, entry in data.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
                raise ValueError("invalid provider in models.dev catalog")
            for model_id, row in entry["models"].items():
                self._add(provider, model_id, row)
        if any(not any(key.startswith(provider + "/") for key, _ in self.models)
               for provider, _ in BUILTINS.values()):
            raise ValueError("models.dev catalog missing a built-in provider")

    def _add(self, provider: str, model_id: str, row: dict) -> None:
        name = row["name"]
        if not isinstance(name, str) or not name or row["id"] != model_id:
            raise ValueError("invalid model identity in models.dev catalog")
        modalities = row["modalities"]
        is_chat = (row["type"] == "chat" and "text" in modalities["input"]
                   and "text" in modalities["output"])
        caps = row["capabilities"]
        limits = row.get("limit", {})
        for protocol in PROTOCOLS:
            api = row["api"].get(protocol)
            if api is None and provider not in {"openai", "google"}:
                continue
            if api is None and protocol != BUILTINS["openai" if provider == "openai" else "gemini"][1]:
                continue
            actual = api or {}
            local = actual.get("capabilities", {})
            reasoning = local.get("reasoning", caps.get("reasoning", {}))
            tools = local.get("tools", {})
            levels = tuple(reasoning.get("effort", ()))
            if any(value not in EFFORTS for value in levels):
                raise ValueError("unrecognized models.dev effort")
            result = PublicModel(
                provider, name, is_chat and api is not None,
                _positive_int(limits.get("context")), _positive_int(limits.get("output")),
                levels, reasoning.get("toggle") is True,
                reasoning.get("default", {}).get("value"),
                tools.get("supported", caps.get("tools", {}).get("supported")),
                tuple(choice for choice in tools.get("choice", ()) if choice in {"auto", "none", "required", "tool"}),
                local.get("temperature", caps.get("temperature")),
                local.get("structured_output", caps.get("structured_output")),
                actual.get("compatibility", {}).get("reasoning_field"),
                actual.get("compatibility", {}).get("max_tokens_field"),
                _positive_int(reasoning.get("budget", {}).get("min")),
            )
            self.models[f"{provider}/{model_id}", protocol] = result
            if protocol == "chat-completions" and isinstance(endpoint := actual.get("base_url"), str):
                key = endpoint.rstrip("/"), model_id
                if key not in self.endpoints or self.endpoints[key].provider.endswith("-coding-plan"):
                    self.endpoints[key] = result

    def lookup(self, provider_id: str, model_id: str, base_url: str | None) -> PublicModel | None:
        if provider_id in BUILTINS:
            provider, protocol = BUILTINS[provider_id]
            return self.models.get((f"{provider}/{model_id}", protocol))
        if base_url:
            return self.endpoints.get((catalog_endpoint(base_url), model_id))
        return None


@lru_cache(maxsize=1)
def _bundled() -> PublicCatalog:
    return _read(SNAPSHOT)


def _read(path: Path) -> PublicCatalog:
    with gzip.open(path, "rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("models.dev snapshot exceeded limit")
    snapshot = json.loads(raw)
    if snapshot["schema"] != 2:
        raise ValueError("unsupported models.dev snapshot")
    return PublicCatalog(snapshot["providers"], snapshot["verified_at"])


@lru_cache(maxsize=4)
def _current(path: Path) -> PublicCatalog:
    baseline = _bundled()
    try:
        saved = _read(path)
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, zlib.error):
        return baseline
    return saved if saved.version >= baseline.version else baseline


def current_catalog() -> PublicCatalog:
    return _current(get_data_root() / SNAPSHOT.name)


_refresh = asyncio.Lock()


async def refresh_catalog() -> PublicCatalog:
    async with _refresh, asyncio.timeout(20):
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream("GET", CATALOG_URL, headers={
                "Accept": "application/json", "Accept-Encoding": "identity",
            }) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("unexpected catalog compression")
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    raw.extend(chunk)
                    if len(raw) > MAX_BYTES:
                        raise ValueError("models.dev response exceeded limit")
        data = json.loads(raw)
        verified_at = datetime.now(UTC).isoformat(timespec="seconds")
        catalog = PublicCatalog(data, verified_at)
        path = get_data_root() / SNAPSHOT.name
        # magpie internal/catalog/bundled.go and catalog.go @ 639629c: replace only a complete, validated copy.
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
        try:
            content = json.dumps({"schema": 2, "verified_at": verified_at, "providers": data}, ensure_ascii=False, separators=(",", ":"))
            with gzip.open(temporary, "wb") as stream:
                stream.write(content.encode())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        _current.cache_clear()
        return catalog
