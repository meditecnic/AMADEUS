"""What each stage 2 ability can do right now for one provider and model."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.db import get_provider_configuration
from app.services import credentials
from app.services.model_catalog import is_user_custom_provider, model_catalog
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")
VERIFIED_GATES: frozenset[tuple[str, str, str]] = frozenset()


@dataclass(frozen=True, slots=True)
class AbilityContext:
    provider_id: str
    model: str
    model_supports: dict[str, Any]
    compatible: bool

    def gate(self, ability: str) -> str:
        return "verified" if (self.provider_id, self.model, ability) in VERIFIED_GATES else "unverified"


Judge = Callable[[AbilityContext], Awaitable[dict[str, Any]]]


def entry(state: str, reason: str | None = None, *, gate: str = "unverified",
          sends_to: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "gate": gate, "sends_to": sends_to or [], "reason": reason,
            "opt_in": {"required": False, "enabled": False}}


async def _vision(context: AbilityContext) -> dict[str, Any]:
    image_input = context.model_supports.get("image_input")
    if image_input is True:
        return entry("ready", gate=context.gate("vision"), sends_to=[context.provider_id])
    if image_input is False:
        return entry("off", "model_text_only", gate="not_applicable")
    return entry("unavailable", "model_capability_unknown", gate="unverified")


async def _ocr(context: AbilityContext) -> dict[str, Any]:
    has_deepseek_key = bool(
        (credentials.credential_store.get("deepseek") or "").strip()
        or (deepseek_service.api_key or "").strip()
    )
    if not has_deepseek_key:
        return entry("off", "no_deepseek_key", gate="not_applicable")
    state = "ready" if context.provider_id == "deepseek" else "via"
    return entry(state, gate=context.gate("ocr"), sends_to=["deepseek"])


async def _web_search(context: AbilityContext) -> dict[str, Any]:
    if not search_service.is_enabled():
        return entry("off", "search_disabled", gate="not_applicable")
    candidates = search_service.fallback_candidates()
    if candidates:
        return entry("ready", gate="not_applicable", sends_to=list(candidates))
    return entry("off", "no_search_key", gate="not_applicable")


async def _web_fetch(context: AbilityContext) -> dict[str, Any]:
    return entry("unavailable", "not_open")


async def _voice_input(context: AbilityContext) -> dict[str, Any]:
    return entry("unavailable", "not_open")


async def _sheets(context: AbilityContext) -> dict[str, Any]:
    return entry("unavailable", "not_open")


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


async def capability_manifest(provider_id: str, model: str) -> dict[str, Any]:
    found = model_catalog.metadata_for(provider_id, model, await _saved_base_url(provider_id))
    supports = {
        "image_input": found.image_input if found else None,
        "pdf_input": found.pdf_input if found else None,
        "source": "models_dev" if found else "unknown",
    }
    context = AbilityContext(provider_id, model, supports, is_user_custom_provider(provider_id))
    capabilities = {name: await JUDGES[name](context) for name in ABILITIES}
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}
