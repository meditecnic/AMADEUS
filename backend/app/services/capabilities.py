"""What each stage 2 ability can do right now for one provider and model."""

from __future__ import annotations

from typing import Any

from app.db import get_provider_configuration
from app.services.model_catalog import is_user_custom_provider, model_catalog
from app.services.search import search_service
from app.services.speech import speech_service

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")


def _entry(state: str, reason: str | None, *, gate: str = "unverified", sends_to: list[str] | None = None) -> dict[str, Any]:
    return {"state": state, "gate": gate, "sends_to": sends_to or [], "reason": reason,
            "opt_in": {"required": False, "enabled": False}}


def _web_search() -> dict[str, Any]:
    if not search_service.is_enabled():
        return _entry("off", "search_disabled", gate="not_applicable")
    candidates = search_service.fallback_candidates()
    if candidates:
        return _entry("ready", None, gate="not_applicable", sends_to=list(candidates))
    return _entry("off", "no_search_key", gate="not_applicable")


def _voice_input() -> dict[str, Any]:
    if speech_service.local_usable():
        return _entry("ready", None, gate="not_applicable")
    if speech_service.fallback_active():
        return _entry("via", "local_model_absent", gate="not_applicable", sends_to=["deepseek"])
    if speech_service.downloading():
        return _entry("unavailable", "voice_model_downloading", gate="not_applicable")
    if speech_service.model_ready():
        return _entry("unavailable", "speech_runtime_missing", gate="not_applicable")
    return _entry("unavailable", "voice_model_absent", gate="not_applicable")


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
    capabilities["web_search"] = _web_search()
    capabilities["voice_input"] = _voice_input()
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}
