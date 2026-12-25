"""Asks a provider which models it serves, and fills the catalog with the answer."""

from dataclasses import replace
from typing import Any

from app.db import save_provider_configuration
from app.services.chatgpt_plan import ChatGPTPlanAdapter
from app.services.credentials import credential_store
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.provider_registry import ProviderSnapshot, ProviderTask
from app.services.provider_runtime import provider_model_cache, provider_registry


class DiscoveryRefused(Exception):
    """The provider was not asked, or its answer came too late to count."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


class DiscoveryFailed(Exception):
    """The provider was asked and the request failed; the cause says how."""


async def discover_models(provider_id: str, *, refresh: bool = False, allow_stale: bool = True):
    snapshot = provider_registry.snapshot(provider_id, allow_unavailable=True)
    if ProviderTask.MODELS not in snapshot.capabilities.tasks or not snapshot.capabilities.model_discovery:
        raise DiscoveryRefused(400, "model_discovery_unsupported")
    secret = credential_store.get(provider_id)
    if snapshot.credential_required and not secret:
        raise DiscoveryRefused(409, "credential_missing")
    method = getattr(snapshot.adapter, "list_models", None)
    if method is None:
        raise DiscoveryRefused(500, "adapter_contract_error")

    def ensure_current_configuration() -> None:
        try:
            current = provider_registry.snapshot(provider_id, allow_unavailable=True).adapter
        except KeyError:
            current = None
        if credential_store.get(provider_id) != secret or (
            current is not snapshot.adapter and (current is None or snapshot.base_url_configurable)
        ):
            raise DiscoveryRefused(409, "configuration_changed")

    async def load() -> list[str | dict[str, Any]]:
        models = await method(api_key=secret)
        # A response from an in-flight discovery must not repopulate the old
        # model list after a connection changes credential or address.
        ensure_current_configuration()
        return models

    try:
        result = await provider_model_cache.get(provider_id, load, refresh=refresh)
        ensure_current_configuration()
        return result
    except DiscoveryRefused:
        raise
    except Exception as exc:
        ensure_current_configuration()
        stale = provider_model_cache.peek(provider_id)
        if allow_stale and stale is not None:
            return stale
        raise DiscoveryFailed from exc


async def reconciled_models(provider_id: str, *, refresh: bool = False):
    """The provider's models, and the catalog rows made from them."""
    result = await discover_models(provider_id, refresh=refresh)
    snapshot = provider_registry.snapshot(provider_id, allow_unavailable=True)
    return result, model_catalog.reconcile(
        provider_id, result.models, result.metadata,
        base_url=str(snapshot.adapter.base_url) if snapshot.base_url_configurable else None,
    )


async def choose_plan_model(*, refresh: bool = False) -> None:
    """Give the ChatGPT connection a model of its account: the one it had, else the first the account lists."""
    definition, adapter = provider_registry.entry("chatgpt")
    assert isinstance(adapter, ChatGPTPlanAdapter)
    result = await discover_models("chatgpt", refresh=refresh)
    model_catalog.reconcile("chatgpt", result.models, result.metadata)
    if definition.default_model in result.models or not adapter.listed:
        return
    definition = replace(definition, default_model=adapter.listed[0])
    await save_provider_configuration(
        "chatgpt", base_url=adapter.base_url, default_model=definition.default_model,
        display_name=definition.display_name,
    )
    provider_registry.replace(definition, adapter)


async def snapshot_with_model_discovery(provider_id: str, model_id: str | None) -> ProviderSnapshot:
    # A saved catalog-external built-in model may be used before the menu has loaded.
    try:
        return provider_registry.snapshot(provider_id, model_id)
    except ModelUnavailableError:
        snapshot = provider_registry.snapshot(provider_id, model_id, allow_unavailable=True)
        if not model_catalog.needs_discovery(provider_id, snapshot.model_id):
            raise
    try:
        await reconciled_models(provider_id)
    except (DiscoveryRefused, DiscoveryFailed):
        # The catalog's own availability check answers below.
        pass
    return provider_registry.snapshot(provider_id, model_id)
