"""models.dev capabilities for the API the connection already uses."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import lru_cache
import gzip
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
import zlib

import httpx
from anyio.to_thread import run_sync

from app import config
from app.db import get_data_root

CATALOG_URL = "https://models.dev/experimental/v2.0/api.json"
SNAPSHOT = config.CHARACTERS_DIR / "models-dev-v2.json.gz"
MAX_BYTES = 32 * 1024 * 1024
PROTOCOLS = {"chat-completions", "responses", "generate-content"}
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "default")
logger = logging.getLogger(__name__)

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
    image_input: bool | None = None
    pdf_input: bool | None = None


def _positive_int(value):
    return value if type(value) is int and value > 0 else None


_ENDPOINT_ALIASES = {
    "https://api.deepseek.com/v1": "https://api.deepseek.com",
    "https://api.minimaxi.com/v1": "https://api.minimax.cn/v1",
}


# Legacy IDs on the vendor's own endpoint retain their saved effort mapping.
_KIMI_CODE_ENDPOINTS = {"https://api.kimi.com/coding/v1", "https://api.kimi.ai/coding/v1"}
_LEGACY_MODELS = {
    **{
        (endpoint, model): canonical
        for endpoint in _KIMI_CODE_ENDPOINTS
        for model, canonical in {
            "kimi-k3": "k3.1-pro",
            "kimi-k3.1": "k3.1-pro",
            "kimi-k3.1-pro": "k3.1-pro",
            "kimi-k3.1-pro-highspeed": "k3.1-pro-highspeed",
        }.items()
    },
    ("https://api.moonshot.cn/v1", "kimi-k3.1"): "kimi-k3.1-pro",
    ("https://api.moonshot.ai/v1", "kimi-k3.1"): "kimi-k3.1-pro",
    ("https://api.x.ai/v1", "grok-4.7-fast"): "grok-4.7",
}


def _bare_name(model_id: str) -> str:
    """`openai/gpt-4o:free` and `GPT-4o` are the same model."""
    return model_id.rsplit("/", 1)[-1].split(":", 1)[0].lower()


def catalog_endpoint(base_url: str) -> str:
    return _ENDPOINT_ALIASES.get(base_url, base_url)


class PublicCatalog:
    def __init__(self, data: dict, verified_at: str) -> None:
        if not isinstance(data, dict):
            raise ValueError("invalid models.dev catalog")
        self.verified_at = verified_at
        self.version = max(1, int(datetime.fromisoformat(verified_at).timestamp()))
        self.models: dict[tuple[str, str], PublicModel] = {}
        self.endpoints: dict[tuple[str, str], PublicModel] = {}
        self.endpoint_providers: dict[str, set[str]] = {}
        self.smallest_windows: dict[str, int] = {}
        self.indexed_providers: set[str] = set()
        self.invalid_providers: set[str] = set()
        self.skipped_rows = 0
        for provider, entry in data.items():
            rows = entry.get("models") if isinstance(entry, dict) else None
            if not isinstance(rows, dict):
                self._skip(provider)
                continue
            for model_id, row in rows.items():
                try:
                    chat_api = row["api"].get("chat-completions")
                    if isinstance(chat_api, dict) and isinstance(endpoint := chat_api.get("base_url"), str):
                        self.endpoint_providers.setdefault(catalog_endpoint(endpoint.rstrip("/")), set()).add(provider)
                    projections = tuple(self._project(provider, model_id, row))
                except (AttributeError, KeyError, TypeError, ValueError):
                    self._skip(provider)
                    continue
                if projections:
                    self.indexed_providers.add(provider)
                for protocol, endpoint, result in projections:
                    self.models[f"{provider}/{model_id}", protocol] = result
                    if result.context:
                        name = _bare_name(model_id)
                        self.smallest_windows[name] = min(result.context, self.smallest_windows.get(name, result.context))
                    if protocol == "chat-completions" and isinstance(endpoint, str):
                        key = catalog_endpoint(endpoint.rstrip("/")), model_id
                        if key not in self.endpoints or self.endpoints[key].provider.endswith("-coding-plan"):
                            self.endpoints[key] = result
        if not self.models:
            raise ValueError("empty models.dev catalog")

    def _skip(self, provider: str) -> None:
        self.invalid_providers.add(provider)
        self.skipped_rows += 1

    @staticmethod
    def _project(provider: str, model_id: str, row: dict) -> Iterator[tuple[str, str | None, PublicModel]]:
        name = row["name"]
        if not isinstance(name, str) or not name or row["id"] != model_id:
            raise ValueError("invalid model identity in models.dev catalog")
        inputs, outputs = row["modalities"]["input"], row["modalities"]["output"]
        if not isinstance(inputs, list) or not isinstance(outputs, list):
            raise ValueError("invalid modalities in models.dev catalog")
        is_chat = row["type"] == "chat" and "text" in inputs and "text" in outputs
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
                any(item == "image" or (isinstance(item, str) and item.startswith("image/")) for item in inputs),
                any(item in {"pdf", "application/pdf"} for item in inputs),
            )
            yield protocol, actual.get("base_url"), result

    def window_by_name(self, model_id: str) -> int | None:
        """The smallest window any listed host gives a model of this name, for hosts that are not listed."""
        return self.smallest_windows.get(_bare_name(model_id))

    def lookup(self, provider_id: str, model_id: str, base_url: str | None) -> PublicModel | None:
        if provider_id in BUILTINS:
            provider, protocol = BUILTINS[provider_id]
            return self.models.get((f"{provider}/{model_id}", protocol))
        if not base_url:
            return None
        endpoint = catalog_endpoint(base_url)
        key = endpoint, model_id
        model = self.endpoints.get(key)
        if model is None and (canonical := _LEGACY_MODELS.get(key)):
            model = self.endpoints.get((endpoint, canonical))
            if model is not None and endpoint in _KIMI_CODE_ENDPOINTS:
                model = replace(model, levels=("low", "high", "max"), default="max")
        return model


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


@dataclass(slots=True)
class _CatalogCache:
    catalog: PublicCatalog


@lru_cache(maxsize=4)
def _current(path: Path) -> _CatalogCache:
    baseline = _bundled()
    try:
        saved = _read(path)
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, zlib.error):
        return _CatalogCache(baseline)
    return _CatalogCache(saved if saved.version >= baseline.version else baseline)


_refresh = asyncio.Lock()


def current_catalog() -> PublicCatalog:
    return _current(get_data_root() / SNAPSHOT.name).catalog


def _persist_catalog(
    raw: bytearray, active_providers: set[str], active_endpoints: set[str],
) -> PublicCatalog:
    data = json.loads(raw)
    verified_at = datetime.now(UTC).isoformat(timespec="seconds")
    catalog = PublicCatalog(data, verified_at)
    path = get_data_root() / SNAPSHOT.name
    cache = _current(path)
    required = {BUILTINS[provider][0] for provider in active_providers if provider in BUILTINS}
    for endpoint in active_endpoints:
        endpoint = catalog_endpoint(endpoint)
        for known in (cache.catalog, catalog):
            required.update(known.endpoint_providers.get(endpoint, ()))
    if required & catalog.invalid_providers or required - catalog.indexed_providers:
        raise ValueError("invalid models.dev catalog for an active provider")

    # Replace the cache only after the candidate has been validated and written.
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        content = json.dumps({"schema": 2, "verified_at": verified_at, "providers": data}, ensure_ascii=False, separators=(",", ":"))
        with gzip.open(temporary, "wb") as stream:
            stream.write(content.encode())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    cache.catalog = catalog
    if catalog.skipped_rows:
        logger.warning("Skipped %d invalid models.dev catalog rows", catalog.skipped_rows)
    return catalog


async def _download_catalog() -> bytearray:
    async with asyncio.timeout(20), httpx.AsyncClient() as client:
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
            return raw


async def refresh_catalog(active_providers: set[str], active_endpoints: set[str]) -> PublicCatalog:
    async with _refresh:
        raw = await _download_catalog()
        return await run_sync(_persist_catalog, raw, active_providers, active_endpoints)
