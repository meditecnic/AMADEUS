"""Versioned, backend-owned model capabilities and discovery reconciliation."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import math
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from app import config
from app.services import commandcode_levels
from app.services.public_model_catalog import EFFORTS, PublicModel, catalog_endpoint, current_catalog


_LIFECYCLES = {
    "stable",
    "preview",
    "deprecated",
    "retired",
    "unavailable",
    "unverified",
}
_BLOCKED_LIFECYCLES = {"retired", "unavailable"}
_BUILTIN_DISCOVERY_PROVIDERS = {"deepseek", "glm", "openai", "gemini"}
_REQUEST_MODES = {
    "thinking_and_effort",
    "openai_reasoning_effort",
    "reasoning_effort",
    "gemini_thinking_level",
}
_COMPATIBILITY_SCOPES = {"official_direct"}
_LIVE_DISPLAY_KEYS = ("name", "display_name")
# Chat effort encodings in magpie internal/gateway/chat.go, decide.go and gemini_level_body.go @ 639629c.
_THINKING_OBJECT = ("deepseek", "zhipuai", "zai", "minimax", "moonshotai", "xiaomi")
_DIRECT_EFFORT = (
    "openai", "xai", "kimi-code-plan", "moonshotai", "minimax", "deepseek",
    "zhipuai", "zai", "xiaomi", "openrouter", "meta", "commandcode",
)
_COMMANDCODE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_REQUIRED_OPENAI = {"gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.2-sol"}
# OpenAI's model cards distinguish Responses tool support from Chat Completions.
_RESPONSES_TOOLS_ONLY = _REQUIRED_OPENAI | {"gpt-6.1-terra"}
_CHAT_TOOLS_WITHOUT_REASONING = {"gpt-6-luna", "gpt-6-sol"}
_OFF_LABELS = {"none": "OFF", "disabled": "OFF", "enabled": "ON"}


class ModelUnavailableError(ValueError):
    """A selected model is known but must not receive a paid request."""


def is_user_custom_provider(provider_id: str) -> bool:
    """Legacy `custom` plus multi-profile ids `custom:<uuid>`."""
    return provider_id == "custom" or provider_id.startswith("custom:")


def is_commandcode(base_url: str | None) -> bool:
    return bool(base_url) and catalog_endpoint(base_url.rstrip("/")) == commandcode_levels.ENDPOINT


def supports_custom_reasoning(base_url: str) -> bool:
    target = catalog_endpoint(base_url)
    if not target.lower().startswith("https://"):
        return False
    return any(endpoint == target and model.provider.startswith(_DIRECT_EFFORT)
               for (endpoint, _), model in current_catalog().endpoints.items())


@dataclass(frozen=True, slots=True)
class ModelControl:
    kind: str
    label: str
    native: bool
    default: str
    request_mode: str
    options: tuple[tuple[str, str], ...]
    aliases: tuple[tuple[str, str], ...]
    disable_with_tools: bool = False
    supports_chat_completions_tools: bool = True

    @property
    def values(self) -> frozenset[str]:
        return frozenset(value for value, _label in self.options)

    def normalize(self, raw: Any) -> str:
        if isinstance(raw, str):
            if raw in self.values:
                return raw
            return dict(self.aliases).get(raw, self.default)
        return self.default

    def public(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "native": self.native,
            "default": self.default,
            "request_mode": self.request_mode,
            "options": [
                {"value": value, "label": label}
                for value, label in self.options
            ],
            "aliases": dict(self.aliases),
        }


@dataclass(frozen=True, slots=True)
class CatalogModel:
    provider_id: str
    id: str
    display_name: str
    lifecycle: str
    context_window: int | None
    max_output_tokens: int | None
    persona_certification: str
    thinking_control: ModelControl | None
    evidence: tuple[str, ...]
    disclosed_version: str | None = None
    compatibility_of: str | None = None
    compatibility_scope: str | None = None
    preferred: bool = False
    pricing: dict[str, Any] | None = None


class ModelCatalog:
    """Static manifest plus successful live-discovery availability."""

    def __init__(self, manifest: dict[str, Any], *, use_public_catalog: bool = False) -> None:
        self._manifest = deepcopy(manifest)
        self._use_public_catalog = use_public_catalog
        self._models: dict[tuple[str, str], CatalogModel] = {}
        self._providers: dict[str, tuple[str, ...]] = {}
        self._allow_undiscovered: dict[str, bool] = {}
        self._discovered: dict[str, frozenset[str]] = {}
        self._discovered_metadata: dict[
            str,
            dict[str, dict[str, Any]],
        ] = {}
        self._validate_and_index()

    @classmethod
    def from_mapping(cls, payload: dict[str, Any]) -> "ModelCatalog":
        return cls(payload)

    @classmethod
    def load(cls, path: Path, *, use_public_catalog: bool = False) -> "ModelCatalog":
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            raise ValueError("model catalog manifest must be a JSON object")
        return cls(payload, use_public_catalog=use_public_catalog)

    @property
    def version(self) -> int:
        return int(self._manifest["version"])

    @property
    def verified_at(self) -> str:
        return str(self._manifest["verified_at"])

    @property
    def manifest(self) -> dict[str, Any]:
        return deepcopy(self._manifest)

    def _validate_and_index(self) -> None:
        if self._manifest.get("version") != 1:
            raise ValueError("unsupported model catalog version")
        if not isinstance(self._manifest.get("verified_at"), str):
            raise ValueError("model catalog verified_at is required")
        providers = self._manifest.get("providers")
        if not isinstance(providers, dict) or not providers:
            raise ValueError("model catalog providers are required")

        for provider_id, provider in providers.items():
            if not isinstance(provider_id, str) or not provider_id:
                raise ValueError("provider id must be non-empty")
            rows = provider.get("models") if isinstance(provider, dict) else None
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"provider {provider_id!r} has no models")
            allow_undiscovered = provider.get("allow_undiscovered_models", False)
            if not isinstance(allow_undiscovered, bool):
                raise ValueError(
                    "allow_undiscovered_models must be boolean"
                )
            self._allow_undiscovered[provider_id] = allow_undiscovered
            ids: list[str] = []
            preferred_count = 0
            for raw in rows:
                model = self._parse_model(provider_id, raw)
                key = (provider_id, model.id)
                if key in self._models:
                    raise ValueError(f"duplicate model catalog row: {key!r}")
                self._models[key] = model
                ids.append(model.id)
                if model.preferred:
                    preferred_count += 1
            if preferred_count > 1:
                raise ValueError(
                    f"provider {provider_id!r} has multiple preferred models"
                )
            self._providers[provider_id] = tuple(ids)
            for model_id in ids:
                model = self._models[(provider_id, model_id)]
                if model.compatibility_of is None:
                    continue
                target = self._models.get((provider_id, model.compatibility_of))
                if target is None or target.id == model.id:
                    raise ValueError(
                        f"invalid compatibility_of for {provider_id}/{model.id}"
                    )
                if is_user_custom_provider(provider_id):
                    raise ValueError(
                        "official compatibility aliases cannot be attached "
                        "to custom providers"
                    )

    @staticmethod
    def _parse_control(raw: Any) -> ModelControl | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("thinking_control must be an object or null")
        options_raw = raw.get("options")
        if not isinstance(options_raw, list) or not options_raw:
            raise ValueError("thinking_control options are required")
        options: list[tuple[str, str]] = []
        seen: set[str] = set()
        for option in options_raw:
            if not isinstance(option, dict):
                raise ValueError("thinking_control option must be an object")
            value = option.get("value")
            label = option.get("label")
            if (
                not isinstance(value, str)
                or not value
                or not isinstance(label, str)
                or not label
                or value in seen
            ):
                raise ValueError("invalid thinking_control option")
            seen.add(value)
            options.append((value, label))
        default = raw.get("default")
        request_mode = raw.get("request_mode")
        kind = raw.get("kind")
        label = raw.get("label")
        if default not in seen:
            raise ValueError("thinking_control default must be an option")
        if request_mode not in _REQUEST_MODES:
            raise ValueError("unsupported thinking_control request_mode")
        if not isinstance(kind, str) or not kind:
            raise ValueError("thinking_control kind is required")
        if not isinstance(label, str) or not label:
            raise ValueError("thinking_control label is required")
        if not isinstance(raw.get("native"), bool):
            raise ValueError("thinking_control native must be boolean")
        aliases_raw = raw.get("aliases", {})
        if not isinstance(aliases_raw, dict) or not all(
            isinstance(alias, str)
            and alias
            and isinstance(target, str)
            and target in seen
            and alias not in seen
            for alias, target in aliases_raw.items()
        ):
            raise ValueError("invalid thinking_control aliases")
        return ModelControl(
            kind=kind,
            label=label,
            native=raw["native"],
            default=default,
            request_mode=request_mode,
            options=tuple(options),
            aliases=tuple(aliases_raw.items()),
        )

    @staticmethod
    def _validate_pricing_rates(raw: Any) -> None:
        if not isinstance(raw, dict):
            raise ValueError("pricing rates must be an object")
        for name in ("input", "output", "cached_input"):
            value = raw.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("pricing rates must be finite nonnegative numbers")

    @classmethod
    def _parse_pricing(cls, raw: Any) -> dict | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("pricing must be an object")
        cls._validate_pricing_rates(raw)
        schedule = raw.get("schedule")
        if schedule is not None:
            if not isinstance(schedule, dict):
                raise ValueError("pricing schedule must be an object")
            weekdays = schedule.get("weekdays")
            if not isinstance(weekdays, list) or not weekdays or any(
                type(day) is not int or not 0 <= day <= 6 for day in weekdays
            ):
                raise ValueError("pricing weekdays must be Monday=0 through Sunday=6")
            windows = schedule.get("utc_windows")
            if not isinstance(windows, list) or not windows or any(
                not isinstance(window, list) or len(window) != 2
                or any(type(minute) is not int for minute in window)
                or not 0 <= window[0] < window[1] <= 1440
                for window in windows
            ):
                raise ValueError("pricing UTC windows must be half-open minute intervals")
            for period in ("peak", "off_peak"):
                cls._validate_pricing_rates(schedule.get(period))
        currency = raw.get("currency")
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or not currency.isupper():
            raise ValueError("pricing currency must be an ISO currency code")
        date.fromisoformat(raw.get("as_of", ""))
        if not isinstance(raw.get("source"), str) or not raw["source"].startswith("https://"):
            raise ValueError("pricing source must be an HTTPS URL")
        limit = raw.get("max_input_tokens")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            raise ValueError("pricing max_input_tokens must be positive")
        return deepcopy(raw)

    @classmethod
    def _parse_model(cls, provider_id: str, raw: Any) -> CatalogModel:
        if not isinstance(raw, dict):
            raise ValueError("model row must be an object")
        model_id = raw.get("id")
        lifecycle = raw.get("lifecycle")
        if not isinstance(model_id, str) or not model_id:
            raise ValueError("model id must be non-empty")
        if lifecycle not in _LIFECYCLES:
            raise ValueError(f"invalid model lifecycle: {lifecycle!r}")
        evidence = raw.get("evidence", [])
        if not isinstance(evidence, list) or not all(
            isinstance(url, str) and url.startswith("https://")
            for url in evidence
        ):
            raise ValueError("model evidence must be a list of URLs")
        context_window = raw.get("context_window")
        max_output_tokens = raw.get("max_output_tokens")
        for name, value in (
            ("context_window", context_window),
            ("max_output_tokens", max_output_tokens),
        ):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value <= 0
            ):
                raise ValueError(f"{name} must be a positive integer or null")
        disclosed_version = raw.get("disclosed_version")
        if disclosed_version is None:
            version = None
        elif isinstance(disclosed_version, str) and disclosed_version.strip():
            if not evidence:
                raise ValueError("disclosed_version requires evidence URLs")
            version = disclosed_version.strip()
        else:
            raise ValueError("disclosed_version must be a non-empty string or null")
        compatibility_of = raw.get("compatibility_of")
        compatibility_scope = raw.get("compatibility_scope")
        if compatibility_of is None and compatibility_scope is None:
            alias_of = None
            alias_scope = None
        elif (
            isinstance(compatibility_of, str)
            and compatibility_of.strip()
            and compatibility_scope in _COMPATIBILITY_SCOPES
        ):
            alias_of = compatibility_of.strip()
            alias_scope = str(compatibility_scope)
        else:
            raise ValueError("invalid compatibility alias fields")
        preferred = raw.get("preferred", False)
        if not isinstance(preferred, bool):
            raise ValueError("preferred must be boolean")
        return CatalogModel(
            provider_id=provider_id,
            id=model_id,
            display_name=str(raw.get("display_name") or model_id),
            lifecycle=lifecycle,
            context_window=context_window,
            max_output_tokens=max_output_tokens,
            persona_certification=str(
                raw.get("persona_certification") or "not_evaluated"
            ),
            thinking_control=cls._parse_control(raw.get("thinking_control")),
            evidence=tuple(evidence),
            disclosed_version=version,
            compatibility_of=alias_of,
            compatibility_scope=alias_scope,
            preferred=preferred,
            pricing=cls._parse_pricing(raw.get("pricing")),
        )

    def clear_discovery(self, provider_id: str | None = None) -> None:
        if provider_id is None:
            self._discovered.clear()
            self._discovered_metadata.clear()
        else:
            self._discovered.pop(provider_id, None)
            self._discovered_metadata.pop(provider_id, None)

    def _live_metadata(
        self,
        provider_id: str,
        model_id: str,
    ) -> dict[str, Any]:
        return dict(
            self._discovered_metadata.get(provider_id, {}).get(model_id, {})
        )

    @staticmethod
    def _live_display_name(live: dict[str, Any], model_id: str) -> str | None:
        for key in _LIVE_DISPLAY_KEYS:
            value = live.get(key)
            if isinstance(value, str) and value.strip() and value.strip() != model_id:
                return value.strip()
        return None

    @staticmethod
    def _live_positive_int(
        live: dict[str, Any],
        name: str,
        fallback: int | None,
    ) -> int | None:
        value = live.get(name)
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        ):
            return value
        return fallback

    def _effective_lifecycle(self, model: CatalogModel) -> str:
        discovered = self._discovered.get(model.provider_id)
        if discovered is not None and self.request_id(model.provider_id, model.id) not in discovered:
            return "unavailable"
        return model.lifecycle

    def _allows_undiscovered(self, provider_id: str) -> bool:
        return (
            is_user_custom_provider(provider_id)
            or self._allow_undiscovered.get(provider_id, False)
        )

    def _is_callable(self, provider_id: str, model_id: str, lifecycle: str) -> bool:
        if lifecycle in _BLOCKED_LIFECYCLES:
            return False
        return (
            lifecycle != "unverified"
            or (
                self._unknown_available(provider_id, model_id)
                and (provider_id in _BUILTIN_DISCOVERY_PROVIDERS or self._allows_undiscovered(provider_id))
            )
        )

    def _unknown_available(self, provider_id: str, model_id: str) -> bool:
        discovered = self._discovered.get(provider_id)
        if discovered is not None:
            return model_id in discovered
        return self._allows_undiscovered(provider_id)

    def needs_discovery(self, provider_id: str, model_id: str) -> bool:
        return (
            provider_id in _BUILTIN_DISCOVERY_PROVIDERS
            and provider_id not in self._discovered
            and (provider_id, model_id) not in self._models
        )

    def _public_row(
        self,
        *,
        provider_id: str,
        model_id: str,
        display_name: str,
        display_source: str,
        lifecycle: str,
        source: str,
        context_window: int | None,
        max_output_tokens: int | None,
        persona_certification: str,
        evidence: list[str],
        live: dict[str, Any],
        thinking_control: dict[str, Any] | None,
        disclosed_version: str | None = None,
        compatibility_of: str | None = None,
        compatibility_scope: str | None = None,
        preferred: bool = False,
    ) -> dict[str, Any]:
        return {
            "id": model_id,
            "request_id": self.request_id(provider_id, model_id),
            "display_name": display_name,
            "display_source": display_source,
            "lifecycle": lifecycle,
            "callable": self._is_callable(provider_id, model_id, lifecycle),
            "source": source,
            "context_window": context_window,
            "max_output_tokens": max_output_tokens,
            "persona_certification": persona_certification,
            "evidence": evidence,
            "live_metadata": live,
            "thinking_control": thinking_control,
            "disclosed_version": disclosed_version,
            "compatibility_of": compatibility_of,
            "compatibility_scope": compatibility_scope,
            "preferred": preferred,
        }

    def _public_known(self, model: CatalogModel) -> dict[str, Any]:
        lifecycle = self._effective_lifecycle(model)
        live = self._live_metadata(model.provider_id, model.id)
        control = self.control_for(model.provider_id, model.id)
        metadata = self.metadata_for(model.provider_id, model.id)
        live_name = self._live_display_name(live, model.id)
        return dict(self._public_row(
            provider_id=model.provider_id,
            model_id=model.id,
            display_name=live_name or model.display_name,
            display_source="live_name" if live_name else "manifest",
            lifecycle=lifecycle,
            source="manifest",
            context_window=self._live_positive_int(
                live,
                "context_window",
                model.context_window or (metadata.context if metadata else None),
            ),
            max_output_tokens=self._live_positive_int(
                live,
                "max_output_tokens",
                model.max_output_tokens or (metadata.output if metadata else None),
            ),
            persona_certification=model.persona_certification,
            evidence=list(model.evidence),
            live=live,
            thinking_control=control.public() if control is not None else None,
            disclosed_version=model.disclosed_version,
            compatibility_of=model.compatibility_of,
            compatibility_scope=model.compatibility_scope,
            preferred=model.preferred,
        ), pricing=deepcopy(model.pricing), **self._accepts(model.provider_id, model.id))

    def _public_unknown(
        self,
        provider_id: str,
        model_id: str,
        *,
        available: bool = True,
        live_metadata: dict[str, Any] | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        live = dict(live_metadata or {})
        lifecycle = "unverified" if available else "unavailable"
        live_name = self._live_display_name(live, model_id)
        control = self.control_for(provider_id, model_id, base_url)
        metadata = self.metadata_for(provider_id, model_id, base_url)
        row = self._public_row(
            provider_id=provider_id,
            model_id=model_id,
            display_name=live_name or (metadata.name if metadata else model_id),
            display_source="live_name" if live_name else ("catalog" if metadata else "request_id"),
            lifecycle=lifecycle,
            source="dynamic",
            context_window=self._live_positive_int(live, "context_window", metadata.context if metadata else None),
            max_output_tokens=self._live_positive_int(live, "max_output_tokens", metadata.output if metadata else None),
            persona_certification="not_evaluated",
            evidence=[],
            live=live,
            thinking_control=control.public() if control is not None else None,
        )
        row.update(self._accepts(provider_id, model_id, base_url))
        if control is not None and base_url is not None:
            row["thinking_base_url"] = base_url
        return row

    def _accepts(self, provider_id: str, model_id: str, base_url: str | None = None) -> dict[str, bool]:
        """What the model picker marks; an unlisted model gets the benefit of the doubt."""
        metadata = self.metadata_for(provider_id, model_id, base_url)
        return {
            "takes_images": metadata is None or metadata.image_input is not False,
            "takes_tools": self.supports_tools(provider_id, model_id, base_url),
        }

    def public_model(
        self, provider_id: str, model_id: str, *, base_url: str | None = None
    ) -> dict[str, Any]:
        known = self._models.get((provider_id, model_id))
        if known is not None:
            return self._public_known(known)
        return self._public_unknown(
            provider_id,
            model_id,
            available=self._unknown_available(provider_id, model_id),
            live_metadata=self._live_metadata(provider_id, model_id),
            base_url=base_url,
        )

    def list_provider(
        self, provider_id: str, *, base_url: str | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            self._public_known(self._models[(provider_id, model_id)])
            for model_id in self._providers.get(provider_id, ())
        ]
        discovered = self._discovered.get(provider_id, frozenset())
        known_ids = set(self._providers.get(provider_id, ()))
        rows.extend(
            self._public_unknown(
                provider_id,
                model_id,
                live_metadata=self._live_metadata(provider_id, model_id),
                base_url=base_url,
            )
            for model_id in sorted(discovered - known_ids)
        )
        return rows

    def reconcile(
        self,
        provider_id: str,
        discovered_models: Iterable[str],
        discovered_metadata: Iterable[dict[str, Any]] = (),
        *,
        base_url: str | None = None,
    ) -> list[dict[str, Any]]:
        discovered = frozenset(
            model_id.strip()
            for model_id in discovered_models
            if isinstance(model_id, str) and model_id.strip()
        )
        self._discovered[provider_id] = discovered
        metadata: dict[str, dict[str, Any]] = {}
        for raw in discovered_metadata:
            if not isinstance(raw, dict):
                continue
            model_id = str(raw.get("id") or "").strip()
            if model_id and model_id in discovered:
                metadata[model_id] = dict(raw)
        self._discovered_metadata[provider_id] = metadata
        return self.list_provider(provider_id, base_url=base_url)

    def pricing_for(self, provider_id: str, model_id: str) -> dict | None:
        model = self._models.get((provider_id, model_id))
        return deepcopy(model.pricing) if model is not None else None

    def supports_stream_usage(self, provider_id: str) -> bool:
        provider = self._manifest["providers"].get(provider_id, {})
        return not is_user_custom_provider(provider_id) and provider.get("stream_usage") is True

    def preferred_id(self, provider_id: str) -> str | None:
        for model_id in self._providers.get(provider_id, ()):
            if self._models[(provider_id, model_id)].preferred:
                return model_id
        return None

    def request_id(self, provider_id: str, model_id: str) -> str:
        model = self._models.get((provider_id, model_id))
        if provider_id == "gemini" and model is not None and model.compatibility_of:
            return model.compatibility_of
        return model_id

    def uses_native_reasoning(
        self, provider_id: str, model_id: str, base_url: str | None = None
    ) -> bool:
        control = self.control_for(provider_id, model_id, base_url)
        return (
            control is not None
            and control.native
            and control.request_mode != "gemini_thinking_level"
        )

    def metadata_for(
        self, provider_id: str, model_id: str, base_url: str | None = None
    ) -> PublicModel | None:
        if self._use_public_catalog:
            return current_catalog().lookup(provider_id, self.request_id(provider_id, model_id), base_url)
        return None

    def is_chat_model(self, provider_id: str, model_id: str, base_url: str | None = None) -> bool:
        metadata = self.metadata_for(provider_id, model_id, base_url)
        return metadata is None or metadata.text_chat

    def supports_tools(
        self, provider_id: str, model_id: str, base_url: str | None = None,
    ) -> bool:
        metadata = self.metadata_for(provider_id, model_id, base_url)
        if metadata is not None:
            if base_url == "https://api.openai.com/v1" and is_user_custom_provider(provider_id):
                if model_id in _RESPONSES_TOOLS_ONLY:
                    return False
            return metadata.tools is not False and metadata.text_chat
        # Not in the catalog yet: offer the tools; a turn that is refused for them is asked again without.
        return True

    def control_for(
        self, provider_id: str, model_id: str, base_url: str | None = None
    ) -> ModelControl | None:
        request_id = self.request_id(provider_id, model_id)
        known = self._models.get((provider_id, request_id))
        fallback = known.thinking_control if known else None
        meta = self.metadata_for(provider_id, model_id, base_url)
        listed = commandcode_levels.LEVELS.get(request_id) if is_commandcode(base_url) else None
        if listed is not None:
            if not listed:
                return None
            mode = "openai_reasoning_effort"
            commandcode = True
            levels = [level for level in listed if level != "off"]
            toggle = "off" in listed
            default = meta.default if meta else None
            vendor = "commandcode"
        else:
            if meta is None or not meta.text_chat:
                return fallback
            if fallback is None and meta.provider == "deepseek":
                local = self._models.get(("deepseek", request_id))
                fallback = local.thinking_control if local else None
            mode = self._request_mode(provider_id, meta)
            if mode is None:
                return fallback
            levels = list(meta.levels)
            if meta.provider == "xai" and model_id == "grok-4.5":
                levels = [level for level in levels if level != "xhigh"]
            commandcode = meta.provider == "commandcode"
            if commandcode:
                levels = [level for level in levels if level in _COMMANDCODE_EFFORTS]
            live = self._live_metadata(provider_id, request_id)
            default = meta.default
            if meta.provider == "deepseek" and isinstance(live.get("effort"), dict):
                supported = live["effort"].get("supported_levels")
                if isinstance(supported, list) and supported and all(x in EFFORTS and x != "none" for x in supported):
                    levels = list(dict.fromkeys(supported))
                    default = live["effort"].get("default", default)
            toggle = meta.toggle and (
                commandcode or mode == "thinking_and_effort"
                or (mode == "gemini_thinking_level" and meta.budget is not None)
            )
            vendor = "commandcode" if commandcode else meta.provider
        aliases = dict(fallback.aliases) if fallback else {}
        if toggle:
            aliases.setdefault("none", "disabled")
            levels = ["disabled", *(levels or ["enabled"])]
        if not levels:
            return None
        if default is False:
            default = "disabled"
        if default is True:
            default = "enabled"
        if (vendor.startswith("minimax") and toggle) or (commandcode and levels == ["disabled", "enabled"]):
            default = "enabled"
        if fallback and fallback.default in levels:
            default = fallback.default
        if not isinstance(default, str) or default not in levels:
            default = next((level for level in ("medium", "high", *levels) if level in levels), levels[0])
        if "none" in levels:
            aliases.setdefault("disabled", "none")
        if "low" in levels:
            aliases.setdefault("minimal", "low")
            if "none" not in levels and not toggle:
                aliases.setdefault("none", "low")
                aliases.setdefault("disabled", "low")
        if vendor.startswith(("moonshotai", "kimi-code-plan", "zai", "zhipuai")):
            aliases.update(medium="high", xhigh="max")
        if vendor == "xai":
            aliases["max"] = "xhigh" if "xhigh" in levels else "high"
        if commandcode:
            aliases.setdefault("xhigh", levels[-1])
            aliases.setdefault("max", levels[-1])
        if vendor == "deepseek":
            aliases.update(minimal="low", medium="high", xhigh="high", ultra="max")
        if vendor.startswith(("zai", "zhipuai")) and "disabled" in levels and "high" in levels:
            aliases.update(minimal="disabled", low="high", medium="high", xhigh="max")
        return ModelControl(
            kind="level" if provider_id == "gemini" else "effort",
            label="思考" if levels == ["disabled", "enabled"] else (fallback.label if fallback else "推理强度"),
            native=True, default=default, request_mode=mode,
            options=tuple((level, _OFF_LABELS.get(level, level.upper())) for level in levels),
            aliases=tuple((alias, value) for alias, value in aliases.items() if value in levels and alias not in levels),
            disable_with_tools=(
                vendor == "openai" and is_user_custom_provider(provider_id)
                and request_id in _CHAT_TOOLS_WITHOUT_REASONING and "none" in levels
            ),
            supports_chat_completions_tools=self.supports_tools(provider_id, model_id, base_url),
        )

    @staticmethod
    def _request_mode(provider_id: str, meta: PublicModel) -> str | None:
        if provider_id in ("openai", "gemini"):
            return "reasoning_effort" if provider_id == "openai" else "gemini_thinking_level"
        if meta.provider.startswith(_THINKING_OBJECT) and (meta.toggle or meta.provider.startswith(("deepseek", "zai", "zhipuai"))):
            return "thinking_and_effort"
        if meta.provider.startswith(_DIRECT_EFFORT):
            return "openai_reasoning_effort"
        return None

    def normalize_control(
        self,
        provider_id: str,
        model_id: str,
        raw: Any,
        base_url: str | None = None,
    ) -> str | None:
        control = self.control_for(provider_id, model_id, base_url)
        return control.normalize(raw) if control is not None else None

    def ensure_callable(self, provider_id: str, model_id: str) -> None:
        model = self._models.get((provider_id, model_id))
        if model is None:
            lifecycle = "unverified" if self._unknown_available(provider_id, model_id) else "unavailable"
        else:
            lifecycle = self._effective_lifecycle(model)
        if not self._is_callable(provider_id, model_id, lifecycle):
            raise ModelUnavailableError(
                f"model {provider_id}/{model_id} is {lifecycle}"
            )


model_catalog = ModelCatalog.load(
    config.CHARACTERS_DIR / "model_capability_manifest_v1.json", use_public_catalog=True,
)
