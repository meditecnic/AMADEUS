"""Secret-free provider metadata and write-only credential endpoints."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import aclosing
from dataclasses import replace
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr

from app.db import (
    ProviderConfiguration,
    SelectorAdmission,
    restore_provider_configuration,
    provider_visible_models,
    get_provider_configuration,
    list_provider_configurations,
    save_provider_configuration,
    soft_disable_provider_configuration,
    touch_provider_configuration_version,
    update_provider_selector_admission,
)
from app.services.credentials import credential_store
from app.services.model_catalog import (
    ModelUnavailableError,
    is_user_custom_provider,
    model_catalog,
)
from app.services.provider_adapters import ProviderRequestError
from app.services.provider_registry import (
    ProviderAdapter,
    ProviderDefinition,
    ProviderSnapshot,
    ProviderTask,
)
from app.services.public_model_catalog import refresh_catalog
from app.services.provider_runtime import (
    configure_custom_provider,
    is_custom_profile_id,
    new_custom_provider_id,
    normalize_custom_base_url,
    prepare_custom_provider_settings,
    provider_model_cache,
    provider_registry,
    unregister_custom_provider,
)


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/providers", tags=["providers"])


class CredentialUpdate(BaseModel):
    api_key: SecretStr


class ChatCheckRequest(BaseModel):
    model_id: str = Field(min_length=1, max_length=200)


class CustomProviderConfiguration(BaseModel):
    base_url: str
    default_model: str = ""
    display_name: str | None = None


class CustomProfileCreate(BaseModel):
    catalog_id: str | None = None
    display_name: str = Field(min_length=1, max_length=80)
    base_url: str
    default_model: str = ""


class CustomProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = None
    default_model: str | None = None
    selector_admission: SelectorAdmission | None = None
    expected_configuration_version: str | None = Field(default=None, min_length=1)


def _definition(provider_id: str):
    try:
        return provider_registry.snapshot(provider_id, allow_unavailable=True)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _entry(provider_id: str) -> tuple[ProviderDefinition, ProviderAdapter]:
    try:
        return provider_registry.entry(provider_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _credential_configured(provider_id: str) -> bool:
    try:
        return credential_store.get(provider_id) is not None
    except ValueError:
        return False


def _provider_row(definition) -> dict[str, Any]:
    snapshot = provider_registry.snapshot(
        definition.id,
        allow_unavailable=True,
    )
    source = "user_config" if is_user_custom_provider(definition.id) else "builtin"
    base_url = str(snapshot.adapter.base_url) if definition.base_url_configurable else None
    default_model = model_catalog.request_id(definition.id, definition.default_model)
    default_capability = model_catalog.public_model(definition.id, default_model, base_url=base_url)
    catalog = model_catalog.list_provider(definition.id, base_url=base_url)
    if base_url and default_model and all(row["id"] != default_model for row in catalog):
        catalog.append(default_capability)
    return {
        "id": definition.id,
        "display_name": definition.display_name,
        "default_model": default_model,
        "source": source,
        "catalog_version": model_catalog.version,
        "catalog_verified_at": model_catalog.verified_at,
        "default_model_capability": default_capability,
        "preferred_model_id": model_catalog.preferred_id(definition.id),
        "catalog": catalog,
        "tasks": sorted(task.value for task in definition.capabilities.tasks),
        "parameters": sorted(definition.capabilities.parameters),
        "structured_output": definition.capabilities.structured_output,
        "tools": definition.capabilities.tools,
        "model_discovery": definition.capabilities.model_discovery,
        "base_url_configurable": definition.base_url_configurable,
        "configured": _credential_configured(definition.id),
        "credential_required": definition.credential_required,
        "base_url": base_url,
        "enabled": True,
        "selector_admission": "admitted",
        "configuration_version": None,
        "catalog_id": None,
    }


def _clear_runtime_surfaces(provider_id: str) -> None:
    """Unregister first so cache/catalog cleanup cannot block fail-closed revoke."""
    unregister_custom_provider(provider_id)
    try:
        provider_model_cache.clear(provider_id)
    except Exception:
        pass
    try:
        model_catalog.clear_discovery(provider_id)
    except Exception:
        pass


async def _activate_custom_profile(
    settings: dict[str, str],
    *,
    initial_admission: SelectorAdmission = "admitted",
    catalog_id: str | None = None,
) -> ProviderConfiguration:
    """Fail-closed two-phase: durable disabled → register runtime → durable enabled.

    On any failure after the first durable write, the row remains disabled and
    runtime is cleared. Compensation failures are not silently ignored into an
    enabled+unregistered ghost state.
    """
    provider_id = settings["provider_id"]
    await save_provider_configuration(
        provider_id,
        base_url=settings["base_url"],
        default_model=settings["default_model"],
        display_name=settings["display_name"],
        enabled=False,
        initial_admission=initial_admission,
        catalog_id=catalog_id,
    )
    try:
        configure_custom_provider(
            provider_id=provider_id,
            base_url=settings["base_url"],
            default_model=settings["default_model"],
            display_name=settings["display_name"],
        )
    except Exception as reg_exc:
        _clear_runtime_surfaces(provider_id)
        try:
            await soft_disable_provider_configuration(
                provider_id,
                base_url=settings["base_url"],
                default_model=settings["default_model"],
                display_name=settings["display_name"],
            )
        except Exception as compensate_exc:
            _clear_runtime_surfaces(provider_id)
            raise RuntimeError(
                f"provider_register_failed; durable disable compensate failed: {compensate_exc}"
            ) from compensate_exc
        raise reg_exc

    try:
        enabled = await save_provider_configuration(
            provider_id,
            base_url=settings["base_url"],
            default_model=settings["default_model"],
            display_name=settings["display_name"],
            enabled=True,
        )
    except Exception as enable_exc:
        _clear_runtime_surfaces(provider_id)
        try:
            await soft_disable_provider_configuration(
                provider_id,
                base_url=settings["base_url"],
                default_model=settings["default_model"],
                display_name=settings["display_name"],
            )
        except Exception as compensate_exc:
            _clear_runtime_surfaces(provider_id)
            raise RuntimeError(
                f"provider_enable_failed; durable disable compensate failed: {compensate_exc}"
            ) from compensate_exc
        raise enable_exc

    try:
        provider_model_cache.clear(provider_id)
    except Exception:
        pass
    try:
        model_catalog.clear_discovery(provider_id)
    except Exception:
        pass
    return enabled


@router.get("")
async def list_providers():
    rows = [_provider_row(definition) for definition in provider_registry.list_definitions()]
    # Surface soft-disabled custom profiles so the UI can mark historical targets.
    known_ids = {row["id"] for row in rows}
    by_id = {row["id"]: row for row in rows}
    for config in await list_provider_configurations(include_disabled=True):
        provider_id = str(config["provider_id"])
        if provider_id in known_ids:
            by_id[provider_id].update({
                "selector_admission": config["selector_admission"],
                "configuration_version": config["configuration_version"],
                "catalog_id": config.get("catalog_id"),
            })
            continue
        if bool(config.get("enabled")):
            continue
        rows.append(
            {
                "id": provider_id,
                "display_name": str(config.get("display_name") or provider_id),
                "default_model": str(config.get("default_model") or ""),
                "source": "user_config",
                "catalog_version": model_catalog.version,
                "catalog_verified_at": model_catalog.verified_at,
                "default_model_capability": {
                    "id": str(config.get("default_model") or "unavailable"),
                    "display_name": str(config.get("default_model") or "unavailable"),
                    "lifecycle": "unavailable",
                    "callable": False,
                    "source": "dynamic",
                    "thinking_control": None,
                },
                "tasks": [],
                "parameters": [],
                "structured_output": False,
                "tools": False,
                "model_discovery": False,
                "base_url_configurable": True,
                "configured": _credential_configured(provider_id),
                "credential_required": False,
                "base_url": str(config.get("base_url") or ""),
                "enabled": False,
                "selector_admission": config["selector_admission"],
                "configuration_version": config["configuration_version"],
                "catalog_id": config.get("catalog_id"),
            }
        )
    for row in rows:
        row["visible_models"] = await provider_visible_models(row["id"])
    return rows


class ProviderSettings(BaseModel):
    visible_models: list[str] = Field(max_length=1000)


@router.patch("/{provider_id}/settings")
async def update_provider_settings(provider_id: str, body: ProviderSettings):
    _definition(provider_id)
    return {"provider_id": provider_id,
            "visible_models": await provider_visible_models(provider_id, body.visible_models)}


def _custom_profile_response(saved: ProviderConfiguration) -> dict[str, object]:
    return {
        "provider_id": saved["provider_id"],
        "catalog_id": saved.get("catalog_id"),
        "display_name": saved["display_name"],
        "base_url": saved["base_url"],
        "default_model": saved["default_model"],
        "enabled": bool(saved.get("enabled")),
        "created_at_utc": saved["created_at_utc"],
        "selector_admission": saved["selector_admission"],
        "configuration_version": saved["configuration_version"],
        "source": "user_config",
    }


class ProviderConnect(BaseModel):
    base_url: str | None = None
    provider_id: str | None = None
    api_key: SecretStr | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=80)
    catalog_id: str | None = None


_connect_lock = asyncio.Lock()


@router.post("/connect")
async def connect_provider(body: ProviderConnect):
    async with _connect_lock:
        return await _connect_provider(body)


async def _connect_provider(body: ProviderConnect):
    if body.display_name is not None and not body.display_name.strip():
        raise HTTPException(422, detail={"code": "invalid_provider_configuration", "step": "save"})
    is_builtin_id = body.provider_id in {"deepseek", "glm", "openai", "gemini"}
    is_custom_id = bool(
        body.provider_id
        and body.provider_id != "custom"
        and is_custom_profile_id(body.provider_id)
    )
    if bool(body.base_url) == bool(body.provider_id) or (
        body.provider_id and not (is_builtin_id or is_custom_id)
    ):
        raise HTTPException(422, detail={"code": "invalid_provider_configuration", "step": "save"})
    builtin_definition: ProviderDefinition | None = None
    builtin_adapter: ProviderAdapter | None = None
    try:
        if body.base_url:
            base_url = normalize_custom_base_url(body.base_url)
            rows = [row for row in await list_provider_configurations(enabled_only=True)
                    if is_custom_profile_id(str(row["provider_id"])) and row["base_url"] == base_url]
            # Same address and same label is the same connection. A label also adopts an unlabelled profile at
            # the address (made before labels existed); no label never takes over a labelled one.
            existing = next((row for row in rows if row.get("catalog_id") == body.catalog_id), None)
            if existing is None and body.catalog_id is not None:
                existing = next((row for row in rows if row.get("catalog_id") is None), None)
            provider_id = str(existing["provider_id"]) if existing else new_custom_provider_id()
        elif is_custom_id:
            existing = await get_provider_configuration(str(body.provider_id))
            if existing is None or not existing.get("enabled"):
                raise HTTPException(422, detail={"code": "invalid_provider_configuration", "step": "save"})
            provider_id = str(existing["provider_id"])
            base_url = str(existing["base_url"])
        else:
            provider_id = str(body.provider_id)
            builtin_definition, builtin_adapter = _entry(provider_id)
            base_url = str(builtin_adapter.base_url)
            existing = await get_provider_configuration(provider_id)
        definitions = {definition.id: definition for definition in provider_registry.list_definitions()}
        old_definition = definitions.get(provider_id)
        old_adapter = _definition(provider_id).adapter if old_definition else None
        old_key = credential_store.get(provider_id)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "invalid_provider_configuration", "step": "save"}) from exc
    except Exception as exc:
        raise _request_failure(exc, step="save") from exc

    step = "save"
    try:
        keep_selection = body.model_id is None and existing is not None and bool(existing["default_model"])
        model = (
            str(existing["default_model"])
            if keep_selection and existing is not None
            else (body.model_id or "").strip()
        )
        if builtin_definition is not None and existing is None and body.model_id is None:
            model = builtin_definition.default_model
        if body.model_id is not None and not model:
            raise HTTPException(422, detail={"code": "model_id_required"})
        if builtin_definition is None or builtin_adapter is None:
            settings = prepare_custom_provider_settings(
                provider_id=provider_id, base_url=base_url, default_model=model,
                display_name=body.display_name or (existing["display_name"] if existing is not None else None),
            )
            catalog_id = (
                body.catalog_id
                if body.catalog_id is not None
                else (existing.get("catalog_id") if existing is not None else None)
            )
            saved = await _activate_custom_profile(
                settings, initial_admission="pending", catalog_id=catalog_id,
            )
        else:
            saved = await save_provider_configuration(
                provider_id, base_url=base_url, default_model=model,
                display_name=body.display_name or builtin_definition.display_name,
                initial_admission="pending", catalog_id=body.catalog_id,
            )
            provider_registry.replace(replace(builtin_definition, default_model=model), builtin_adapter)
        # Replacing a key without selecting a model preserves the old admission.
        if not keep_selection:
            saved = await update_provider_selector_admission(provider_id, "pending", saved["configuration_version"])
            if saved is None:
                raise HTTPException(409, detail={"code": "configuration_changed"})
        if body.api_key is not None:
            credential_store.set(provider_id, body.api_key.get_secret_value())
        provider_model_cache.clear(provider_id)
        model_catalog.clear_discovery(provider_id)
        step = "list"
        # Connect must prove live discovery; stale UI cache is not a success.
        # A service without a model list (its /models answers 404, or the adapter has no listing) still
        # connects: the model is typed by hand and the chat check proves the address and the key.
        models: list[str] = []
        models_listed = True
        try:
            result = await _discover_models(provider_id, refresh=True, allow_stale=False)
        except HTTPException as exc:
            code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
            if code not in {"model_list_not_found", "model_discovery_unsupported"}:
                raise
            models_listed = False
        else:
            model_catalog.reconcile(provider_id, result.models, result.metadata)
            models = list(result.models)
        # A newly added built-in key may be restricted to models other than the default.
        # Return the list for the existing picker without changing the built-in default.
        implicit_builtin_default_missing = (
            is_builtin_id and existing is None and body.model_id is None and models_listed
            and not model_catalog.public_model(provider_id, model)["callable"]
        )
        if implicit_builtin_default_missing:
            model = ""
        # A new key with nothing to prove it against (no list was read) says one sentence with the kept model,
        # so a key the service refuses never replaces one that works. The model and its admission stay as they are.
        verify_kept = keep_selection and not models_listed and body.api_key is not None
        checked = bool(model) and (not keep_selection or verify_kept)
        if checked:
            step = "check"
            await check_selected_model_chat(provider_id, ChatCheckRequest(model_id=model))
            if not keep_selection:
                saved = await update_provider_selector_admission(provider_id, "admitted", saved["configuration_version"])
                if saved is None:
                    raise HTTPException(409, detail={"code": "configuration_changed"})
        code = "ok" if checked else ("not_checked" if keep_selection else "model_selection_required")
        return {"provider_id": provider_id, "models": models, "models_listed": models_listed, "model_id": model or None,
                "check": {"ok": checked, "code": code},
                "configuration_version": saved["configuration_version"]}
    except Exception as exc:
        # Both phases restore the exact previous row, key and runtime. In phase
        # two that previous row is the pending profile with an empty model.
        provider_registry.unregister(provider_id)
        try:
            await restore_provider_configuration(provider_id, existing)
        finally:
            if credential_store.get(provider_id) != old_key:
                if old_key is None:
                    credential_store.delete(provider_id)
                else:
                    credential_store.set(provider_id, old_key)
            if old_definition is not None and old_adapter is not None:
                provider_registry.upsert(old_definition, old_adapter)
            provider_model_cache.clear(provider_id)
            model_catalog.clear_discovery(provider_id)
        failure = exc if isinstance(exc, HTTPException) else _request_failure(exc)
        detail = failure.detail if isinstance(failure.detail, dict) else {"code": "provider_unavailable"}
        raise HTTPException(failure.status_code, detail={**detail, "step": step}) from exc


@router.post("/custom-profiles")
async def create_custom_profile(body: CustomProfileCreate):
    provider_id = new_custom_provider_id()
    try:
        settings = prepare_custom_provider_settings(
            provider_id=provider_id,
            base_url=body.base_url,
            default_model=body.default_model,
            display_name=body.display_name,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_provider_configuration", "message": str(exc)},
        ) from exc
    try:
        saved = await _activate_custom_profile(
            settings, initial_admission="pending", catalog_id=body.catalog_id,
        )
    except Exception as exc:
        # Type only: provider/DB error text can contain request data or paths.
        logger.warning("Custom provider creation failed (%s)", type(exc).__name__)
        code = (
            "provider_register_failed"
            if "register" in str(exc).lower() or "adapter" in str(exc).lower()
            else "provider_persist_failed"
        )
        if isinstance(exc, RuntimeError) and "register" in str(exc):
            code = "provider_register_failed"
        # Best-effort: ensure not left registered.
        _clear_runtime_surfaces(provider_id)
        message = (
            "Provider registration failed"
            if code == "provider_register_failed"
            else "Provider persistence failed"
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": code,
                "message": str(exc) if isinstance(exc, ProviderRequestError) else message,
            },
        ) from exc
    return _custom_profile_response(saved)


@router.patch("/custom-profiles/{provider_id}")
async def update_custom_profile(provider_id: str, body: CustomProfileUpdate):
    if not is_custom_profile_id(provider_id):
        raise HTTPException(status_code=404, detail="unknown custom profile")
    existing = await get_provider_configuration(provider_id)
    if existing is not None and not bool(existing.get("enabled")):
        raise HTTPException(status_code=404, detail="custom profile is unavailable")
    if existing is None and provider_id != "custom":
        raise HTTPException(status_code=404, detail="custom profile is unavailable")

    admission_fields = {"selector_admission", "expected_configuration_version"}
    if body.model_fields_set & admission_fields:
        if (
            body.selector_admission is None
            or body.expected_configuration_version is None
            or body.model_fields_set - admission_fields
        ):
            raise HTTPException(status_code=422, detail={
                "code": "invalid_provider_configuration",
                "message": "准入更新须同时提供准入值和期望配置版本，配置字段须单独保存。",
            })
        saved = await update_provider_selector_admission(
            provider_id, body.selector_admission, body.expected_configuration_version,
        )
        if saved is None:
            raise HTTPException(status_code=409, detail={
                "code": "configuration_changed",
                "message": "接入配置已变化，请刷新后重新检查。",
            })
        return _custom_profile_response(saved)

    # Resolve previous values from DB first, then live registry only as fallback.
    try:
        if existing is not None:
            prior_base = str(existing["base_url"])
            prior_model = str(existing["default_model"])
            prior_name = str(existing.get("display_name") or "")
        else:
            current = provider_registry.snapshot(provider_id, allow_unavailable=True)
            prior_base = str(current.adapter.base_url)
            prior_model = current.model_id
            prior_name = next(
                (
                    definition.display_name
                    for definition in provider_registry.list_definitions()
                    if definition.id == provider_id
                ),
                "OpenAI-compatible",
            )
        settings = prepare_custom_provider_settings(
            provider_id=provider_id,
            base_url=body.base_url or prior_base,
            default_model=prior_model if body.default_model is None else body.default_model,
            display_name=body.display_name or prior_name,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_provider_configuration", "message": str(exc)},
        ) from exc

    try:
        saved = await _activate_custom_profile(settings)
    except Exception as exc:
        logger.warning("Custom provider update failed (%s)", type(exc).__name__)
        _clear_runtime_surfaces(provider_id)
        raise HTTPException(
            status_code=500,
            detail={
                "code": "provider_register_failed",
                "message": (
                    str(exc) if isinstance(exc, ProviderRequestError)
                    else "Provider registration failed"
                ),
            },
        ) from exc
    return _custom_profile_response(saved)


@router.delete("/custom-profiles/{provider_id}")
async def delete_custom_profile(provider_id: str):
    """Soft-disable: persist enabled=0 first, then drop runtime, then credentials."""
    if not is_custom_profile_id(provider_id):
        raise HTTPException(status_code=404, detail="unknown custom profile")

    existing = await get_provider_configuration(provider_id)
    if existing is None and provider_id != "custom":
        raise HTTPException(status_code=404, detail="unknown custom profile")

    # Resolve defaults for stub insert when legacy custom has no DB row yet.
    base_url = None
    default_model = None
    display_name = None
    if existing is not None:
        base_url = str(existing["base_url"])
        default_model = str(existing["default_model"])
        display_name = str(existing.get("display_name") or "") or None
    else:
        try:
            snap = provider_registry.snapshot(provider_id, allow_unavailable=True)
            base_url = str(snap.adapter.base_url)
            default_model = snap.model_id
            display_name = next(
                (
                    definition.display_name
                    for definition in provider_registry.list_definitions()
                    if definition.id == provider_id
                ),
                "OpenAI-compatible",
            )
        except KeyError:
            base_url = "http://127.0.0.1:1234/v1"
            default_model = "local-model"
            display_name = "OpenAI-compatible"

    try:
        await soft_disable_provider_configuration(
            provider_id,
            base_url=base_url,
            default_model=default_model,
            display_name=display_name,
        )
    except Exception as exc:
        logger.warning("Custom provider disable failed (%s)", type(exc).__name__)
        # Must not report success or leave DB enabled while claiming disabled.
        raise HTTPException(
            status_code=500,
            detail={
                "code": "provider_disable_failed",
                "message": (
                    str(exc) if isinstance(exc, ProviderRequestError)
                    else "Provider disable failed"
                ),
            },
        ) from exc

    # Runtime becomes non-callable only after durable disable succeeds.
    _clear_runtime_surfaces(provider_id)

    configured = False
    try:
        credential_store.delete(provider_id)
        configured = credential_store.get(provider_id) is not None
    except Exception:
        # Profile remains non-callable; client may retry DELETE to clear credentials.
        try:
            configured = credential_store.get(provider_id) is not None
        except Exception:
            configured = True

    return {
        "provider_id": provider_id,
        "enabled": False,
        "configured": configured,
    }


@router.patch("/custom/configuration")
async def update_custom_provider_configuration(update: CustomProviderConfiguration):
    """Legacy singleton path — still writes the `custom` row."""
    try:
        settings = prepare_custom_provider_settings(
            base_url=update.base_url,
            default_model=update.default_model,
            display_name=update.display_name,
            provider_id="custom",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_provider_configuration", "message": str(exc)},
        ) from exc
    try:
        saved = await _activate_custom_profile(settings)
    except Exception as exc:
        logger.warning("Custom provider configuration failed (%s)", type(exc).__name__)
        _clear_runtime_surfaces("custom")
        raise HTTPException(
            status_code=500,
            detail={
                "code": "provider_register_failed",
                "message": (
                    str(exc) if isinstance(exc, ProviderRequestError)
                    else "Provider registration failed"
                ),
            },
        ) from exc
    return {
        "provider_id": "custom",
        "base_url": saved["base_url"],
        "default_model": saved["default_model"],
        "display_name": saved["display_name"],
        "enabled": bool(saved.get("enabled")),
        "created_at_utc": saved.get("created_at_utc"),
        "selector_admission": saved["selector_admission"],
        "configuration_version": saved["configuration_version"],
    }


@router.post("/{provider_id}/credentials")
async def save_provider_credential(provider_id: str, update: CredentialUpdate):
    _definition(provider_id)
    if is_custom_profile_id(provider_id):
        await touch_provider_configuration_version(provider_id)
    credential_store.set(provider_id, update.api_key.get_secret_value())
    provider_model_cache.clear(provider_id)
    model_catalog.clear_discovery(provider_id)
    return {"provider_id": provider_id, "configured": True}


@router.delete("/{provider_id}/credentials")
async def delete_provider_credential(provider_id: str):
    _definition(provider_id)
    if is_custom_profile_id(provider_id):
        await touch_provider_configuration_version(provider_id)
    credential_store.delete(provider_id)
    provider_model_cache.clear(provider_id)
    model_catalog.clear_discovery(provider_id)
    return {"provider_id": provider_id, "configured": False}


def _request_failure(
    exc: Exception, *, listing: bool = False, step: str | None = None
) -> HTTPException:
    """Map upstream failures to fixed, credential-free UI reasons.

    While listing models, an HTTP 404 from the service means it has no model list (the address answered);
    anywhere else, and for a host that cannot be reached, it is the address.
    """
    status = getattr(exc, "status_code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    if status in {401, 403}:
        status, code = 401, "credential_rejected"
    elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        status, code = 504, "discovery_timeout"
    elif listing and status == 404:
        status, code = 502, "model_list_not_found"
    elif status == 404 or isinstance(exc, httpx.ConnectError):
        status, code = 502, "address_unreachable"
    elif status == 429:
        status, code = 429, "rate_limited"
    elif status == 402:
        status, code = 402, "insufficient_balance"
    else:
        status, code = 502, "provider_unavailable"
    detail: dict[str, str] = {"code": code}
    if step is not None:
        detail["step"] = step
    return HTTPException(status_code=status, detail=detail)


async def _discover_models(provider_id: str, *, refresh: bool, allow_stale: bool = True):
    snapshot = _definition(provider_id)
    if (
        ProviderTask.MODELS not in snapshot.capabilities.tasks
        or not snapshot.capabilities.model_discovery
    ):
        raise HTTPException(
            status_code=400,
            detail={"code": "model_discovery_unsupported"},
        )
    secret = credential_store.get(provider_id)
    if snapshot.credential_required and not secret:
        raise HTTPException(
            status_code=409,
            detail={"code": "credential_missing"},
        )
    method = getattr(snapshot.adapter, "list_models", None)
    if method is None:
        raise HTTPException(
            status_code=500,
            detail={"code": "adapter_contract_error"},
        )

    async def load() -> list[str | dict[str, Any]]:
        models = await method(api_key=secret)
        # A response from an in-flight discovery must not repopulate the old
        # model list after a connection changes credential or address.
        ensure_current_configuration()
        return models

    def ensure_current_configuration() -> None:
        if (
            credential_store.get(provider_id) != secret
            or (snapshot.base_url_configurable and _definition(provider_id).adapter is not snapshot.adapter)
        ):
            raise HTTPException(409, detail={"code": "configuration_changed"})

    try:
        result = await provider_model_cache.get(
            provider_id,
            load,
            refresh=refresh,
        )
        ensure_current_configuration()
        return result
    except HTTPException:
        raise
    except Exception as exc:
        ensure_current_configuration()
        stale = provider_model_cache.peek(provider_id)
        if allow_stale and stale is not None:
            return stale
        raise _request_failure(exc, listing=True) from exc


@router.post("/model-catalog/refresh")
async def refresh_public_model_catalog():
    definitions = provider_registry.list_definitions()
    active_providers = {
        item.id for item in definitions
        if not item.base_url_configurable and _credential_configured(item.id)
    }
    active_endpoints = {
        str(row["base_url"]) for row in await list_provider_configurations(enabled_only=True)
    }
    if any(item.id == "custom" for item in definitions) and (
        _credential_configured("custom") or provider_model_cache.peek("custom") is not None
        or os.getenv("AMADEUS_CUSTOM_PROVIDER_BASE_URL")
    ):
        active_endpoints.add(str(_definition("custom").adapter.base_url))
    try:
        catalog = await refresh_catalog(active_providers, active_endpoints)
    except (httpx.HTTPError, TimeoutError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, detail={"code": "model_catalog_refresh_failed"}) from None
    return {"catalog_version": catalog.version, "catalog_verified_at": catalog.verified_at}


@router.get("/{provider_id}/models")
async def list_provider_models(provider_id: str, refresh: bool = False):
    result = await _discover_models(provider_id, refresh=refresh)
    snapshot = _definition(provider_id)
    catalog = model_catalog.reconcile(
        provider_id,
        result.models,
        result.metadata,
        base_url=str(snapshot.adapter.base_url) if snapshot.base_url_configurable else None,
    )
    id_only = bool(catalog) and all(
        row.get("display_source") == "request_id" for row in catalog
    )
    if result.stale:
        discovery_status = "failed_using_cache"
    elif result.cache_hit:
        discovery_status = "cache"
    else:
        discovery_status = "live"
    return {
        "provider_id": provider_id,
        "models": list(result.models),
        "catalog_version": model_catalog.version,
        "catalog_verified_at": model_catalog.verified_at,
        "catalog": catalog,
        "cache_hit": result.cache_hit,
        "discovery_status": discovery_status,
        "preferred_model_id": model_catalog.preferred_id(provider_id),
        "id_only": id_only,
    }


@router.post("/{provider_id}/test")
async def test_provider(provider_id: str):
    result = await _discover_models(provider_id, refresh=True)
    return {
        "provider_id": provider_id,
        "ok": True,
        "model_count": len(result.models),
    }


async def snapshot_with_model_discovery(provider_id: str, model_id: str | None) -> ProviderSnapshot:
    # A saved catalog-external built-in model may be used before the menu has loaded.
    try:
        return provider_registry.snapshot(provider_id, model_id)
    except ModelUnavailableError:
        snapshot = provider_registry.snapshot(provider_id, model_id, allow_unavailable=True)
        if not model_catalog.needs_discovery(provider_id, snapshot.model_id):
            raise
    try:
        await list_provider_models(provider_id)
    except HTTPException:
        # Fall through to the catalog's availability check on discovery failure.
        pass
    return provider_registry.snapshot(provider_id, model_id)


@router.post("/{provider_id}/chat-check")
async def check_selected_model_chat(provider_id: str, request: ChatCheckRequest):
    model_id = request.model_id.strip()
    if not model_id:
        raise HTTPException(status_code=422, detail={"code": "model_id_required"})
    try:
        snapshot = (await snapshot_with_model_discovery(provider_id, model_id)).require(ProviderTask.CHAT)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "provider_not_found"}) from exc
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=409, detail={"code": "model_unavailable"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "chat_unsupported"}) from exc

    secret = credential_store.get(provider_id)
    if snapshot.credential_required and not secret:
        raise HTTPException(status_code=409, detail={"code": "credential_missing"})

    control = model_catalog.control_for(
        snapshot.provider_id, snapshot.model_id, getattr(snapshot.adapter, "base_url", None),
    )
    answered = False
    try:
        stream = snapshot.adapter.get_chat_stream(
            active_history=[{"role": "user", "content": "Reply OK."}],
            api_key=secret,
            model=model_id,
            reasoning_effort=control.options[0][0] if control is not None else None,
            isolated=True,
            max_output_tokens=512,
        )
        async with asyncio.timeout(20):
            async with aclosing(stream):
                async for chunk in stream:
                    if str(chunk.get("content") or "").strip():
                        answered = True
                        break
    except Exception as exc:
        raise _request_failure(exc) from exc

    if not answered:
        raise HTTPException(status_code=502, detail={"code": "empty_response"})
    try:
        current = provider_registry.snapshot(provider_id, model_id)
        unchanged = current.adapter is snapshot.adapter and credential_store.get(
            provider_id
        ) == secret
    except (KeyError, ModelUnavailableError):
        unchanged = False
    if not unchanged:
        raise HTTPException(status_code=409, detail={"code": "configuration_changed"})
    return {"provider_id": provider_id, "model_id": model_id, "ok": True}
