"""Runtime outbound field whitelist enforcement and cross-provider audit log for [610]."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any


class PrivacyViolationError(RuntimeError):
    """Raised before sending when an outbound payload violates a role field whitelist."""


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
        }
        if self.reason:
            row["reason"] = self.reason
        return row


class OutboundFieldGuard:
    """Enforce per-role outbound field whitelists and record every external model call."""

    def __init__(self) -> None:
        self.entries: list[OutboundAuditEntry] = []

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
    ) -> OutboundAuditEntry:
        field_names = tuple(sorted(fields.keys()))
        allowed = ALLOWED_FIELDS_BY_ROLE.get(role)
        if allowed is None:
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
                violation=True,
                reason=f"unknown_role:{role}",
            )
            self.entries.append(entry)
            raise PrivacyViolationError(f"Unknown outbound role: {role}")

        disallowed = sorted(set(fields.keys()) - allowed)
        if disallowed:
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
                violation=True,
                reason=f"disallowed_fields:{','.join(disallowed)}",
            )
            self.entries.append(entry)
            raise PrivacyViolationError(
                f"Role {role!r} attempted to send disallowed fields: {', '.join(disallowed)}"
            )

        if role in ISOLATED_ROLES and forbidden_substrings:
            payload_blob = "\n".join(str(v) for v in fields.values() if v is not None)
            leaked = [marker for marker in forbidden_substrings if marker and marker in payload_blob]
            if leaked:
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
                    violation=True,
                    reason="isolated_role_content_leak",
                )
                self.entries.append(entry)
                raise PrivacyViolationError(
                    f"Role {role!r} payload leaked restricted persona/history/memory content"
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
            fields=field_names,
            violation=False,
        )
        self.entries.append(entry)
        return entry

    def summarize(self, *, group: str | None = None) -> dict[str, Any]:
        selected = [e for e in self.entries if group is None or e.group == group]
        violations = [e for e in selected if e.violation]
        by_provider_role = Counter(f"{e.provider}:{e.role}" for e in selected)
        fields_by_provider_role: dict[str, list[str]] = {}
        for entry in selected:
            key = f"{entry.provider}:{entry.role}"
            existing = set(fields_by_provider_role.get(key, ()))
            existing.update(entry.fields)
            fields_by_provider_role[key] = sorted(existing)

        router_providers = {e.provider for e in selected if e.role == "router"}
        speaker_providers = {e.provider for e in selected if e.role in {"speaker", "chat"}}
        same_router_speaker = not (router_providers and speaker_providers) or router_providers == speaker_providers
        chat_kind_workshop_calls = sum(1 for e in selected if e.role == "workshop" and e.kind == "chat")

        return {
            "total_calls": len(selected),
            "violations": len(violations),
            "violation_entries": [e.to_dict() for e in violations],
            "calls_by_provider_role": dict(sorted(by_provider_role.items())),
            "fields_by_provider_role": dict(sorted(fields_by_provider_role.items())),
            "router_speaker_same_provider": same_router_speaker,
            "chat_kind_workshop_calls": chat_kind_workshop_calls,
        }
