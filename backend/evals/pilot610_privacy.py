"""Runtime outbound field whitelist, cross-provider boundary enforcement, and per-attempt audit for [610]."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from typing import Any


class PrivacyViolationError(RuntimeError):
    """Raised before sending when an outbound payload or cross-provider route violates policy."""


ALLOWED_FIELDS_BY_ROLE: dict[str, frozenset[str]] = {
    "router": frozenset({"router_instruction", "user_text", "material"}),
    "workshop": frozenset({"workshop_instruction", "user_text", "material"}),
    "chat": frozenset({
        "persona", "history", "memory", "identity", "clock", "tail_reminder", "user_text", "material",
    }),
    "speaker": frozenset({
        "persona", "speaker_instruction", "history", "memory", "identity",
        "clock", "tail_reminder", "user_text", "verified_card",
    }),
    "exit_repair": frozenset({
        "repair_instruction", "dirty_sentence", "failure_reasons", "failure_details",
        "verified_card_excerpt", "register",
    }),
    "single": frozenset({
        "persona", "single_instruction", "history", "memory", "identity",
        "clock", "tail_reminder", "user_text", "material",
    }),
}

ISOLATED_ROLES = frozenset({"router", "workshop"})
_REPAIR_DETAIL_KEYS = frozenset({"flagged_tokens", "dump_spans", "card_mismatches", "empty_deixis", "code_syntax"})
_REPAIR_CARD_KEYS = frozenset({"allowed_quantities", "glossary"})
_REPAIR_QTY_KEYS = frozenset({"value", "unit", "direction", "subject"})
_REPAIR_GLOSSARY_KEYS = frozenset({"zh", "ja"})


@dataclass(frozen=True)
class OutboundAuditEntry:
    seq: int
    group: str
    case: str
    identity: str
    sample: int
    kind: str
    provider: str
    model: str
    role: str
    fields: tuple[str, ...]
    violation: bool
    reason: str | None = None
    transmitted: bool = True
    attempt: int = 1
    ledger_call: int | None = None
    payload_bytes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "seq": self.seq,
            "group": self.group,
            "case": self.case,
            "identity": self.identity,
            "sample": self.sample,
            "kind": self.kind,
            "provider": self.provider,
            "model": self.model,
            "role": self.role,
            "fields": list(self.fields),
            "violation": self.violation,
            "transmitted": self.transmitted,
            "attempt": self.attempt,
        }
        if self.ledger_call is not None:
            row["ledger_call"] = self.ledger_call
        if self.payload_bytes is not None:
            row["payload_bytes"] = self.payload_bytes
        if self.reason:
            row["reason"] = self.reason
        return row


def _validate_exit_repair_limits(fields: dict[str, Any]) -> str | None:
    dirty = fields.get("dirty_sentence")
    if dirty is not None:
        if not isinstance(dirty, str) or len(dirty) > 300:
            return "exit_repair_dirty_sentence_limit"
    details = fields.get("failure_details")
    if details is not None:
        if not isinstance(details, dict):
            return "exit_repair_details_not_dict"
        extra_keys = sorted(set(details.keys()) - _REPAIR_DETAIL_KEYS)
        if extra_keys:
            return f"exit_repair_disallowed_detail_keys:{','.join(extra_keys)}"
        for key, vals in details.items():
            if not isinstance(vals, list) or len(vals) > 8:
                return f"exit_repair_detail_list_limit:{key}"
            for item in vals:
                if not isinstance(item, str) or len(item) > 64:
                    return f"exit_repair_detail_item_limit:{key}"
        if len(json.dumps(details, ensure_ascii=False)) > 600:
            return "exit_repair_details_size_limit"
    excerpt = fields.get("verified_card_excerpt")
    if excerpt is not None:
        if not isinstance(excerpt, dict):
            return "exit_repair_card_not_dict"
        extra_card_keys = sorted(set(excerpt.keys()) - _REPAIR_CARD_KEYS)
        if extra_card_keys:
            return f"exit_repair_disallowed_card_keys:{','.join(extra_card_keys)}"
        quantities = excerpt.get("allowed_quantities", [])
        if not isinstance(quantities, list) or len(quantities) > 12:
            return "exit_repair_quantities_limit"
        for q in quantities:
            if not isinstance(q, dict) or not set(q.keys()).issubset(_REPAIR_QTY_KEYS):
                return "exit_repair_quantity_schema_violation"
            for val in q.values():
                if not isinstance(val, str) or len(val) > 48:
                    return "exit_repair_quantity_value_limit"
        glossary = excerpt.get("glossary", [])
        if not isinstance(glossary, list) or len(glossary) > 5:
            return "exit_repair_glossary_limit"
        for item in glossary:
            if not isinstance(item, dict) or not set(item.keys()).issubset(_REPAIR_GLOSSARY_KEYS):
                return "exit_repair_glossary_schema_violation"
            for val in item.values():
                if not isinstance(val, str) or len(val) > 48:
                    return "exit_repair_glossary_value_limit"
        if len(json.dumps(excerpt, ensure_ascii=False)) > 1024:
            return "exit_repair_card_size_limit"
    return None


class OutboundFieldGuard:
    """Enforce per-role outbound whitelists, cross-provider boundaries, and per-attempt transmission logs."""

    def __init__(self) -> None:
        self.entries: list[OutboundAuditEntry] = []

    def _append_violation(
        self,
        *,
        group: str,
        case_id: str,
        identity: str,
        sample: int,
        kind: str,
        provider: str,
        model: str,
        role: str,
        field_names: tuple[str, ...],
        reason: str,
        attempt: int = 1,
        ledger_call: int | None = None,
    ) -> None:
        self.entries.append(OutboundAuditEntry(
            seq=len(self.entries) + 1,
            group=group,
            case=case_id,
            identity=identity,
            sample=sample,
            kind=kind,
            provider=provider,
            model=model,
            role=role,
            fields=field_names,
            violation=True,
            reason=reason,
            transmitted=False,
            attempt=attempt,
            ledger_call=ledger_call,
        ))

    def validate_and_log(
        self,
        *,
        group: str,
        case_id: str,
        identity: str,
        sample: int,
        kind: str,
        provider: str,
        model: str,
        role: str,
        fields: dict[str, Any],
        forbidden_substrings: tuple[str, ...] = (),
        primary_provider: str | None = None,
        record_transmission: bool = True,
    ) -> OutboundAuditEntry | None:
        field_names = tuple(sorted(fields.keys()))
        allowed = ALLOWED_FIELDS_BY_ROLE.get(role)
        if allowed is None:
            self._append_violation(
                group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                provider=provider, model=model, role=role, field_names=field_names,
                reason=f"unknown_role:{role}",
            )
            raise PrivacyViolationError(f"Unknown outbound role: {role}")

        if primary_provider:
            if role == "workshop" and provider != primary_provider and kind == "chat":
                self._append_violation(
                    group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                    provider=provider, model=model, role=role, field_names=field_names,
                    reason="unauthorized_cross_provider_on_chat",
                )
                raise PrivacyViolationError(
                    f"Blocked cross-provider workshop request to {provider!r} on chat turn {case_id}"
                )
            if role in {"router", "speaker", "chat"} and provider != primary_provider:
                self._append_violation(
                    group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                    provider=provider, model=model, role=role, field_names=field_names,
                    reason="router_speaker_provider_mismatch",
                )
                raise PrivacyViolationError(
                    f"Role {role!r} provider {provider!r} does not match primary provider {primary_provider!r}"
                )

        disallowed = sorted(set(fields.keys()) - allowed)
        if disallowed:
            self._append_violation(
                group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                provider=provider, model=model, role=role, field_names=field_names,
                reason=f"disallowed_fields:{','.join(disallowed)}",
            )
            raise PrivacyViolationError(
                f"Role {role!r} attempted to send disallowed fields: {', '.join(disallowed)}"
            )

        if role == "exit_repair":
            limit_err = _validate_exit_repair_limits(fields)
            if limit_err:
                self._append_violation(
                    group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                    provider=provider, model=model, role=role, field_names=field_names,
                    reason=limit_err,
                )
                raise PrivacyViolationError(f"exit_repair payload limit violated: {limit_err}")

        if role in ISOLATED_ROLES and forbidden_substrings:
            payload_blob = "\n".join(str(v) for v in fields.values() if v is not None)
            leaked = [marker for marker in forbidden_substrings if marker and marker in payload_blob]
            if leaked:
                self._append_violation(
                    group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                    provider=provider, model=model, role=role, field_names=field_names,
                    reason="isolated_role_content_leak",
                )
                raise PrivacyViolationError(
                    f"Role {role!r} payload leaked restricted persona/history/memory content"
                )

        if not record_transmission:
            return None

        entry = OutboundAuditEntry(
            seq=len(self.entries) + 1,
            group=group,
            case=case_id,
            identity=identity,
            sample=sample,
            kind=kind,
            provider=provider,
            model=model,
            role=role,
            fields=field_names,
            violation=False,
            transmitted=True,
            attempt=1,
        )
        self.entries.append(entry)
        return entry

    def record_attempt(
        self,
        *,
        group: str,
        case_id: str,
        identity: str,
        sample: int,
        kind: str,
        provider: str,
        model: str,
        role: str,
        fields: tuple[str, ...],
        messages: list[dict[str, Any]],
        attempt: int,
        ledger_call: int | None = None,
        payload_bytes: int | None = None,
        forbidden_substrings: tuple[str, ...] = (),
        primary_provider: str | None = None,
    ) -> OutboundAuditEntry:
        """Audit the actual serialized request immediately before every send attempt (including retries)."""
        if primary_provider and role == "workshop" and provider != primary_provider and kind == "chat":
            self._append_violation(
                group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                provider=provider, model=model, role=role, field_names=fields,
                reason="unauthorized_cross_provider_on_chat",
                attempt=attempt, ledger_call=ledger_call,
            )
            raise PrivacyViolationError(
                f"Blocked cross-provider workshop send to {provider!r} on chat turn {case_id}"
            )
        if role in ISOLATED_ROLES and forbidden_substrings:
            blob = "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if any(marker and marker in blob for marker in forbidden_substrings):
                self._append_violation(
                    group=group, case_id=case_id, identity=identity, sample=sample, kind=kind,
                    provider=provider, model=model, role=role, field_names=fields,
                    reason="isolated_role_wire_content_leak",
                    attempt=attempt, ledger_call=ledger_call,
                )
                raise PrivacyViolationError(
                    f"Final wire payload for role {role!r} leaked restricted persona/history/memory content"
                )
        entry = OutboundAuditEntry(
            seq=len(self.entries) + 1,
            group=group,
            case=case_id,
            identity=identity,
            sample=sample,
            kind=kind,
            provider=provider,
            model=model,
            role=role,
            fields=fields,
            violation=False,
            transmitted=True,
            attempt=attempt,
            ledger_call=ledger_call,
            payload_bytes=payload_bytes,
        )
        self.entries.append(entry)
        return entry

    def summarize(self, *, group: str | None = None) -> dict[str, Any]:
        selected = [e for e in self.entries if group is None or e.group == group]
        transmitted = [e for e in selected if e.transmitted]
        violations = [e for e in selected if e.violation]
        by_provider_role = Counter(f"{e.provider}:{e.role}" for e in transmitted)
        fields_by_provider_role: dict[str, list[str]] = {}
        for entry in transmitted:
            key = f"{entry.provider}:{entry.role}"
            existing = set(fields_by_provider_role.get(key, ()))
            existing.update(entry.fields)
            fields_by_provider_role[key] = sorted(existing)

        router_providers = {e.provider for e in transmitted if e.role == "router"}
        speaker_providers = {e.provider for e in transmitted if e.role in {"speaker", "chat"}}
        same_router_speaker = bool(router_providers) and bool(speaker_providers) and (router_providers == speaker_providers)
        chat_kind_workshop_calls = sum(1 for e in transmitted if e.role == "workshop" and e.kind == "chat")
        blocked_chat_workshop = sum(
            1 for e in violations if e.role == "workshop" and e.kind == "chat"
        )

        return {
            "total_calls": len(transmitted),
            "total_audit_entries": len(selected),
            "violations": len(violations),
            "violation_entries": [e.to_dict() for e in violations],
            "calls_by_provider_role": dict(sorted(by_provider_role.items())),
            "fields_by_provider_role": dict(sorted(fields_by_provider_role.items())),
            "router_speaker_same_provider": same_router_speaker,
            "chat_kind_workshop_calls": chat_kind_workshop_calls,
            "blocked_chat_kind_workshop_attempts": blocked_chat_workshop,
            "has_records": len(transmitted) > 0,
        }
