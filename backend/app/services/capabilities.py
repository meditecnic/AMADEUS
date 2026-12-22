"""What each stage 2 ability can do right now for one provider and model.

Every ability has its own judge (`_vision`, `_ocr`, …, gathered in `JUDGES`). A judge sees the provider, the model and
what the catalog says the model supports, and answers with `entry()`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.db import get_provider_configuration
from app.services import credentials
from app.services.model_catalog import is_user_custom_provider, model_catalog
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.services.speech import speech_service
from app.services.turn_tool_orchestrator import refused_tools

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")


@dataclass(frozen=True, slots=True)
class AbilityContext:
    provider_id: str
    model: str
    model_supports: dict[str, Any]
    takes_tools: bool


Judge = Callable[[AbilityContext], Awaitable[dict[str, Any]]]


def entry(state: str, reason: str | None = None, *, sends_to: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "sends_to": sends_to or [], "reason": reason}


def is_capability_allowed(found: dict[str, Any]) -> bool:
    return found["state"] in ("ready", "via")


async def _vision(context: AbilityContext) -> dict[str, Any]:
    if context.model_supports["image_input"] is False:
        return entry("off", "model_text_only")
    # A model the catalog does not know yet gets the image too; its service refuses if it cannot take one.
    return entry("ready", sends_to=[context.provider_id])


async def _ocr(context: AbilityContext) -> dict[str, Any]:
    has_deepseek_key = bool(
        (credentials.credential_store.get("deepseek") or "").strip()
        or (deepseek_service.api_key or "").strip()
    )
    if not has_deepseek_key:
        return entry("off", "no_deepseek_key")
    state = "ready" if context.provider_id == "deepseek" else "via"
    return entry(state, sends_to=["deepseek"])


async def _web_search(context: AbilityContext) -> dict[str, Any]:
    if not context.takes_tools:
        return entry("off", "model_no_tools")
    if not search_service.is_enabled():
        return entry("off", "search_disabled")
    candidates = search_service.fallback_candidates()
    if candidates:
        return entry("ready", sends_to=list(candidates))
    return entry("off", "no_search_key")


async def _web_fetch(context: AbilityContext) -> dict[str, Any]:
    if not context.takes_tools:
        return entry("off", "model_no_tools")
    if not search_service.is_enabled():
        return entry("off", "search_disabled")
    candidates = search_service.fetch_candidates()
    if candidates:
        return entry("ready", sends_to=candidates)
    return entry("off", "no_search_key")


async def _voice_input(context: AbilityContext) -> dict[str, Any]:
    if speech_service.local_usable():
        return entry("ready")
    if speech_service.fallback_active():
        return entry("via", "local_model_absent", sends_to=["deepseek"])
    if not speech_service.runtime_available():
        return entry("unavailable", "speech_runtime_missing")
    if speech_service.downloading():
        return entry("unavailable", "model_downloading")
    return entry("unavailable", "model_absent")


async def _sheets(context: AbilityContext) -> dict[str, Any]:
    if not context.takes_tools:
        return entry("off", "model_no_tools")
    return entry("ready", sends_to=[context.provider_id])


JUDGES: dict[str, Judge] = {
    "vision": _vision,
    "ocr": _ocr,
    "web_search": _web_search,
    "web_fetch": _web_fetch,
    "voice_input": _voice_input,
    "sheets": _sheets,
}


async def _saved_base_url(provider_id: str) -> str | None:
    if not is_user_custom_provider(provider_id):
        return None
    configuration = await get_provider_configuration(provider_id)
    return str(configuration["base_url"]) if configuration else None


async def _endpoint(provider_id: str, saved: str | None) -> str:
    if saved is not None or not is_user_custom_provider(provider_id):
        return saved or ""
    from app.services.provider_runtime import provider_registry

    try:
        return str(provider_registry.snapshot(provider_id, allow_unavailable=True).adapter.base_url)
    except KeyError:
        return ""


async def capability_manifest(provider_id: str, model: str) -> dict[str, Any]:
    saved = await _saved_base_url(provider_id)
    endpoint = await _endpoint(provider_id, saved)
    found = model_catalog.metadata_for(provider_id, model, saved)
    supports = {
        "image_input": found.image_input if found else None,
        "pdf_input": found.pdf_input if found else None,
        "source": "models_dev" if found else "unknown",
    }
    context = AbilityContext(provider_id, model, supports,
                             takes_tools=model_catalog.supports_tools(provider_id, model, endpoint or None)
                             and not refused_tools(provider_id, model, endpoint or None))
    capabilities = {name: await JUDGES[name](context) for name in ABILITIES}
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}
