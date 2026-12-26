"""Application provider registry and built-in adapter registration."""

from __future__ import annotations

from dataclasses import replace
import os
import re
import uuid
from urllib.parse import urlsplit, urlunsplit

from app.services.chatgpt_account import chatgpt_account
from app.services.chatgpt_plan import ChatGPTPlanAdapter
from app.services.deepseek import DeepSeekService
from app.services.model_catalog import is_user_custom_provider, model_catalog, supports_custom_reasoning
from app.services.provider_adapters import (
    GeminiAdapter,
    OpenAICompatibleAdapter,
    OpenAIResponsesAdapter,
)
from app.services.provider_registry import (
    ProviderCapabilities,
    ProviderDefinition,
    ProviderModelCache,
    ProviderRegistry,
    ProviderTask,
)


deepseek_service = DeepSeekService()
provider_registry = ProviderRegistry(model_catalog=model_catalog)
provider_model_cache = ProviderModelCache()
provider_registry.register(
    ProviderDefinition(
        id="deepseek",
        display_name="DeepSeek",
        default_model=deepseek_service.model,
        capabilities=ProviderCapabilities(
            tasks=frozenset(
                {
                    ProviderTask.CHAT,
                    ProviderTask.TRANSLATION,
                    ProviderTask.MEMORY,
                    ProviderTask.COMPRESSION,
                    ProviderTask.TITLE,
                    ProviderTask.MODELS,
                }
            ),
            parameters=frozenset(
                {"temperature", "tools", "tool_choice", "reasoning_effort"}
            ),
            structured_output=True,
            tools=True,
            model_discovery=True,
        ),
    ),
    deepseek_service,
)


_CUSTOM_PROFILE_ID_RE = re.compile(
    r"^custom:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _compatible_capabilities(*, reasoning: bool = False) -> ProviderCapabilities:
    parameters = {"temperature", "tools", "tool_choice"}
    if reasoning:
        parameters.add("reasoning_effort")
    return ProviderCapabilities(
        tasks=frozenset(
            {
                ProviderTask.CHAT,
                ProviderTask.TRANSLATION,
                ProviderTask.MEMORY,
                ProviderTask.COMPRESSION,
                ProviderTask.TITLE,
                ProviderTask.MODELS,
            }
        ),
        parameters=frozenset(parameters),
        structured_output=True,
        tools=True,
        model_discovery=True,
    )


def normalize_custom_base_url(value: str) -> str:
    parsed = urlsplit(value.strip().rstrip("/"))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("custom base URL must be a credential-free HTTP(S) endpoint")
    path = parsed.path.rstrip("/")
    suffix = "/chat/completions"
    if path.lower().endswith(suffix):
        path = path[:-len(suffix)].rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), path, "", ""))


def normalize_custom_display_name(value: str) -> str:
    name = (value or "").strip()
    if not name or len(name) > 80:
        raise ValueError("custom display name must be 1–80 characters")
    return name


def normalize_custom_default_model(value: str) -> str:
    model = (value or "").strip()
    if len(model) > 200:
        raise ValueError("custom default model must be at most 200 characters")
    return model


def new_custom_provider_id() -> str:
    return f"custom:{uuid.uuid4()}"


def is_custom_profile_id(provider_id: str) -> bool:
    return provider_id == "custom" or bool(_CUSTOM_PROFILE_ID_RE.match(provider_id))


def _register_compatible(
    *,
    provider_id: str,
    display_name: str,
    base_url: str,
    default_model: str,
    base_url_configurable: bool = False,
    credential_required: bool = True,
    reasoning: bool = False,
) -> None:
    adapter = OpenAICompatibleAdapter(
        provider_id=provider_id,
        base_url=base_url,
        default_model=default_model,
        message_builder=deepseek_service.build_persona_messages,
        credential_required=credential_required,
    )
    provider_registry.register(
        ProviderDefinition(
            id=provider_id,
            display_name=display_name,
            default_model=default_model,
            capabilities=_compatible_capabilities(reasoning=reasoning),
            base_url_configurable=base_url_configurable,
            credential_required=credential_required,
        ),
        adapter,
    )


