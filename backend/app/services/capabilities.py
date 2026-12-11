"""What each stage 2 ability can do right now for one provider and model."""

from __future__ import annotations

from typing import Any

from app.services.model_catalog import model_catalog
from app.services.search import SEARCH_PROVIDERS, search_service

ABILITIES = ("vision", "ocr", "web_search", "web_fetch", "voice_input", "sheets")


def _entry(state: str, reason: str | None, *, gate: str = "unverified", sends_to: str | None = None) -> dict[str, Any]:
    return {"state": state, "gate": gate, "sends_to": sends_to, "reason": reason,
            "opt_in": {"required": False, "enabled": False}}


def _web_search() -> dict[str, Any]:
    if not search_service.is_enabled():
        return _entry("off", "search_disabled", gate="not_applicable")
    for provider in search_service.get_order():
        if provider in SEARCH_PROVIDERS and search_service.provider_configured(provider):
            return _entry("ready", None, gate="not_applicable", sends_to=provider)
    return _entry("off", "no_search_key", gate="not_applicable")


def capability_manifest(provider_id: str, model: str) -> dict[str, Any]:
    found = model_catalog.metadata_for(provider_id, model)
    supports = {
        "image_input": found.image_input if found else None,
        "pdf_input": found.pdf_input if found else None,
        "source": "models_dev" if found else "unknown",
    }
    capabilities = {name: _entry("unavailable", "not_open") for name in ABILITIES}
    capabilities["web_search"] = _web_search()
    return {"provider_id": provider_id, "model": model, "model_supports": supports, "capabilities": capabilities}
