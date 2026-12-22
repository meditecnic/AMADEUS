"""What each stage 2 ability can do right now for one provider and model.

Every ability has its own judge (`_vision`, `_ocr`, …, gathered in `JUDGES`); the line that opens an ability fills in
its judge and nothing else. A judge sees the provider, the model and what the catalog says the model supports, and
answers with `entry()`. The manifest then applies the user's opt-in on top: on a compatible endpoint or aggregator
(a custom profile) an ability that has not passed its gate stays off until the user turns it on.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.db import capability_opt_ins, get_provider_configuration, save_capability_opt_in
from app.services import credentials
from app.services.model_catalog import is_user_custom_provider, model_catalog
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service
from app.services.speech import speech_service
from app.services.turn_tool_orchestrator import refused_tools

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")
OPT_IN_ABILITIES = ("vision", "ocr", "web_search", "web_fetch")
# (provider_id, model, ability) runs that passed the zero-tolerance gate; filled in as gate runs are signed off.
VERIFIED_GATES: frozenset[tuple[str, str, str]] = frozenset()


@dataclass(frozen=True, slots=True)
class AbilityContext:
    provider_id: str
    model: str
    model_supports: dict[str, Any]
    compatible: bool
    takes_tools: bool

    def gate(self, ability: str) -> str:
        return "verified" if (self.provider_id, self.model, ability) in VERIFIED_GATES else "unverified"


Judge = Callable[[AbilityContext], Awaitable[dict[str, Any]]]


def entry(state: str, reason: str | None = None, *, gate: str = "unverified",
          sends_to: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "gate": gate, "sends_to": sends_to or [], "reason": reason,
            "opt_in": {"required": False, "enabled": False}}


def is_capability_allowed(entry_dict: dict[str, Any] | None) -> bool:
    """Mirror frontend capabilityHint().usable: ready/via AND (verified/not_applicable OR opted-in)."""
    if not isinstance(entry_dict, dict):
        return False
    if entry_dict.get("state") not in {"ready", "via"}:
        return False
    opt_in = entry_dict.get("opt_in")
    enabled = isinstance(opt_in, dict) and bool(opt_in.get("enabled"))
    if entry_dict.get("gate") == "unverified" and not enabled:
        return False
    return True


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
    if not context.takes_tools:
        return entry("off", "model_no_tools", gate="not_applicable")
    if not search_service.is_enabled():
        return entry("off", "search_disabled", gate="not_applicable")
    candidates = search_service.fallback_candidates()
    if candidates:
        return entry("ready", gate="not_applicable", sends_to=list(candidates))
    return entry("off", "no_search_key", gate="not_applicable")


async def _web_fetch(context: AbilityContext) -> dict[str, Any]:
    if not context.takes_tools:
        return entry("off", "model_no_tools", gate="not_applicable")
    if not search_service.is_enabled():
        return entry("off", "search_disabled", gate="not_applicable")
    candidates = search_service.fetch_candidates()
    if candidates:
        return entry("ready", gate="not_applicable", sends_to=candidates)
    return entry("off", "no_search_key", gate="not_applicable")


async def _voice_input(context: AbilityContext) -> dict[str, Any]:
    if speech_service.local_usable():
        return entry("ready", gate="not_applicable")
    if speech_service.fallback_active():
        return entry("via", "local_model_absent", gate="not_applicable", sends_to=["deepseek"])
    if not speech_service.runtime_available():
        return entry("unavailable", "speech_runtime_missing", gate="not_applicable")
    if speech_service.downloading():
        return entry("unavailable", "model_downloading", gate="not_applicable")
    return entry("unavailable", "model_absent", gate="not_applicable")


async def _sheets(context: AbilityContext) -> dict[str, Any]:
    if not context.takes_tools:
        return entry("off", "model_no_tools", gate="not_applicable")
    return entry("ready", gate="not_applicable", sends_to=[context.provider_id])


JUDGES: dict[str, Judge] = {
    "vision": _vision,
    "ocr": _ocr,
    "web_search": _web_search,
    "web_fetch": _web_fetch,
    "voice_input": _voice_input,
    "sheets": _sheets,
}
class OptInRefused(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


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


def _apply_opt_in(name: str, found: dict[str, Any], context: AbilityContext, chosen: dict[str, bool]) -> None:
    if not (context.compatible and name in OPT_IN_ABILITIES and found["gate"] == "unverified"
            and found["state"] in ("ready", "via")):
        return
    enabled = chosen.get(name, False)
    found["opt_in"] = {"required": True, "enabled": enabled}
    if not enabled:
        found["state"], found["reason"] = "off", "opt_in_required"


async def capability_manifest(provider_id: str, model: str) -> dict[str, Any]:
    saved = await _saved_base_url(provider_id)
    endpoint = await _endpoint(provider_id, saved)
    found = model_catalog.metadata_for(provider_id, model, saved)
    supports = {
        "image_input": found.image_input if found else None,
        "pdf_input": found.pdf_input if found else None,
        "source": "models_dev" if found else "unknown",
    }
    context = AbilityContext(provider_id, model, supports, is_user_custom_provider(provider_id),
                             takes_tools=model_catalog.supports_tools(provider_id, model, endpoint or None)
                             and not refused_tools(provider_id, model, endpoint or None))
    chosen = await capability_opt_ins(provider_id, endpoint, model) if context.compatible else {}
    capabilities = {}
    for name in ABILITIES:
        capabilities[name] = await JUDGES[name](context)
        _apply_opt_in(name, capabilities[name], context, chosen)
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}


async def set_opt_in(provider_id: str, model: str, capability: str, enabled: bool) -> dict[str, Any]:
    from app.services.provider_runtime import provider_registry

    if not any(definition.id == provider_id for definition in provider_registry.list_definitions()):
        raise OptInRefused(404, "provider_not_found")
    current = await capability_manifest(provider_id, model)
    if not current["capabilities"][capability]["opt_in"]["required"]:
        raise OptInRefused(409, "opt_in_not_required")
    endpoint = await _endpoint(provider_id, await _saved_base_url(provider_id))
    await save_capability_opt_in(provider_id, endpoint, model, capability, enabled)
    return await capability_manifest(provider_id, model)
