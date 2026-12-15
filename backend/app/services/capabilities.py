"""What each stage 2 ability can do right now for one provider and model."""

from __future__ import annotations

from typing import Any

from app.db import get_provider_configuration
from app.services import credentials
from app.services.model_catalog import is_user_custom_provider, model_catalog
from app.services.provider_runtime import deepseek_service
from app.services.search import search_service

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")


def _entry(state: str, reason: str | None, *, gate: str = "unverified", sends_to: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "gate": gate, "sends_to": sends_to or [], "reason": reason,
            "opt_in": {"required": False, "enabled": False}}


def _vision(provider_id: str, image_input: bool | None) -> dict[str, Any]:
    if image_input is True:
        return _entry("ready", None, gate="unverified", sends_to=[provider_id])
    if image_input is False:
        return _entry("off", "model_text_only", gate="not_applicable")
    return _entry("unavailable", "model_capability_unknown", gate="unverified")


def _ocr(provider_id: str) -> dict[str, Any]:
    has_deepseek_key = bool(
        (credentials.credential_store.get("deepseek") or "").strip()
        or (deepseek_service.api_key or "").strip()
    )
    if not has_deepseek_key:
        return _entry("off", "no_deepseek_key", gate="not_applicable")
    state = "ready" if provider_id == "deepseek" else "via"
    return _entry(state, None, gate="unverified", sends_to=["deepseek"])


def _web_search() -> dict[str, Any]:
    if not search_service.is_enabled():
        return _entry("off", "search_disabled", gate="not_applicable")
    candidates = search_service.fallback_candidates()
    if candidates:
        return _entry("ready", None, gate="not_applicable", sends_to=list(candidates))
    return _entry("off", "no_search_key", gate="not_applicable")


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
    capabilities = {name: _entry("unavailable", "not_open") for name in ABILITIES}
    capabilities["vision"] = _vision(provider_id, supports["image_input"])
    capabilities["ocr"] = _ocr(provider_id)
    capabilities["web_search"] = _web_search()
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}