def custom_provider_settings(provider_id: str = "custom") -> dict[str, str]:
    snapshot = provider_registry.snapshot(provider_id, allow_unavailable=True)
    display_name = next(
        (
            definition.display_name
            for definition in provider_registry.list_definitions()
            if definition.id == provider_id
        ),
        provider_id,
    )
    return {
        "base_url": str(snapshot.adapter.base_url),
        "default_model": snapshot.model_id,
        "display_name": display_name,
    }


def prepare_custom_provider_settings(
    *,
    base_url: str,
    default_model: str,
    display_name: str | None = None,
    provider_id: str = "custom",
) -> dict[str, str]:
    """Normalize inputs without mutating the live registry (no ghost config)."""
    if not is_custom_profile_id(provider_id):
        raise ValueError("invalid custom provider id")
    normalized_url = normalize_custom_base_url(base_url)
    normalized_model = normalize_custom_default_model(default_model)
    if provider_id == "custom":
        name = normalize_custom_display_name(display_name or "OpenAI-compatible")
    else:
        name = normalize_custom_display_name(
            display_name or f"OpenAI-compatible {provider_id.split(':', 1)[-1][:8]}"
        )
    return {
        "provider_id": provider_id,
        "base_url": normalized_url,
        "default_model": normalized_model,
        "display_name": name,
    }


def configure_custom_provider(
    *,
    base_url: str,
    default_model: str,
    display_name: str | None = None,
    provider_id: str = "custom",
) -> dict[str, str]:
    """Register or replace one OpenAI-compatible profile in the live registry."""
    settings = prepare_custom_provider_settings(
        provider_id=provider_id,
        base_url=base_url,
        default_model=default_model,
        display_name=display_name,
    )
    adapter = OpenAICompatibleAdapter(
        provider_id=settings["provider_id"],
        base_url=settings["base_url"],
        default_model=settings["default_model"],
        message_builder=deepseek_service.build_persona_messages,
        credential_required=False,
    )
    definition = ProviderDefinition(
        id=settings["provider_id"],
        display_name=settings["display_name"],
        default_model=settings["default_model"],
        capabilities=_compatible_capabilities(reasoning=supports_custom_reasoning(adapter.base_url)),
        base_url_configurable=True,
        credential_required=False,
    )
    if any(item.id == settings["provider_id"] for item in provider_registry.list_definitions()):
        previous = provider_registry.snapshot(definition.id, allow_unavailable=True)
        provider_registry.replace(definition, adapter)
        if previous.adapter.base_url != adapter.base_url:
            provider_model_cache.clear(definition.id)
            model_catalog.clear_discovery(definition.id)
    else:
        provider_registry.upsert(definition, adapter)
    return settings


def unregister_custom_provider(provider_id: str) -> None:
    """Remove a custom profile from the live registry. Never re-registers defaults."""
    if is_custom_profile_id(provider_id):
        provider_registry.unregister(provider_id)


def ensure_default_custom_singleton() -> None:
    """Bootstrap-only: register legacy custom when no persisted custom row exists."""
    if any(item.id == "custom" for item in provider_registry.list_definitions()):
        return
    configure_custom_provider(
        provider_id="custom",
        base_url=os.getenv(
            "AMADEUS_CUSTOM_PROVIDER_BASE_URL",
            "http://127.0.0.1:1234/v1",
        ),
        default_model=os.getenv("AMADEUS_CUSTOM_PROVIDER_MODEL", "local-model"),
        display_name="OpenAI-compatible",
    )


_KIMI_CODE_ENDPOINTS = frozenset({
    "https://api.kimi.com/coding/v1",
    "https://api.kimi.ai/coding/v1",
})
_RETIRING_KIMI_CODE_MODELS = frozenset({"k3", "k3-256k"})
_KIMI_CODE_REPLACEMENT = "k3.1-pro"


async def restore_custom_provider_configuration() -> None:
    from app.db import (
        list_provider_configurations,
        migrate_provider_models,
        save_provider_configuration,
    )

    rows = await list_provider_configurations(include_disabled=True)
    enabled_ids: set[str] = set()
    kimi_code_ids: set[str] = set()
    has_custom_row = False
    for row in rows:
        provider_id = str(row["provider_id"])
        if not is_user_custom_provider(provider_id):
            for definition in provider_registry.list_definitions():
                if definition.id == provider_id:
                    adapter = provider_registry.snapshot(provider_id, allow_unavailable=True).adapter
                    model = model_catalog.request_id(provider_id, str(row["default_model"]))
                    provider_registry.replace(replace(definition, default_model=model), adapter)
                    break
            continue
        if provider_id == "custom":
            has_custom_row = True
        if not bool(row.get("enabled")):
            continue
        base_url = str(row["base_url"])
        default_model = str(row["default_model"])
        display_name = str(row.get("display_name") or "") or None
        if base_url.rstrip("/").lower() in _KIMI_CODE_ENDPOINTS:
            kimi_code_ids.add(provider_id)
            if default_model.strip() in _RETIRING_KIMI_CODE_MODELS:
                default_model = _KIMI_CODE_REPLACEMENT
                await save_provider_configuration(
                    provider_id,
                    base_url=base_url,
                    default_model=default_model,
                    display_name=display_name,
                    enabled=True,
                )
        configure_custom_provider(
            provider_id=provider_id,
            base_url=base_url,
            default_model=default_model,
            display_name=display_name,
        )
        enabled_ids.add(provider_id)

    if kimi_code_ids:
        await migrate_provider_models(
            kimi_code_ids,
            _RETIRING_KIMI_CODE_MODELS,
            _KIMI_CODE_REPLACEMENT,
        )

    # Drop any custom runtime entries that are disabled or absent from enabled set.
    for definition in list(provider_registry.list_definitions()):
        if (
            is_user_custom_provider(definition.id)
            and definition.id not in enabled_ids
        ):
            unregister_custom_provider(definition.id)
            provider_model_cache.clear(definition.id)
            model_catalog.clear_discovery(definition.id)

    # Compatibility: only when no persisted `custom` row exists at all.
    if not has_custom_row:
        ensure_default_custom_singleton()


_register_compatible(
    provider_id="glm",
    display_name="GLM",
    base_url="https://open.bigmodel.cn/api/paas/v4",
    default_model="glm-5.3",
    reasoning=True,
)
ensure_default_custom_singleton()


openai_adapter = OpenAIResponsesAdapter(
    message_builder=deepseek_service.build_persona_messages
)
provider_registry.register(
    ProviderDefinition(
        id="openai",
        display_name="OpenAI",
        default_model=openai_adapter.model,
        capabilities=ProviderCapabilities(
            tasks=frozenset(
                {
                    ProviderTask.CHAT,
                    ProviderTask.TRANSLATION,
                    ProviderTask.MEMORY,
                    ProviderTask.COMPRESSION,
                    ProviderTask.TITLE,
                    ProviderTask.MODELS,
                }
            ),
            parameters=frozenset(
                {"tools", "tool_choice", "reasoning_effort"}
            ),
            structured_output=True,
            tools=True,
            model_discovery=True,
        ),
    ),
    openai_adapter,
)

chatgpt_adapter = ChatGPTPlanAdapter(
    account=chatgpt_account, message_builder=deepseek_service.build_persona_messages,
)
provider_registry.register(
    ProviderDefinition(
        id="chatgpt",
        display_name="ChatGPT",
        default_model="",  # The first model that the account lists.
        capabilities=provider_registry.entry("openai")[0].capabilities,
    ),
    chatgpt_adapter,
)

gemini_adapter = GeminiAdapter(message_builder=deepseek_service.build_persona_messages)
provider_registry.register(
    ProviderDefinition(
        id="gemini",
        display_name="Gemini",
        default_model=gemini_adapter.model,
        capabilities=ProviderCapabilities(
            tasks=frozenset(
                {
                    ProviderTask.CHAT,
                    ProviderTask.TRANSLATION,
                    ProviderTask.MEMORY,
                    ProviderTask.COMPRESSION,
                    ProviderTask.TITLE,
                    ProviderTask.MODELS,
                }
            ),
            parameters=frozenset(
                {"tools", "tool_choice", "reasoning_effort"}
            ),
            structured_output=True,
            tools=True,
            model_discovery=True,
        ),
    ),
    gemini_adapter,
)
