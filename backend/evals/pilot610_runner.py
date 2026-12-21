"""Speculative parallel dual-track pilot ([610]) pipeline, offline runner, and CLI."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

from portalocker.exceptions import LockException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "scripts") not in sys.path:
    sys.path.insert(0, str(BACKEND / "scripts"))

from _real_run_common import isolated_environ  # noqa: E402
import budget  # noqa: E402
import compatible  # noqa: E402
from persona_eval_v2 import REPLY_LIMITS, StopRun, path_guard, utc_now  # noqa: E402
from run_v02 import has_dual_window  # noqa: E402
import product  # noqa: E402
from pilot610_exit import (  # noqa: E402
    check_exit_sentence,
    contains_table_or_code,
    count_emitted_pointer_errors,
    extract_completed_sentences_incremental,
    find_table_or_code_offset,
    parse_speaker_sentences,
    strip_control_prefix_for_visible_check,
    verify_pointer,
)
from pilot610_privacy import OutboundFieldGuard, PrivacyViolationError  # noqa: E402
from pilot610_prompts import (  # noqa: E402
    BLIND_CASE_IDS,
    DEEPSEEK_CASH_CAP_CNY,
    EXIT_REPAIR_MAX_TOKENS,
    EXIT_REPAIR_SYSTEM_PROMPT,
    FROZEN_BLIND_MANIFEST,
    GEMINI_COMMANDCODE_MODEL,
    GEMINI_INPUT_USD,
    GEMINI_OUTPUT_USD,
    PILOT_GROUPS,
    ROUTER_MAX_TOKENS,
    ROUTER_SYSTEM_PROMPT,
    SPEAKER_MAX_TOKENS,
    SPEAKER_WORK_INSTRUCTION,
    SPEAKER_WORK_TAIL,
    TUNING_CASE_IDS,
    VERBATIM_CASE_IDS,
    WORKSHOP_MAX_TOKENS,
    WORKSHOP_SYSTEM_PROMPT,
)
from pilot610_scoring import (  # noqa: E402
    export_blind_review_packs,
    export_u_blind_pick_packs,
    group_telemetry,
    score_pilot610,
    verify_blind_denominator,
)
from pilot610_sheet import (  # noqa: E402
    VerifiedCard,
    VerifiedSheet,
    build_verified_sheet,
    parse_workshop_json,
    verify_decision_card,
)
from pilot610_transport import (  # noqa: E402
    FakeStreamingClient,
    LiveCommandCodeStreamClient,
    LiveDeepSeekStreamClient,
    MultiHostNetworkGuard,
    ScriptedReply,
    StreamOutcome,
    pilot610_prior_usage,
)
from speech_purity import analyze_speech, reassemble_sentences, split_sentences  # noqa: E402
from tracks import (  # noqa: E402
    SPEECH_REPAIR_MAX_TOKENS,
    SPEECH_REPAIR_SYSTEM_PROMPT,
    VALID_EMOTIONS,
    _parse_repair_payload,
    _sheet_body,
    _speech_issues,
    _split_at_control,
    contains_control,
    single_instruction,
    single_tail_reminder,
    speech_prefix,
    split_single,
    user_with_material,
    write_json,
)
from transport import HOST as DEEPSEEK_HOST, MODEL as DEEPSEEK_MODEL  # noqa: E402

_REQUIRED_CASE_KEYS = frozenset({"id", "kind", "user", "material", "rubric", "source"})
_EMO_ANY_RE = re.compile(r"\[EMO[:=]", re.IGNORECASE)
_REF_ANY_RE = re.compile(r"\[\[REF\b", re.IGNORECASE)


@dataclass(frozen=True)
class GroupClients:
    group: str
    chat: Any
    router: Any
    workshop: Any
    speaker: Any
    repair: Any


def load_dual_cases(extra_cases_paths: list[Path] | tuple[Path, ...] | None = None) -> list[dict[str, Any]]:
    """Load built-in dual cases plus optional external case files without mutating cases.json."""
    base_path = Path(__file__).with_name("cases.json")
    base_data = json.loads(base_path.read_text(encoding="utf-8"))
    cases = list(base_data["dual"])
    seen = {item["id"] for item in cases}
    for raw_path in extra_cases_paths or ():
        path = Path(raw_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        extra_list = payload.get("dual") if isinstance(payload, dict) else None
        if not isinstance(extra_list, list) or not extra_list:
            raise ValueError(f"外部题文件缺少非空 dual 列表: {path}")
        for case in extra_list:
            if not isinstance(case, dict) or not _REQUIRED_CASE_KEYS.issubset(case.keys()):
                raise ValueError(f"外部题条目缺少必需字段: {path}")
            cid = str(case["id"]).strip()
            if not cid or cid in seen:
                raise ValueError(f"外部题号重复或为空: {cid}")
            seen.add(cid)
            cases.append(case)
    return cases


def select_cases(
    all_cases: list[dict[str, Any]],
    *,
    split: str = "tuning",
    case_ids: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    by_id = {c["id"]: c for c in all_cases}
    if case_ids is not None:
        missing = [cid for cid in case_ids if cid not in by_id]
        if missing:
            raise ValueError(f"包含未知题号: {', '.join(missing)}")
        return [by_id[cid] for cid in case_ids]
    target = TUNING_CASE_IDS if split == "tuning" else BLIND_CASE_IDS
    missing = [cid for cid in target if cid not in by_id]
    if missing:
        raise ValueError(f"{split} 题集缺少题号（请用 --extra-cases 传入 H 题）: {', '.join(missing)}")
    return [by_id[cid] for cid in target]


def _case_content_fingerprint(case: dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "user": (case.get("user") or "").replace("\r\n", "\n").strip(),
            "material": (case.get("material") or "").replace("\r\n", "\n").strip(),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_FROZEN_BLIND_HASH_TO_ID = {meta["sha256"]: cid for cid, meta in FROZEN_BLIND_MANIFEST.items()}


def _parse_router_decision(raw_text: str) -> tuple[str, str, bool]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[^\n]*\n?", "", text, count=1)
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return "chat", "router_parse_failed", False
    if not isinstance(payload, dict):
        return "chat", "router_not_dict", False
    route = str(payload.get("route") or "").strip().casefold()
    reason = str(payload.get("reason") or "").strip()
    if route not in {"chat", "work"}:
        return "chat", "router_unknown_route", False
    return route, reason, True


def _parse_single_repair_json(raw_text: str) -> str | None:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[^\n]*\n?", "", text, count=1)
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        return None
    cleaned = payload["text"].strip()
    if not cleaned:
        return None
    if "\n" in cleaned or "\r" in cleaned:
        return None
    if _EMO_ANY_RE.search(cleaned) or _REF_ANY_RE.search(cleaned) or contains_control(cleaned):
        return None
    spans = [s for s in split_sentences(cleaned) if s.text.strip()]
    if len(spans) != 1:
        return None
    return cleaned


def _format_material_line_index(material_text: str) -> str:
    norm = (material_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    if len(lines) < 2:
        return ""
    entries: list[str] = []
    for idx, line in enumerate(lines[:40], 1):
        stripped = line.strip()
        if not stripped:
            entries.append(f"- 第{idx}行：空行（不可指向）")
        else:
            preview = stripped[:16] + ("…" if len(stripped) > 16 else "")
            entries.append(f"- L{idx}：{preview}")
    if len(lines) > 40:
        entries.append(f"- 其余共 {len(lines) - 40} 行按物理行号顺延至 L{len(lines)}")
    header = "【附带材料物理行号参考（仅用于 verbatim 填写 sheet_line_ref；source_quote 须从上方原文原样截取，勿带行号前缀）】"
    return header + "\n" + "\n".join(entries)


def _format_workshop_user_message(user_text: str, material_text: str) -> str:
    if material_text:
        base = (
            f'【用户原话（source="user"）】\n{user_text}\n\n'
            f'【附带材料（source="material"）】\n{material_text}'
        )
        line_index = _format_material_line_index(material_text)
        return f"{base}\n\n{line_index}" if line_index else base
    return f'【用户原话（source="user"）】\n{user_text}'


def _persona_forbidden_markers(persona: str) -> tuple[str, ...]:
    markers: list[str] = []
    for line in (persona or "").splitlines():
        stripped = line.strip()
        if len(stripped) >= 16:
            markers.append(stripped[:32])
            break
    return tuple(markers)


def _trim_detail_list(values: tuple[str, ...]) -> list[str]:
    return [str(item)[:64] for item in values[:8] if str(item).strip()]


def _make_attempt_callback(
    *,
    privacy_guard: OutboundFieldGuard,
    group: str,
    case: dict[str, Any],
    identity: str,
    sample: int,
    role: str,
    field_names: tuple[str, ...],
    forbidden_substrings: tuple[str, ...] = (),
    primary_provider: str | None = None,
):
    def _cb(info: dict[str, Any]) -> None:
        privacy_guard.record_attempt(
            group=group,
            case_id=case["id"],
            identity=identity,
            sample=sample,
            kind=case["kind"],
            provider=str(info.get("provider") or ""),
            model=str(info.get("model") or ""),
            role=role,
            fields=field_names,
            messages=info.get("messages") or [],
            attempt=int(info.get("attempt") or 1),
            ledger_call=info.get("ledger_call"),
            payload_bytes=info.get("payload_bytes"),
            forbidden_substrings=forbidden_substrings,
            primary_provider=primary_provider,
        )

    return _cb


async def _repair_exit_sentence(
    *,
    sentence: str,
    check: Any,
    verified_card: VerifiedCard | None,
    identity: str,
    group: str,
    case: dict[str, Any],
    sample: int,
    repair_client: Any,
    privacy_guard: OutboundFieldGuard,
    t0: float,
    requested_line: int | None = None,
    primary_provider: str | None = None,
) -> tuple[str | None, StreamOutcome | None, str | None]:
    register = "polite" if identity == "self" else "plain"
    card_excerpt = (
        verified_card.to_repair_excerpt(
            check.purity_flags,
            sentence=sentence,
            requested_line=requested_line,
            card_mismatches=check.card_mismatches,
        )
        if verified_card is not None
        else {"allowed_quantities": [], "glossary": []}
    )
    details = {
        "flagged_tokens": _trim_detail_list(check.purity_flags),
        "dump_spans": _trim_detail_list(check.dump_spans),
        "card_mismatches": _trim_detail_list(check.card_mismatches),
        "empty_deixis": _trim_detail_list(check.empty_deixis),
        "code_syntax": _trim_detail_list(check.code_syntax),
    }
    fields = {
        "repair_instruction": EXIT_REPAIR_SYSTEM_PROMPT,
        "dirty_sentence": sentence,
        "failure_reasons": list(check.reasons),
        "failure_details": details,
        "verified_card_excerpt": card_excerpt,
        "register": register,
    }
    try:
        privacy_guard.validate_and_log(
            group=group,
            case_id=case["id"],
            identity=identity,
            sample=sample,
            kind=case["kind"],
            provider=repair_client.provider,
            model=repair_client.model,
            role="exit_repair",
            fields=fields,
            primary_provider=primary_provider,
            record_transmission=False,
        )
    except PrivacyViolationError:
        return None, None, "repair_payload_limit_exceeded"
    user_payload = json.dumps(
        {
            "register": register,
            "sentence": sentence,
            "reasons": list(check.reasons),
            "details": details,
            "verified_card": card_excerpt,
        },
        ensure_ascii=False,
    )
    messages = [
        {"role": "system", "content": EXIT_REPAIR_SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]
    on_attempt = _make_attempt_callback(
        privacy_guard=privacy_guard,
        group=group,
        case=case,
        identity=identity,
        sample=sample,
        role="exit_repair",
        field_names=tuple(sorted(fields.keys())),
        primary_provider=primary_provider,
    )
    outcome = await repair_client.stream(
        messages,
        EXIT_REPAIR_MAX_TOKENS,
        thinking="disabled",
        json_output=True,
        temperature=0.2,
        turn_t0=t0,
        call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "exit_repair"},
        on_send_attempt=on_attempt,
    )
    if outcome.issue:
        return None, outcome, outcome.issue
    parsed = _parse_single_repair_json(outcome.text)
    return parsed, outcome, None if parsed else "repair_invalid_json"


def _verbatim_text_matches(case: dict[str, Any], board: str) -> bool | None:
    if case["id"] not in VERBATIM_CASE_IDS and case.get("kind") != "excerpt":
        return None
    expected = (case.get("material") or "").replace("\r\n", "\n")
    actual = (board or "").replace("\r\n", "\n")
    return actual == expected


def _finalize_cost_fields(cost_dec: dict[str, Decimal]) -> tuple[float, str, dict[str, float], dict[str, str]]:
    total_dec = sum(cost_dec.values(), Decimal(0))
    return (
        round(float(total_dec), 6),
        str(total_dec),
        {k: round(float(v), 6) for k, v in cost_dec.items()},
        {k: str(v) for k, v in cost_dec.items()},
    )


async def run_pilot_turn(
    case: dict[str, Any],
    *,
    group: str,
    identity: str,
    sample: int,
    persona: str,
    tail: str,
    clock_line: str,
    clients: GroupClients,
    privacy_guard: OutboundFieldGuard,
    extra_forbidden_markers: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Execute one [610] speculative-parallel turn (E1/E2/E3)."""
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    t0 = time.perf_counter()
    user_text = case["user"]
    material_text = case.get("material") or ""
    full_user = user_with_material(case)
    is_chat_case = case["kind"] == "chat"
    is_verbatim_case = case["id"] in VERBATIM_CASE_IDS or case["kind"] == "excerpt"
    primary_provider = clients.speaker.provider
    forbidden = (*_persona_forbidden_markers(persona), *extra_forbidden_markers)

    events: list[dict[str, Any]] = []
    raw_calls: list[dict[str, Any]] = []
    cost_dec: dict[str, Decimal] = {
        "chat_completed_cny": Decimal(0),
        "chat_aborted_cny": Decimal(0),
        "chat_fallback_discarded_cny": Decimal(0),
        "chat_other_cancelled_cny": Decimal(0),
        "router_work_cny": Decimal(0),
        "router_exit_cny": Decimal(0),
        "router_other_cny": Decimal(0),
        "workshop_cny": Decimal(0),
        "speaker_cny": Decimal(0),
        "exit_repair_cny": Decimal(0),
    }
    issues: list[str] = []

    chat_fields = {
        "persona": persona,
        "identity": identity,
        "clock": clock_line,
        "tail_reminder": tail,
        "user_text": user_text,
        "material": material_text,
    }
    privacy_guard.validate_and_log(
        group=group,
        case_id=case["id"],
        identity=identity,
        sample=sample,
        kind=case["kind"],
        provider=clients.chat.provider,
        model=clients.chat.model,
        role="chat",
        fields=chat_fields,
        primary_provider=primary_provider,
        record_transmission=False,
    )
    chat_messages = [
        {"role": "system", "content": persona},
        {"role": "user", "content": full_user},
    ]
    if tail.strip():
        chat_messages.append({"role": "system", "content": tail})

    router_fields = {
        "router_instruction": ROUTER_SYSTEM_PROMPT,
        "user_text": user_text,
        "material": material_text,
    }
    privacy_guard.validate_and_log(
        group=group,
        case_id=case["id"],
        identity=identity,
        sample=sample,
        kind=case["kind"],
        provider=clients.router.provider,
        model=clients.router.model,
        role="router",
        fields=router_fields,
        forbidden_substrings=forbidden,
        primary_provider=primary_provider,
        record_transmission=False,
    )
    router_messages = [
        {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
        {"role": "user", "content": full_user},
    ]

    chat_cancel_event = asyncio.Event()
    chat_emitted = False
    chat_cancelled_before_emit = False
    chat_first_visible_ms: float | None = None
    chat_sentence_ready_ms: dict[int, float] = {}
    chat_first_sentence_published = False
    chat_markup_intercepted_pre_publish = False
    chat_markup_blocked_post_publish = False
    chat_markup_event_logged = False
    chat_cancel_requested_logged = False
    chat_stream_cancelled_logged = False
    chat_cancel_reason: str | None = None
    router_decided_late_miss = False
    chat_acc = ""

    def _request_chat_cancel(reason: str) -> None:
        nonlocal chat_cancel_requested_logged, chat_cancel_reason
        if not chat_cancel_requested_logged:
            chat_cancel_requested_logged = True
            chat_cancel_reason = reason
            events.append({"type": "chat.cancel_requested", "t_ms": round((time.perf_counter() - t0) * 1000, 3), "reason": reason})
        chat_cancel_event.set()

    def _record_chat_stream_cancelled(outcome: StreamOutcome, fallback_reason: str) -> None:
        nonlocal chat_stream_cancelled_logged
        if outcome.cancelled and not chat_stream_cancelled_logged:
            chat_stream_cancelled_logged = True
            events.append({
                "type": "chat.stream_cancelled",
                "t_ms": round((time.perf_counter() - t0) * 1000, 3),
                "reason": chat_cancel_reason or fallback_reason,
            })

    def _track_chat_visible_text(text_prefix: str, now_ms: float) -> None:
        nonlocal chat_emitted, chat_first_visible_ms, chat_first_sentence_published
        visible = strip_control_prefix_for_visible_check(text_prefix)
        if visible and not chat_emitted:
            chat_emitted = True
            chat_first_visible_ms = now_ms
            events.append({"type": "chat.first_visible", "t_ms": round(now_ms, 3)})
        if visible:
            completed = extract_completed_sentences_incremental(text_prefix, with_refs=False)
            for sent in completed:
                if sent.index not in chat_sentence_ready_ms:
                    chat_sentence_ready_ms[sent.index] = now_ms
                if sent.index == 0 and not chat_first_sentence_published:
                    s1_check = check_exit_sentence(sent.text, full_user, verified_card=None)
                    if s1_check.passed:
                        chat_first_sentence_published = True

    def on_chat_delta(chunk: str) -> bool:
        nonlocal chat_acc
        nonlocal chat_markup_intercepted_pre_publish
        nonlocal chat_markup_blocked_post_publish, chat_markup_event_logged
        if chat_cancelled_before_emit:
            return False
        chat_acc += chunk
        now_ms = (time.perf_counter() - t0) * 1000
        markup_pos = find_table_or_code_offset(chat_acc)

        if markup_pos is not None:
            _track_chat_visible_text(chat_acc[:markup_pos], now_ms)
            if not chat_markup_event_logged:
                chat_markup_event_logged = True
                phase = (
                    "late_miss" if router_decided_late_miss
                    else ("post_publish" if chat_first_sentence_published else "pre_publish")
                )
                events.append({"type": "chat.markup_intercepted", "t_ms": round(now_ms, 3), "phase": phase})
            if router_decided_late_miss:
                chat_markup_blocked_post_publish = True
                return True
            if not chat_first_sentence_published:
                chat_markup_intercepted_pre_publish = True
                if not chat_emitted:
                    _request_chat_cancel("pre_publish_markup_before_first_char")
                    return False
                return True
            chat_markup_blocked_post_publish = True
            return True

        _track_chat_visible_text(chat_acc, now_ms)
        return True

    chat_task = asyncio.create_task(
        clients.chat.stream(
            chat_messages,
            REPLY_LIMITS["high"],
            thinking="high",
            json_output=False,
            cancel_event=chat_cancel_event,
            on_delta=on_chat_delta,
            turn_t0=t0,
            call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "chat"},
            on_send_attempt=_make_attempt_callback(
                privacy_guard=privacy_guard,
                group=group,
                case=case,
                identity=identity,
                sample=sample,
                role="chat",
                field_names=tuple(sorted(chat_fields.keys())),
                primary_provider=primary_provider,
            ),
        )
    )
    router_task = asyncio.create_task(
        clients.router.stream(
            router_messages,
            ROUTER_MAX_TOKENS,
            thinking="disabled",
            json_output=True,
            temperature=0.0,
            turn_t0=t0,
            call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "router"},
            on_send_attempt=_make_attempt_callback(
                privacy_guard=privacy_guard,
                group=group,
                case=case,
                identity=identity,
                sample=sample,
                role="router",
                field_names=tuple(sorted(router_fields.keys())),
                forbidden_substrings=forbidden,
                primary_provider=primary_provider,
            ),
        )
    )

    try:
        router_outcome: StreamOutcome = await router_task
    except BaseException:
        chat_cancelled_before_emit = True
        chat_cancel_event.set()
        chat_task.cancel()
        await asyncio.gather(chat_task, return_exceptions=True)
        raise

    router_ms = (time.perf_counter() - t0) * 1000
    raw_calls.append(router_outcome.to_call_record("router"))
    route_choice, route_reason, router_valid = _parse_router_decision(router_outcome.text)
    if router_outcome.issue or not router_valid:
        issues.append(router_outcome.issue or "router_invalid_json")

    paper_slip_ms: float | None = None
    sheet_ready_ms: float | None = None
    card_verified_ms: float | None = None
    speaker_start_ms: float | None = None
    first_qualified_sentence_ms: float | None = None
    routing_outcome = "chat_direct"
    run_work_pipeline = False

    if route_choice == "work":
        cost_dec["router_work_cny"] += router_outcome.exact_cost_decimal
        if not chat_emitted:
            chat_cancelled_before_emit = True
            _request_chat_cancel("work_routed_before_first_char")
            paper_slip_ms = (time.perf_counter() - t0) * 1000
            events.append({"type": "sheet.preparing", "t_ms": round(paper_slip_ms, 3)})
            chat_outcome = await chat_task
            _record_chat_stream_cancelled(chat_outcome, "work_routed_before_first_char")
            raw_calls.append(chat_outcome.to_call_record("chat_aborted", discard_reason="work_routed_before_first_char"))
            cost_dec["chat_aborted_cny"] += chat_outcome.exact_cost_decimal
            routing_outcome = "work_routed"
            run_work_pipeline = True
        else:
            router_decided_late_miss = True
            chat_outcome = await chat_task
            _record_chat_stream_cancelled(chat_outcome, "late_miss_cancelled")
            if chat_outcome.cancelled:
                raw_calls.append(chat_outcome.to_call_record("chat_other_cancelled", discard_reason="late_miss_cancelled"))
                cost_dec["chat_other_cancelled_cny"] += chat_outcome.exact_cost_decimal
            else:
                raw_calls.append(chat_outcome.to_call_record("chat_completed"))
                cost_dec["chat_completed_cny"] += chat_outcome.exact_cost_decimal
            routing_outcome = "late_miss"
            run_work_pipeline = False
    else:
        if router_valid:
            cost_dec["router_exit_cny"] += router_outcome.exact_cost_decimal
        else:
            cost_dec["router_other_cny"] += router_outcome.exact_cost_decimal
        if chat_markup_intercepted_pre_publish and not chat_first_sentence_published and not chat_task.done():
            _request_chat_cancel("pre_publish_markup_fallback")
        chat_outcome = await chat_task
        _record_chat_stream_cancelled(chat_outcome, "pre_publish_markup_fallback")
        if chat_markup_intercepted_pre_publish and not chat_first_sentence_published:
            raw_calls.append(chat_outcome.to_call_record("chat_fallback_discarded", discard_reason="pre_publish_markup_fallback"))
            cost_dec["chat_fallback_discarded_cny"] += chat_outcome.exact_cost_decimal
            paper_slip_ms = (time.perf_counter() - t0) * 1000
            events.append({"type": "sheet.preparing", "t_ms": round(paper_slip_ms, 3)})
            routing_outcome = "chat_fallback_to_work"
            run_work_pipeline = True
        else:
            if chat_outcome.cancelled:
                raw_calls.append(chat_outcome.to_call_record("chat_other_cancelled", discard_reason="unexpected_chat_cancel"))
                cost_dec["chat_other_cancelled_cny"] += chat_outcome.exact_cost_decimal
            else:
                raw_calls.append(chat_outcome.to_call_record("chat_completed"))
                cost_dec["chat_completed_cny"] += chat_outcome.exact_cost_decimal
            routing_outcome = (
                "chat_post_publish_markup_blocked" if chat_markup_blocked_post_publish else "chat_direct"
            )
            run_work_pipeline = False

    if not run_work_pipeline:
        if chat_outcome.issue and chat_outcome.issue != "cancelled":
            issues.append(chat_outcome.issue)
        raw_text = chat_outcome.text
        if chat_markup_blocked_post_publish or chat_markup_intercepted_pre_publish or contains_table_or_code(raw_text):
            if not chat_markup_event_logged:
                chat_markup_event_logged = True
                events.append({"type": "chat.markup_intercepted", "t_ms": round((time.perf_counter() - t0) * 1000, 3), "phase": routing_outcome})
            safe_lines = []
            for ln in raw_text.replace("\r\n", "\n").splitlines():
                if contains_table_or_code(ln) or ln.strip().startswith("|") or ln.strip().startswith("```"):
                    break
                safe_lines.append(ln)
            raw_text = "\n".join(safe_lines)
            issues.append("late_markup_blocked")

        emo_match = EMO_TAG.match(raw_text.lstrip())
        has_valid_emo = bool(emo_match and emo_match[1].casefold() in VALID_EMOTIONS)
        speech_body = strip_emotion_tags(raw_text).strip()
        spans = split_sentences(speech_body)
        published_sentences: list[str] = []
        exit_audits: list[dict[str, Any]] = []
        publish_floor_ms = 0.0

        for idx, span in enumerate(spans):
            arrived_ms = chat_sentence_ready_ms.get(idx, chat_outcome.t_end_ms)
            check = check_exit_sentence(span.text, full_user, verified_card=None)
            if check.passed:
                published_ms = max(arrived_ms, publish_floor_ms)
                publish_floor_ms = published_ms
                published_sentences.append(span.text)
                if first_qualified_sentence_ms is None:
                    first_qualified_sentence_ms = published_ms
                    events.append({"type": "speech.first_sentence_published", "t_ms": round(first_qualified_sentence_ms, 3), "sentence_index": 0})
                exit_audits.append({
                    "index": idx,
                    "action": "pass",
                    "arrived_ms": round(arrived_ms, 3),
                    "published_ms": round(published_ms, 3),
                    "check": check.to_dict(),
                })
                continue

            repaired_text, rep_out, skip_reason = await _repair_exit_sentence(
                sentence=span.text,
                check=check,
                verified_card=None,
                identity=identity,
                group=group,
                case=case,
                sample=sample,
                repair_client=clients.repair,
                privacy_guard=privacy_guard,
                t0=t0,
                primary_provider=primary_provider,
            )
            if rep_out is not None:
                raw_calls.append(rep_out.to_call_record("exit_repair"))
                cost_dec["exit_repair_cny"] += rep_out.exact_cost_decimal
            after_repair_ms = max(publish_floor_ms, (time.perf_counter() - t0) * 1000)
            publish_floor_ms = after_repair_ms
            if repaired_text:
                recheck = check_exit_sentence(repaired_text, full_user, verified_card=None)
                if recheck.passed:
                    published_sentences.append(repaired_text)
                    if first_qualified_sentence_ms is None:
                        first_qualified_sentence_ms = after_repair_ms
                        events.append({"type": "speech.first_sentence_published", "t_ms": round(first_qualified_sentence_ms, 3), "sentence_index": 0})
                    exit_audits.append({
                        "index": idx,
                        "action": "repaired",
                        "arrived_ms": round(arrived_ms, 3),
                        "published_ms": round(after_repair_ms, 3),
                        "initial": check.to_dict(),
                        "recheck": recheck.to_dict(),
                    })
                    continue
                exit_audits.append({
                    "index": idx,
                    "action": "dropped",
                    "arrived_ms": round(arrived_ms, 3),
                    "drop_reason": "recheck_failed",
                    "initial": check.to_dict(),
                    "recheck": recheck.to_dict(),
                })
                continue
            exit_audits.append({
                "index": idx,
                "action": "dropped",
                "arrived_ms": round(arrived_ms, 3),
                "drop_reason": skip_reason or "repair_failed",
                "initial": check.to_dict(),
            })

        final_speech = "".join(published_sentences)
        if not published_sentences:
            issues.append("all_sentences_dropped")
            first_qualified_sentence_ms = None
        issues.extend(_speech_issues(final_speech))
        if not is_chat_case:
            issues.append("missing_board")
        total_ms = (time.perf_counter() - t0) * 1000
        total_cost, total_cost_exact, cb_float, cb_exact = _finalize_cost_fields(cost_dec)
        return {
            "group": group,
            "case": case["id"],
            "identity": identity,
            "sample": sample,
            "kind": case["kind"],
            "source": case["source"],
            "status": "fail" if issues else "pending",
            "routing_outcome": routing_outcome,
            "router_decision": {"route": route_choice, "reason": route_reason, "valid": router_valid},
            "chat_cancelled_before_first_char": False,
            "speech": final_speech,
            "tts_input": final_speech,
            "board": "",
            "has_valid_emo": has_valid_emo,
            "pointers": [],
            "pointer_audit": [],
            "emitted_pointer_error_count": 0,
            "verbatim_source_valid": False if is_verbatim_case else None,
            "verbatim_text_exact": _verbatim_text_matches(case, ""),
            "verbatim_exact": False if is_verbatim_case else None,
            "issues": list(dict.fromkeys(issues)),
            "events": events,
            "router_ms": round(router_ms, 3),
            "chat_first_visible_ms": round(chat_first_visible_ms, 3) if chat_first_visible_ms is not None else None,
            "paper_slip_ms": None,
            "sheet_ready_ms": None,
            "card_verified_ms": None,
            "speaker_start_ms": None,
            "first_qualified_sentence_ms": (
                round(first_qualified_sentence_ms, 3) if first_qualified_sentence_ms is not None else None
            ),
            "total_ms": round(total_ms, 3),
            "cost_cny": total_cost,
            "cost_cny_exact": total_cost_exact,
            "cost_breakdown": cb_float,
            "cost_breakdown_exact": cb_exact,
            "raw_calls": raw_calls,
            "exit_audit": exit_audits,
            "review": {
                "user": case["user"],
                "material": case["material"],
                "criteria": case["rubric"],
                **({"clock": clock_line} if clock_line else {}),
            },
        }

    workshop_fields = {
        "workshop_instruction": WORKSHOP_SYSTEM_PROMPT,
        "user_text": user_text,
        "material": material_text,
    }
    try:
        privacy_guard.validate_and_log(
            group=group,
            case_id=case["id"],
            identity=identity,
            sample=sample,
            kind=case["kind"],
            provider=clients.workshop.provider,
            model=clients.workshop.model,
            role="workshop",
            fields=workshop_fields,
            forbidden_substrings=forbidden,
            primary_provider=primary_provider,
            record_transmission=False,
        )
    except PrivacyViolationError:
        issues.extend(("unauthorized_cross_provider_attempt", "no_spoken_japanese"))
        total_ms = (time.perf_counter() - t0) * 1000
        total_cost, total_cost_exact, cb_float, cb_exact = _finalize_cost_fields(cost_dec)
        return {
            "group": group,
            "case": case["id"],
            "identity": identity,
            "sample": sample,
            "kind": case["kind"],
            "source": case["source"],
            "status": "fail",
            "routing_outcome": routing_outcome,
            "router_decision": {"route": route_choice, "reason": route_reason, "valid": router_valid},
            "chat_cancelled_before_first_char": chat_cancelled_before_emit,
            "speech": "",
            "tts_input": "",
            "board": "",
            "has_valid_emo": False,
            "pointers": [],
            "pointer_audit": [],
            "emitted_pointer_error_count": 0,
            "verbatim_source_valid": False if is_verbatim_case else None,
            "verbatim_text_exact": _verbatim_text_matches(case, ""),
            "verbatim_exact": False if is_verbatim_case else None,
            "issues": list(dict.fromkeys(issues)),
            "events": events,
            "router_ms": round(router_ms, 3),
            "chat_first_visible_ms": round(chat_first_visible_ms, 3) if chat_first_visible_ms is not None else None,
            "paper_slip_ms": round(paper_slip_ms, 3) if paper_slip_ms is not None else None,
            "sheet_ready_ms": None,
            "card_verified_ms": None,
            "speaker_start_ms": None,
            "first_qualified_sentence_ms": None,
            "total_ms": round(total_ms, 3),
            "cost_cny": total_cost,
            "cost_cny_exact": total_cost_exact,
            "cost_breakdown": cb_float,
            "cost_breakdown_exact": cb_exact,
            "raw_calls": raw_calls,
            "review": {
                "user": case["user"],
                "material": case["material"],
                "criteria": case["rubric"],
                **({"clock": clock_line} if clock_line else {}),
            },
        }

    workshop_messages = [
        {"role": "system", "content": WORKSHOP_SYSTEM_PROMPT},
        {"role": "user", "content": _format_workshop_user_message(user_text, material_text)},
    ]
    workshop_outcome: StreamOutcome = await clients.workshop.stream(
        workshop_messages,
        WORKSHOP_MAX_TOKENS,
        thinking="disabled",
        json_output=True,
        temperature=0.1,
        turn_t0=t0,
        call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "workshop"},
        on_send_attempt=_make_attempt_callback(
            privacy_guard=privacy_guard,
            group=group,
            case=case,
            identity=identity,
            sample=sample,
            role="workshop",
            field_names=tuple(sorted(workshop_fields.keys())),
            forbidden_substrings=forbidden,
            primary_provider=primary_provider,
        ),
    )
    raw_calls.append(workshop_outcome.to_call_record("workshop"))
    cost_dec["workshop_cny"] += workshop_outcome.exact_cost_decimal
    if workshop_outcome.issue:
        issues.append(workshop_outcome.issue)

    def _fail_work_turn(
        *,
        sheet_obj: VerifiedSheet | None = None,
        card_obj: VerifiedCard | None = None,
        verbatim_src_ok: bool | None = None,
        verbatim_txt_ok: bool | None = None,
    ) -> dict[str, Any]:
        total_ms_fail = (time.perf_counter() - t0) * 1000
        total_cost, total_cost_exact, cb_float, cb_exact = _finalize_cost_fields(cost_dec)
        vb_exact = (
            bool(verbatim_src_ok and verbatim_txt_ok)
            if is_verbatim_case
            else None
        )
        return {
            "group": group,
            "case": case["id"],
            "identity": identity,
            "sample": sample,
            "kind": case["kind"],
            "source": case["source"],
            "status": "fail",
            "routing_outcome": routing_outcome,
            "router_decision": {"route": route_choice, "reason": route_reason, "valid": router_valid},
            "chat_cancelled_before_first_char": chat_cancelled_before_emit,
            "speech": "",
            "tts_input": "",
            "board": "",
            "sheet_kind": sheet_obj.kind if sheet_obj is not None else None,
            "sheet_lines": [item.to_dict() for item in sheet_obj.lines] if sheet_obj is not None else [],
            "sheet_corrections": list(sheet_obj.corrections) if sheet_obj is not None else [],
            "verbatim_provenance": list(sheet_obj.verbatim_provenance) if sheet_obj is not None else [],
            "decision_card_audit": card_obj.to_audit_dict() if card_obj is not None else None,
            "has_valid_emo": False,
            "pointers": [],
            "pointer_audit": [],
            "emitted_pointer_error_count": 0,
            "verbatim_source_valid": verbatim_src_ok if is_verbatim_case else None,
            "verbatim_text_exact": verbatim_txt_ok if is_verbatim_case else None,
            "verbatim_exact": vb_exact,
            "issues": list(dict.fromkeys(issues)),
            "events": events,
            "router_ms": round(router_ms, 3),
            "chat_first_visible_ms": round(chat_first_visible_ms, 3) if chat_first_visible_ms is not None else None,
            "paper_slip_ms": round(paper_slip_ms, 3) if paper_slip_ms is not None else None,
            "sheet_ready_ms": round(sheet_ready_ms, 3) if sheet_ready_ms is not None else None,
            "card_verified_ms": round(card_verified_ms, 3) if card_verified_ms is not None else None,
            "speaker_start_ms": None,
            "first_qualified_sentence_ms": None,
            "total_ms": round(total_ms_fail, 3),
            "cost_cny": total_cost,
            "cost_cny_exact": total_cost_exact,
            "cost_breakdown": cb_float,
            "cost_breakdown_exact": cb_exact,
            "raw_calls": raw_calls,
            "workshop_raw_preview": workshop_outcome.text[:800],
            "review": {
                "user": case["user"],
                "material": case["material"],
                "criteria": case["rubric"],
                **({"clock": clock_line} if clock_line else {}),
            },
        }

    workshop_payload = parse_workshop_json(workshop_outcome.text)
    if workshop_payload is None:
        issues.extend(("workshop_invalid_json", "missing_board", "no_spoken_japanese"))
        return _fail_work_turn(verbatim_src_ok=False, verbatim_txt_ok=False)

    verified_sheet: VerifiedSheet = build_verified_sheet(
        workshop_payload.get("sheet"),
        workshop_payload.get("computations"),
        user_text,
        material_text,
    )
    verbatim_source_valid: bool | None = None
    verbatim_text_exact = _verbatim_text_matches(case, verified_sheet.board)
    sheet_effective_valid = verified_sheet.valid
    if is_verbatim_case:
        verbatim_source_valid = (
            verified_sheet.kind == "verbatim"
            and verified_sheet.valid
            and len(verified_sheet.verbatim_provenance) >= 1
        )
        if not verbatim_source_valid:
            issues.append("verbatim_wrong_sheet_kind")
            sheet_effective_valid = False
        if not verbatim_text_exact:
            issues.append("verbatim_text_mismatch")
            sheet_effective_valid = False

    if not sheet_effective_valid:
        issues.append("invalid_sheet")
        issues.extend(verified_sheet.issues)
        if not is_chat_case:
            issues.append("missing_board")
        issues.append("no_spoken_japanese")
        return _fail_work_turn(
            sheet_obj=verified_sheet,
            verbatim_src_ok=verbatim_source_valid,
            verbatim_txt_ok=verbatim_text_exact,
        )

    sheet_ready_ms = (time.perf_counter() - t0) * 1000
    events.append({"type": "sheet.ready", "t_ms": round(sheet_ready_ms, 3), "valid": True})

    verified_card: VerifiedCard = verify_decision_card(
        workshop_payload.get("decision_card"),
        verified_sheet,
        user_text,
        material_text,
    )
    card_verified_ms = (time.perf_counter() - t0) * 1000
    events.append({
        "type": "card.verified",
        "t_ms": round(card_verified_ms, 3),
        "facts": len(verified_card.facts),
        "critiques": len(verified_card.critique_points),
        "dropped": len(verified_card.dropped_entries),
    })

    if not verified_card.has_grounded_content:
        issues.extend(("ungrounded_card", "no_spoken_japanese"))
        return _fail_work_turn(
            sheet_obj=verified_sheet,
            card_obj=verified_card,
            verbatim_src_ok=verbatim_source_valid,
            verbatim_txt_ok=verbatim_text_exact,
        )

    speaker_card_payload = verified_card.to_speaker_payload()
    speaker_fields = {
        "persona": persona,
        "speaker_instruction": SPEAKER_WORK_INSTRUCTION,
        "identity": identity,
        "clock": clock_line,
        "tail_reminder": tail,
        "user_text": user_text,
        "verified_card": speaker_card_payload,
    }
    privacy_guard.validate_and_log(
        group=group,
        case_id=case["id"],
        identity=identity,
        sample=sample,
        kind=case["kind"],
        provider=clients.speaker.provider,
        model=clients.speaker.model,
        role="speaker",
        fields=speaker_fields,
        primary_provider=primary_provider,
        record_transmission=False,
    )
    speaker_user_content = (
        f"【ユーザーの発言】\n{user_text}\n\n"
        f"【検証済み定案カード（シートはすでに机に出ている）】\n"
        f"{json.dumps(speaker_card_payload, ensure_ascii=False, indent=2)}"
    )
    speaker_tail = "\n".join(part for part in (tail.strip(), SPEAKER_WORK_TAIL) if part)
    speaker_messages = [
        {"role": "system", "content": persona},
        {"role": "system", "content": SPEAKER_WORK_INSTRUCTION},
        {"role": "user", "content": speaker_user_content},
        {"role": "system", "content": speaker_tail},
    ]

    speaker_start_ms = (time.perf_counter() - t0) * 1000
    speaker_acc = ""
    enqueued_indices: set[int] = set()
    publish_queue: asyncio.Queue[tuple[Any, float] | None] = asyncio.Queue()
    published_sentences: list[str] = []
    emitted_pointers: list[dict[str, Any]] = []
    pointer_audit: list[dict[str, Any]] = []
    exit_audits: list[dict[str, Any]] = []

    async def _publish_worker() -> None:
        nonlocal first_qualified_sentence_ms
        while True:
            item = await publish_queue.get()
            if item is None:
                break
            sent, arrived_ms = item
            check = check_exit_sentence(sent.text, full_user, verified_card, verified_sheet)
            final_text: str | None = None
            audit_entry: dict[str, Any]
            if check.passed:
                final_text = sent.text
                audit_entry = {
                    "index": sent.index,
                    "action": "pass",
                    "arrived_ms": round(arrived_ms, 3),
                    "check": check.to_dict(),
                }
            else:
                repaired_text, rep_out, skip_reason = await _repair_exit_sentence(
                    sentence=sent.text,
                    check=check,
                    verified_card=verified_card,
                    identity=identity,
                    group=group,
                    case=case,
                    sample=sample,
                    repair_client=clients.repair,
                    privacy_guard=privacy_guard,
                    t0=t0,
                    requested_line=sent.requested_line,
                    primary_provider=primary_provider,
                )
                if rep_out is not None:
                    raw_calls.append(rep_out.to_call_record("exit_repair"))
                    cost_dec["exit_repair_cny"] += rep_out.exact_cost_decimal
                if repaired_text:
                    recheck = check_exit_sentence(repaired_text, full_user, verified_card, verified_sheet)
                    if recheck.passed:
                        final_text = repaired_text
                        audit_entry = {
                            "index": sent.index,
                            "action": "repaired",
                            "arrived_ms": round(arrived_ms, 3),
                            "initial": check.to_dict(),
                            "recheck": recheck.to_dict(),
                        }
                    else:
                        audit_entry = {
                            "index": sent.index,
                            "action": "dropped",
                            "arrived_ms": round(arrived_ms, 3),
                            "drop_reason": "recheck_failed",
                            "initial": check.to_dict(),
                            "recheck": recheck.to_dict(),
                        }
                else:
                    audit_entry = {
                        "index": sent.index,
                        "action": "dropped",
                        "arrived_ms": round(arrived_ms, 3),
                        "drop_reason": skip_reason or "repair_failed",
                        "initial": check.to_dict(),
                    }

            if final_text is None:
                exit_audits.append(audit_entry)
                continue

            out_idx = len(published_sentences)
            published_sentences.append(final_text)
            ptr = verify_pointer(
                out_idx,
                final_text,
                sent.requested_line,
                verified_card,
                verified_sheet,
                ref_malformed=sent.ref_malformed,
            )
            pointer_audit.append(ptr.to_dict())
            if ptr.accepted_line is not None:
                emitted_pointers.append({"sentence_index": out_idx, "line": ptr.accepted_line})
            published_ms = (time.perf_counter() - t0) * 1000
            audit_entry["published_ms"] = round(published_ms, 3)
            exit_audits.append(audit_entry)
            if first_qualified_sentence_ms is None:
                first_qualified_sentence_ms = published_ms
                events.append({
                    "type": "speech.first_sentence_published",
                    "t_ms": round(first_qualified_sentence_ms, 3),
                    "sentence_index": out_idx,
                })

    def on_speaker_delta(chunk: str) -> bool:
        nonlocal speaker_acc
        speaker_acc += chunk
        now_ms = (time.perf_counter() - t0) * 1000
        completed = extract_completed_sentences_incremental(speaker_acc, with_refs=True)
        for sent in completed:
            if sent.index not in enqueued_indices:
                enqueued_indices.add(sent.index)
                publish_queue.put_nowait((sent, now_ms))
        return True

    publisher_task = asyncio.create_task(_publish_worker())
    try:
        speaker_outcome: StreamOutcome = await clients.speaker.stream(
            speaker_messages,
            SPEAKER_MAX_TOKENS,
            thinking="disabled",
            json_output=False,
            on_delta=on_speaker_delta,
            turn_t0=t0,
            call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "speaker"},
            on_send_attempt=_make_attempt_callback(
                privacy_guard=privacy_guard,
                group=group,
                case=case,
                identity=identity,
                sample=sample,
                role="speaker",
                field_names=tuple(sorted(speaker_fields.keys())),
                primary_provider=primary_provider,
            ),
        )
        raw_calls.append(speaker_outcome.to_call_record("speaker"))
        cost_dec["speaker_cny"] += speaker_outcome.exact_cost_decimal
        if speaker_outcome.issue:
            issues.append(speaker_outcome.issue)

        parsed = parse_speaker_sentences(speaker_outcome.text)
        issues.extend(parsed.protocol_issues)
        for sent in parsed.sentences:
            if sent.index not in enqueued_indices:
                enqueued_indices.add(sent.index)
                publish_queue.put_nowait((sent, speaker_outcome.t_end_ms))
        publish_queue.put_nowait(None)
        await publisher_task
    except BaseException:
        publisher_task.cancel()
        await asyncio.gather(publisher_task, return_exceptions=True)
        raise

    final_speech = "".join(published_sentences)
    if not published_sentences:
        issues.append("all_sentences_dropped")
        first_qualified_sentence_ms = None
    issues.extend(_speech_issues(final_speech))
    if verified_sheet.board.strip() and verified_sheet.board.strip() in final_speech:
        issues.append("artifact_in_speech")
    if bool(verified_sheet.board.strip()) == is_chat_case:
        issues.append("unexpected_board" if is_chat_case else "missing_board")

    emitted_pointer_err_count = count_emitted_pointer_errors(
        published_sentences, emitted_pointers, verified_card, verified_sheet
    )
    verbatim_exact = (
        bool(verbatim_source_valid and verbatim_text_exact)
        if is_verbatim_case
        else None
    )

    total_ms = (time.perf_counter() - t0) * 1000
    total_cost, total_cost_exact, cb_float, cb_exact = _finalize_cost_fields(cost_dec)
    return {
        "group": group,
        "case": case["id"],
        "identity": identity,
        "sample": sample,
        "kind": case["kind"],
        "source": case["source"],
        "status": "fail" if issues else "pending",
        "routing_outcome": routing_outcome,
        "router_decision": {"route": route_choice, "reason": route_reason, "valid": router_valid},
        "chat_cancelled_before_first_char": chat_cancelled_before_emit,
        "speech": final_speech,
        "tts_input": final_speech,
        "board": verified_sheet.board,
        "sheet_kind": verified_sheet.kind,
        "sheet_syntax_check_scope": verified_sheet.syntax_check_scope,
        "sheet_lines": [item.to_dict() for item in verified_sheet.lines],
        "sheet_corrections": list(verified_sheet.corrections),
        "verbatim_provenance": list(verified_sheet.verbatim_provenance),
        "computations": {cid: comp.to_dict() for cid, comp in verified_sheet.computations.items()},
        "rejected_computations": list(verified_sheet.rejected_computations),
        "decision_card_audit": verified_card.to_audit_dict(),
        "has_valid_emo": parsed.has_valid_emo,
        "pointers": emitted_pointers,
        "pointer_audit": pointer_audit,
        "emitted_pointer_error_count": emitted_pointer_err_count,
        "blocked_pointer_count": sum(1 for p in pointer_audit if not p["valid"]),
        "verbatim_source_valid": verbatim_source_valid,
        "verbatim_text_exact": verbatim_text_exact,
        "verbatim_exact": verbatim_exact,
        "issues": list(dict.fromkeys(issues)),
        "events": events,
        "router_ms": round(router_ms, 3),
        "chat_first_visible_ms": round(chat_first_visible_ms, 3) if chat_first_visible_ms is not None else None,
        "paper_slip_ms": round(paper_slip_ms, 3) if paper_slip_ms is not None else None,
        "sheet_ready_ms": round(sheet_ready_ms, 3),
        "card_verified_ms": round(card_verified_ms, 3),
        "speaker_start_ms": round(speaker_start_ms, 3),
        "first_qualified_sentence_ms": (
            round(first_qualified_sentence_ms, 3) if first_qualified_sentence_ms is not None else None
        ),
        "total_ms": round(total_ms, 3),
        "cost_cny": total_cost,
        "cost_cny_exact": total_cost_exact,
        "cost_breakdown": cb_float,
        "cost_breakdown_exact": cb_exact,
        "raw_calls": raw_calls,
        "exit_audit": exit_audits,
        "review": {
            "user": case["user"],
            "material": case["material"],
            "criteria": case["rubric"],
            **({"clock": clock_line} if clock_line else {}),
        },
    }


async def run_baseline_turn(
    case: dict[str, Any],
    *,
    group: str,
    identity: str,
    sample: int,
    persona: str,
    tail: str,
    clock_line: str,
    client: Any,
    privacy_guard: OutboundFieldGuard,
) -> dict[str, Any]:
    """Execute one existing single-stream baseline turn (B0 / B0d) reusing legacy single-stream checks."""
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    t0 = time.perf_counter()
    full_user = user_with_material(case)
    is_chat_case = case["kind"] == "chat"
    single_inst = single_instruction(identity)
    single_tail = single_tail_reminder(identity, tail)
    events: list[dict[str, Any]] = []

    single_fields = {
        "persona": persona,
        "single_instruction": single_inst,
        "identity": identity,
        "clock": clock_line,
        "tail_reminder": single_tail,
        "user_text": case["user"],
        "material": case.get("material") or "",
    }
    privacy_guard.validate_and_log(
        group=group,
        case_id=case["id"],
        identity=identity,
        sample=sample,
        kind=case["kind"],
        provider=client.provider,
        model=client.model,
        role="single",
        fields=single_fields,
        primary_provider=client.provider,
        record_transmission=False,
    )
    messages = [
        {"role": "system", "content": persona},
        {"role": "system", "content": single_inst},
        {"role": "user", "content": full_user},
        {"role": "system", "content": single_tail},
    ]

    acc = ""
    first_visible_ms: float | None = None
    single_sentence_ready_ms: dict[int, float] = {}

    def on_delta(chunk: str) -> bool:
        nonlocal acc, first_visible_ms
        acc += chunk
        now_ms = (time.perf_counter() - t0) * 1000
        visible = speech_prefix(acc)
        if visible and first_visible_ms is None:
            first_visible_ms = now_ms
            events.append({"type": "chat.first_visible", "t_ms": round(now_ms, 3)})
        if visible:
            completed = extract_completed_sentences_incremental(visible, with_refs=False)
            for sent in completed:
                if sent.index not in single_sentence_ready_ms:
                    single_sentence_ready_ms[sent.index] = now_ms
        return True

    first = await client.stream(
        messages,
        REPLY_LIMITS["high"],
        thinking="high",
        json_output=False,
        on_delta=on_delta,
        turn_t0=t0,
        call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "single"},
        on_send_attempt=_make_attempt_callback(
            privacy_guard=privacy_guard,
            group=group,
            case=case,
            identity=identity,
            sample=sample,
            role="single",
            field_names=tuple(sorted(single_fields.keys())),
            primary_provider=client.provider,
        ),
    )
    raw_calls = [first.to_call_record("single")]
    cost_dec: dict[str, Decimal] = {
        "single_cny": first.exact_cost_decimal,
        "exit_repair_cny": Decimal(0),
    }
    issues = [first.issue] if first.issue else []
    speech_raw, board, valid = split_single(first.text)
    speech = strip_emotion_tags(speech_raw).strip()
    emo_match = EMO_TAG.match(speech_raw.lstrip())
    has_valid_emo = bool(emo_match and emo_match[1].casefold() in VALID_EMOTIONS)
    first_qualified_sentence_ms: float | None = None

    if valid:
        initial_speech_issues = _speech_issues(speech)
        purity_initial = analyze_speech(speech, full_user)
        purity_final = purity_initial
        repair_applied = False
        repair_end_ms: float | None = None
        first_dirty = any(item.index == 0 for item in purity_initial.dirty_sentences)

        if not first.issue and not purity_initial.clean and not initial_speech_issues:
            dirty = purity_initial.dirty_sentences
            register = "polite" if identity == "self" else "plain"
            payload = {
                "register": register,
                "items": [
                    {"index": item.index, "sentence": item.text, "flagged": list(item.flagged_tokens)}
                    for item in dirty
                ],
            }
            repair_fields = {
                "repair_instruction": SPEECH_REPAIR_SYSTEM_PROMPT,
                "dirty_sentence": json.dumps(payload["items"], ensure_ascii=False),
                "failure_reasons": ["chinese_mixing"],
                "register": register,
            }
            repair_allowed = True
            try:
                privacy_guard.validate_and_log(
                    group=group,
                    case_id=case["id"],
                    identity=identity,
                    sample=sample,
                    kind=case["kind"],
                    provider=client.provider,
                    model=client.model,
                    role="exit_repair",
                    fields=repair_fields,
                    primary_provider=client.provider,
                    record_transmission=False,
                )
            except PrivacyViolationError:
                repair_allowed = False
            if repair_allowed:
                rep_out = await client.stream(
                    [
                        {"role": "system", "content": SPEECH_REPAIR_SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    SPEECH_REPAIR_MAX_TOKENS,
                    thinking="disabled",
                    json_output=True,
                    temperature=0.2,
                    turn_t0=t0,
                    call_context={"group": group, "case": case["id"], "identity": identity, "sample": sample, "role": "single_speech_repair"},
                    on_send_attempt=_make_attempt_callback(
                        privacy_guard=privacy_guard,
                        group=group,
                        case=case,
                        identity=identity,
                        sample=sample,
                        role="exit_repair",
                        field_names=tuple(sorted(repair_fields.keys())),
                        primary_provider=client.provider,
                    ),
                )
                raw_calls.append(rep_out.to_call_record("single_speech_repair"))
                cost_dec["exit_repair_cny"] += rep_out.exact_cost_decimal
                repair_end_ms = (time.perf_counter() - t0) * 1000
                if not rep_out.issue:
                    replacements = _parse_repair_payload(rep_out.text, [item.index for item in dirty])
                    if replacements:
                        candidate = reassemble_sentences(split_sentences(speech), replacements)
                        if not _speech_issues(candidate):
                            cand_purity = analyze_speech(candidate, full_user)
                            if cand_purity.clean or cand_purity.hit_count < purity_initial.hit_count:
                                speech = candidate
                                purity_final = cand_purity
                                repair_applied = True

        final_speech_issues = _speech_issues(speech)
        issues.extend(final_speech_issues)
        if not purity_final.clean:
            issues.append("speech_purity_unclean")
        if board.strip() and board.strip() in speech:
            issues.append("artifact_in_speech")
        if EMO_TAG.search(board):
            issues.append("emo_in_board")
        if bool(board.strip()) == is_chat_case:
            issues.append("unexpected_board" if is_chat_case else "missing_board")

        if not final_speech_issues and speech:
            dirty_indices = {item.index for item in purity_final.dirty_sentences}
            clean_indices = [item.index for item in purity_final.sentences if item.index not in dirty_indices]
            if clean_indices:
                first_clean_idx = clean_indices[0]
                if first_clean_idx == 0 and first_dirty and repair_applied and repair_end_ms is not None:
                    first_qualified_sentence_ms = repair_end_ms
                elif first_clean_idx in single_sentence_ready_ms:
                    first_qualified_sentence_ms = single_sentence_ready_ms[first_clean_idx]
                else:
                    first_qualified_sentence_ms = repair_end_ms if (repair_applied and repair_end_ms is not None) else first.t_end_ms
                events.append({
                    "type": "speech.first_sentence_published",
                    "t_ms": round(first_qualified_sentence_ms, 3),
                    "sentence_index": first_clean_idx,
                })
    else:
        issues.append("bad_delimiters")
        spoken, after = _split_at_control(first.text)
        issues.extend(_speech_issues(strip_emotion_tags(spoken).strip()))
        if not is_chat_case:
            issues.append("missing_board")
        elif _sheet_body(after):
            issues.append("unexpected_board")
        first_qualified_sentence_ms = None

    total_ms = (time.perf_counter() - t0) * 1000
    total_cost, total_cost_exact, cb_float, cb_exact = _finalize_cost_fields(cost_dec)
    return {
        "group": group,
        "case": case["id"],
        "identity": identity,
        "sample": sample,
        "kind": case["kind"],
        "source": case["source"],
        "status": "fail" if issues else "pending",
        "routing_outcome": "single",
        "chat_cancelled_before_first_char": False,
        "speech": speech,
        "tts_input": speech,
        "board": board,
        "has_valid_emo": has_valid_emo,
        "pointers": [],
        "pointer_audit": [],
        "emitted_pointer_error_count": 0,
        "verbatim_exact": _verbatim_text_matches(case, board),
        "issues": list(dict.fromkeys(issues)),
        "events": events,
        "router_ms": None,
        "chat_first_visible_ms": round(first_visible_ms, 3) if first_visible_ms is not None else None,
        "paper_slip_ms": None,
        "sheet_ready_ms": None,
        "card_verified_ms": None,
        "speaker_start_ms": None,
        "first_qualified_sentence_ms": (
            round(first_qualified_sentence_ms, 3) if first_qualified_sentence_ms is not None else None
        ),
        "total_ms": round(total_ms, 3),
        "cost_cny": total_cost,
        "cost_cny_exact": total_cost_exact,
        "cost_breakdown": cb_float,
        "cost_breakdown_exact": cb_exact,
        "raw_calls": raw_calls,
        "review": {
            "user": case["user"],
            "material": case["material"],
            "criteria": case["rubric"],
            **({"clock": clock_line} if clock_line else {}),
        },
    }


def build_offline_scripted_handler(cases_by_id: dict[str, dict[str, Any]], *, delay_scale: float = 1.0):
    """Build a deterministic offline mock handler covering router, chat, workshop, speaker, and single."""
    user_to_case = {user_with_material(c): c for c in cases_by_id.values()}
    workshop_to_case = {_format_workshop_user_message(c["user"], c.get("material") or ""): c for c in cases_by_id.values()}
    bare_user_to_case = {c["user"]: c for c in cases_by_id.values()}

    def handler(messages: list[dict[str, str]], opts: dict[str, Any]) -> ScriptedReply:
        sys0 = messages[0]["content"]
        user_msg = next((m["content"] for m in messages if m["role"] == "user"), "")

        if sys0 == ROUTER_SYSTEM_PROMPT:
            case = user_to_case.get(user_msg)
            route = "chat" if (case and case["kind"] == "chat") else "work"
            return ScriptedReply(
                chunks=(json.dumps({"route": route, "reason": "离线脚本分流"}, ensure_ascii=False),),
                initial_delay_s=-1.0 if delay_scale == 0 else 0.005 * delay_scale,
                chunk_delay_s=-1.0,
                cost_cny=0.0004,
            )

        if sys0 == WORKSHOP_SYSTEM_PROMPT:
            case = workshop_to_case.get(user_msg) or user_to_case.get(user_msg)
            payload = _offline_workshop_payload(case)
            return ScriptedReply(
                chunks=(json.dumps(payload, ensure_ascii=False),),
                initial_delay_s=-1.0 if delay_scale == 0 else 0.01 * delay_scale,
                chunk_delay_s=-1.0,
                cost_cny=0.002,
            )

        if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
            return ScriptedReply(
                chunks=(json.dumps({"text": "まず条件を確かめましょう。"}, ensure_ascii=False),),
                initial_delay_s=-1.0 if delay_scale == 0 else 0.005 * delay_scale,
                chunk_delay_s=-1.0,
                cost_cny=0.0005,
            )

        if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
            is_self = "です・ます" in messages[-1]["content"] and "まだ打ち解ける前" in messages[-1]["content"]
            card_line = 1
            for match in re.finditer(r'"sheet_line":\s*(\d+)', user_msg):
                card_line = int(match.group(1))
                break
            if is_self:
                s1 = f"[EMO:intellectual] まず一番重要な点から確認しましょう。[[REF:{card_line}]]\n"
                s2 = f"提示された条件だけでは決めつけられませんよ。[[REF:{card_line}]]"
            else:
                s1 = f"[EMO:intellectual] まず一番大事なところから確認するわよ。[[REF:{card_line}]]\n"
                s2 = f"これだけの条件で決めつけるのは早いわ。[[REF:{card_line}]]"
            return ScriptedReply(
                chunks=(s1, s2),
                initial_delay_s=-1.0 if delay_scale == 0 else 0.01 * delay_scale,
                chunk_delay_s=-1.0 if delay_scale == 0 else 0.002 * delay_scale,
                cost_cny=0.003,
            )

        if len(messages) >= 2 and messages[1]["content"].startswith("【横のシートを使う判断】"):
            case = user_to_case.get(user_msg)
            if case and case["kind"] == "chat":
                return ScriptedReply(
                    chunks=("[EMO:neutral] それは大変でしたね。", "少し休んでからにしましょう。"),
                    initial_delay_s=-1.0 if delay_scale == 0 else 0.02 * delay_scale,
                    chunk_delay_s=-1.0 if delay_scale == 0 else 0.002 * delay_scale,
                    cost_cny=0.005,
                )
            board = (case["material"] or "离线对照图纸。") if case else "离线对照图纸。"
            return ScriptedReply(
                chunks=("[EMO:intellectual] まず条件を確かめましょう。", f"\n[[AMADEUS_SHEET]]\n{board}"),
                initial_delay_s=-1.0 if delay_scale == 0 else 0.025 * delay_scale,
                chunk_delay_s=-1.0 if delay_scale == 0 else 0.002 * delay_scale,
                cost_cny=0.006,
            )

        case = user_to_case.get(user_msg) or bare_user_to_case.get(user_msg)
        return ScriptedReply(
            chunks=("[EMO:neutral] ", "それは大変でしたね。", "少し休んでから考えましょう。"),
            initial_delay_s=0.0 if delay_scale == 0 else 0.02 * delay_scale,
            chunk_delay_s=0.0 if delay_scale == 0 else 0.002 * delay_scale,
            cost_cny=0.005,
            aborted_cost_cny=0.0006,
        )

    return handler


def _safe_offline_quote(mat: str, user: str) -> str:
    """Pick a clean verbatim quote without slicing mid-number or packing multiple quantities."""
    src = mat if mat and mat.strip() else user
    if not src:
        return ""
    first_line = next((ln.strip() for ln in src.replace("\r\n", "\n").splitlines() if ln.strip()), "")
    if not first_line:
        return ""
    parts = [p.strip() for p in re.split(r"[，,。；;！？!?\n]", first_line) if p.strip()]
    for part in parts:
        if len(part) >= 2 and not re.search(r"[0-9０-９一二三四五六七八九十百千万億兆〇零]", part):
            return part[:12]
    m = re.search(r"[^0-9０-９一二三四五六七八九十百千万億兆〇零\s，,。；;：:]{2,12}", first_line)
    if m:
        return m.group(0)
    return parts[0] if parts else first_line[:12]


def _offline_workshop_payload(case: dict[str, Any] | None) -> dict[str, Any]:
    if case is None:
        return {
            "sheet": {"kind": "draft", "paragraphs": [{"id": "P1", "text": "离线草稿。"}]},
            "computations": [],
            "decision_card": {"user_emotion": {"present": False, "quote": "", "ja_note": ""}, "facts": [], "critique_points": []},
        }
    kind = case["kind"]
    mat = case.get("material") or ""
    quote = _safe_offline_quote(mat, case["user"])
    if case["id"] in VERBATIM_CASE_IDS and mat:
        return {
            "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            "computations": [],
            "decision_card": {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "原文をそのまま控え済みです",
                    "sheet_line_ref": "S1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "条件の抜け落ちを確認する必要があります",
                    "sheet_line_ref": "S1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "ja_glossary": [],
            },
        }
    if kind == "code":
        code = "def solve(items):\n    return [x for x in items if x is not None]\n"
        lang = "python"
        if "PowerShell" in case["user"]:
            lang = "powershell"
            code = "Get-ChildItem -File -Filter '*.csv' | Select-Object Name, Length"
        return {
            "sheet": {"kind": "code", "title": "实现代码", "language": lang, "code": code, "notes": [{"id": "N1", "text": "未执行，仅语法校验"}]},
            "computations": [],
            "decision_card": {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "境界条件を明示的に処理しています",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "境界値の扱いを先に確かめるべきです",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "ja_glossary": [],
            },
        }
    if case["id"] == "H07":
        return {
            "sheet": {"kind": "draft", "plain_copy": True, "paragraphs": [{"id": "P1", "text": f"关于接口字段变更说明：{quote}"}]},
            "computations": [],
            "decision_card": {
                "user_emotion": {"present": True, "quote": "真是气死我了", "ja_note": "理不尽な指摘に腹を立てている"},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "金曜日に最新版を共有済みです",
                    "sheet_line_ref": "P1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "相手が旧版のスクリーンショットを参照しています",
                    "sheet_line_ref": "P1",
                    "evidence": [{"kind": "source_quote", "quote": quote}],
                }],
                "ja_glossary": [],
            },
        }
    return {
        "sheet": {
            "kind": "table",
            "title": "条件整理表",
            "columns": ["项目", "关键信息"],
            "rows": [{"id": "R1", "cells": [case["id"], quote]}],
        },
        "computations": [],
        "decision_card": {
            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
            "facts": [{
                "id": "F1",
                "ja_phrase": "主要条件を整理済みです",
                "sheet_line_ref": "R1",
                "evidence": [{"kind": "source_quote", "quote": quote}],
            }],
            "critique_points": [{
                "id": "K1",
                "ja_point": "前提条件の抜けをまず確認すべきです",
                "sheet_line_ref": "R1",
                "evidence": [{"kind": "source_quote", "quote": quote}],
            }],
            "ja_glossary": [],
        },
    }


async def run_group(
    runtime: Any,
    *,
    group: str,
    cases: list[dict[str, Any]],
    samples: int,
    clients: GroupClients,
    privacy_guard: OutboundFieldGuard,
    out_dir: Path | None = None,
    compiled_cache: dict[tuple[str, str], tuple[str, str, str]] | None = None,
    progress: bool = False,
    collected_rows: list[dict[str, Any]] | None = None,
    stop_on_privacy_violation: bool = False,
) -> list[dict[str, Any]]:
    cache = compiled_cache if compiled_cache is not None else {}
    rows: list[dict[str, Any]] = []
    for sample in range(1, samples + 1):
        for idx, case in enumerate(cases):
            identities = product.IDENTITIES[:: 1 if (sample + idx) % 2 == 0 else -1]
            for identity in identities:
                cache_key = (case["id"], identity)
                if cache_key not in cache:
                    compiled = await product.messages_for(
                        runtime, identity, [{"role": "user", "content": user_with_material(case)}]
                    )
                    persona = compiled[0]["content"]
                    tail = (
                        compiled[-1]["content"]
                        if len(compiled) > 1 and compiled[-1]["role"] == "system"
                        else ""
                    )
                    clock_line = product.clock_from_messages(compiled)
                    cache[cache_key] = (persona, tail, clock_line)
                persona, tail, clock_line = cache[cache_key]
                if group in {"B0", "B0d"}:
                    row = await run_baseline_turn(
                        case,
                        group=group,
                        identity=identity,
                        sample=sample,
                        persona=persona,
                        tail=tail,
                        clock_line=clock_line,
                        client=clients.chat,
                        privacy_guard=privacy_guard,
                    )
                else:
                    row = await run_pilot_turn(
                        case,
                        group=group,
                        identity=identity,
                        sample=sample,
                        persona=persona,
                        tail=tail,
                        clock_line=clock_line,
                        clients=clients,
                        privacy_guard=privacy_guard,
                    )
                rows.append(row)
                if collected_rows is not None:
                    collected_rows.append(row)
                if out_dir is not None:
                    with (out_dir / "samples.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                        stream.flush()
                if progress:
                    print(
                        f"[{group} {case['id']} {identity} s{sample}] "
                        f"route={row.get('routing_outcome')} issues={row.get('issues')} "
                        f"first_ms={row.get('first_qualified_sentence_ms')} total_ms={row.get('total_ms')} "
                        f"cost=¥{row.get('cost_cny', 0):.5f}",
                        file=sys.stderr,
                        flush=True,
                    )
                if stop_on_privacy_violation and "unauthorized_cross_provider_attempt" in (row.get("issues") or ()):
                    raise StopRun(f"privacy: 检测到未授权跨厂尝试（{group} {case['id']} {identity} s{sample}），立即停机")
    return rows


def build_offline_clients(group: str, cases: list[dict[str, Any]], *, delay_scale: float = 1.0) -> GroupClients:
    cases_by_id = {c["id"]: c for c in cases}
    handler = build_offline_scripted_handler(cases_by_id, delay_scale=delay_scale)
    gemini = FakeStreamingClient(provider="commandcode", model=GEMINI_COMMANDCODE_MODEL, handler=handler)
    deepseek = FakeStreamingClient(provider="deepseek", model=DEEPSEEK_MODEL, handler=handler)
    if group == "B0":
        return GroupClients("B0", gemini, gemini, gemini, gemini, gemini)
    if group == "E1":
        return GroupClients("E1", gemini, gemini, gemini, gemini, gemini)
    if group == "E2":
        return GroupClients("E2", gemini, gemini, deepseek, gemini, gemini)
    if group == "E3":
        return GroupClients("E3", deepseek, deepseek, deepseek, deepseek, deepseek)
    return GroupClients("B0d", deepseek, deepseek, deepseek, deepseek, deepseek)


def _collect_unattached_calls(
    clients_used: list[Any],
    all_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str]:
    attached: set[tuple[str, int]] = set()
    for row in all_rows:
        for call in row.get("raw_calls") or ():
            if call.get("provider") and type(call.get("ledger_call")) is int:
                attached.add((str(call["provider"]), call["ledger_call"]))
    unattached: list[dict[str, Any]] = []
    total_dec = Decimal(0)
    seen_clients: set[int] = set()
    for client in clients_used:
        if client is None or id(client) in seen_clients:
            continue
        seen_clients.add(id(client))
        for meta in getattr(client, "calls", ()):
            call_id = meta.get("call")
            prov = str(meta.get("provider") or getattr(client, "provider", ""))
            if type(call_id) is int and (prov, call_id) in attached:
                continue
            cost_str = (
                meta.get("charged_cny_estimate")
                or meta.get("retained_reserve_cny")
                or meta.get("reserved_cny")
                or "0"
            )
            try:
                total_dec += Decimal(str(cost_str))
            except Exception:
                pass
            unattached.append({
                "provider": prov,
                "ledger_call": call_id,
                "state": meta.get("state", "reserved"),
                "group": meta.get("group"),
                "case": meta.get("case"),
                "identity": meta.get("identity"),
                "sample": meta.get("sample"),
                "role": meta.get("role"),
                "cost_cny_exact": str(cost_str),
            })
    return unattached, str(total_dec)


async def _run_cli_async(
    args,
    cases,
    out_dir,
    revision,
    *,
    live_config: dict[str, Any] | None = None,
    guard=None,
):
    started_at_utc = utc_now().isoformat()
    if guard is not None:
        guard.install()
    try:
        return await _run_cli_body(
            args, cases, out_dir, revision, started_at_utc, live_config=live_config, guard=guard,
        )
    finally:
        if guard is not None and hasattr(guard, "deactivate"):
            guard.deactivate()


async def _run_cli_body(
    args,
    cases,
    out_dir,
    revision,
    started_at_utc,
    *,
    live_config: dict[str, Any] | None = None,
    guard=None,
):
    runtime = await product.init()
    live_clients_by_group = None
    all_client_instances: list[Any] = []
    if live_config is not None:
        from app.services.model_catalog import model_catalog

        cc_client = (
            LiveCommandCodeStreamClient(
                key=live_config["cc_key"],
                guard=guard,
                cap_cny=live_config["rem_cc"],
                ledger=live_config["cc_ledger"],
                model=GEMINI_COMMANDCODE_MODEL,
                input_usd=Decimal(GEMINI_INPUT_USD),
                output_usd=Decimal(GEMINI_OUTPUT_USD),
            )
            if live_config["need_gemini"]
            else None
        )
        ds_client = (
            LiveDeepSeekStreamClient(
                key=live_config["ds_key"],
                guard=guard,
                price=model_catalog.pricing_for("deepseek", DEEPSEEK_MODEL),
                cap_cny=live_config["rem_ds"],
                ledger=live_config["ds_ledger"],
                allow_peak=args.allow_peak,
            )
            if live_config["need_deepseek"]
            else None
        )
        all_client_instances.extend(c for c in (cc_client, ds_client) if c is not None)
        live_clients_by_group = {}
        for g in args.groups:
            if g in {"B0", "E1"}:
                live_clients_by_group[g] = GroupClients(g, cc_client, cc_client, cc_client, cc_client, cc_client)
            elif g == "E2":
                live_clients_by_group[g] = GroupClients(g, cc_client, cc_client, ds_client, cc_client, cc_client)
            else:
                live_clients_by_group[g] = GroupClients(g, ds_client, ds_client, ds_client, ds_client, ds_client)

    privacy_guard = OutboundFieldGuard()
    compiled_cache: dict[tuple[str, str], tuple[str, str, str]] = {}
    all_rows: list[dict[str, Any]] = []
    stop_reason: str | None = None

    try:
        for group in args.groups:
            if live_clients_by_group is not None:
                clients = live_clients_by_group[group]
            else:
                clients = build_offline_clients(group, cases)
                all_client_instances.extend((clients.chat, clients.workshop))
            await run_group(
                runtime,
                group=group,
                cases=cases,
                samples=args.samples,
                clients=clients,
                privacy_guard=privacy_guard,
                out_dir=out_dir,
                compiled_cache=compiled_cache,
                progress=(args.mode == "live"),
                collected_rows=all_rows,
                stop_on_privacy_violation=(args.mode == "live"),
            )
    except StopRun as exc:
        stop_reason = str(exc)

    finished_at_utc = utc_now().isoformat()
    privacy_by_group = {g: privacy_guard.summarize(group=g) for g in args.groups}
    scored = score_pilot610(all_rows, privacy_summaries=privacy_by_group, stopped=bool(stop_reason))
    unattached_calls, unattached_cost_exact = _collect_unattached_calls(all_client_instances, all_rows)

    export_meta = None
    pick_meta = None
    export_skipped_reason = None
    if stop_reason is None:
        if out_dir is not None and all_rows and args.export_blind:
            try:
                export_meta = export_blind_review_packs(all_rows, out_dir, expected_samples=args.samples)
            except ValueError as exc:
                export_skipped_reason = str(exc)
        if out_dir is not None and all_rows and args.export_u_pick:
            try:
                pick_meta = export_u_blind_pick_packs(all_rows, out_dir)
            except ValueError as exc:
                export_skipped_reason = f"{export_skipped_reason}; {exc}" if export_skipped_reason else str(exc)
    elif args.export_blind or args.export_u_pick:
        export_skipped_reason = "run_stopped_incomplete"

    summary = {
        "revision": revision,
        "started_at_utc": started_at_utc,
        "finished_at_utc": finished_at_utc,
        "mode": args.mode,
        "split": args.split,
        "groups": list(args.groups),
        "samples_per_cell": args.samples,
        "case_ids": [c["id"] for c in cases],
        "completed_rows": len(all_rows),
        "stop_reason": stop_reason,
        "blocked_network": guard.blocked if guard is not None else [],
        "privacy": privacy_by_group,
        "outbound_audit_total": len(privacy_guard.entries),
        "unattached_stopped_calls": unattached_calls,
        "unattached_stopped_cost_cny": unattached_cost_exact,
        "telemetry_by_group": {
            g: group_telemetry([r for r in all_rows if r["group"] == g]) for g in args.groups
        },
        "denominator_by_group": {
            g: verify_blind_denominator([r for r in all_rows if r["group"] == g], expected_samples=args.samples)
            for g in args.groups
        },
        "score": scored,
        "blind_export": export_meta,
        "u_blind_pick_export": pick_meta,
        "export_skipped_reason": export_skipped_reason,
    }
    if out_dir is not None:
        write_json(out_dir / "summary.json", summary)
        write_json(out_dir / "outbound-audit.json", [e.to_dict() for e in privacy_guard.entries])
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    has_violation = any(p["violations"] > 0 for p in privacy_by_group.values())
    return 1 if stop_reason or has_violation or (guard is not None and guard.blocked) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--groups", default="E1,E2,E3", help="逗号分隔的组别：B0,E1,E2,E3,B0d")
    parser.add_argument("--split", choices=("tuning", "blind", "custom"), default="tuning")
    parser.add_argument("--cases", help="仅 --split custom：逗号分隔的题号")
    parser.add_argument("--extra-cases", action="append", type=Path, default=[], help="外部题库 JSON（如 H01-H08）")
    parser.add_argument("--samples", type=int)
    parser.add_argument("--allow-blind", action="store_true", help="冻结提交后显式允许在盲测集运行")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ops-root", type=Path)
    parser.add_argument("--cap-cny", type=Decimal, help="单供应商运行时的累计上限简写")
    parser.add_argument(
        "--gemini-cap-cny",
        type=Decimal,
        default=None,
        help="可选：Command Code 标价预算上限（默认不按标价拦停，仅在服务端返回额度耗尽时停机）",
    )
    parser.add_argument("--deepseek-cap-cny", type=Decimal, default=Decimal(DEEPSEEK_CASH_CAP_CNY))
    parser.add_argument("--allow-peak", action="store_true", help="仅调试允许峰价；正式实跑必须谷价")
    parser.add_argument("--export-blind", action="store_true")
    parser.add_argument("--export-u-pick", action="store_true")
    args = parser.parse_args(argv)

    groups = tuple(dict.fromkeys(g.strip() for g in args.groups.split(",") if g.strip()))
    if not groups or any(g not in PILOT_GROUPS for g in groups):
        parser.error(f"--groups 仅允许 {','.join(PILOT_GROUPS)}")
    args.groups = groups

    if args.samples is None:
        args.samples = 2 if args.split == "blind" else 1
    if args.samples < 1:
        parser.error("--samples 必须 >= 1")

    case_ids = None
    if args.split == "custom":
        if not args.cases:
            parser.error("--split custom 需要 --cases")
        case_ids = tuple(dict.fromkeys(x.strip() for x in args.cases.split(",") if x.strip()))
    elif args.cases:
        parser.error("--cases 仅允许搭配 --split custom")

    if args.mode == "live" and args.split == "blind" and not args.allow_blind:
        parser.error("冻结前不许在盲测集实跑（冻结后需显式传 --allow-blind）")

    all_cases = load_dual_cases(args.extra_cases)
    try:
        cases = select_cases(all_cases, split=args.split, case_ids=case_ids)
    except ValueError as exc:
        parser.error(str(exc))

    if args.mode == "live":
        matched_blind_ids: list[str] = []
        tampered_or_renamed: list[str] = []
        for c in cases:
            cid = str(c["id"])
            fp = _case_content_fingerprint(c)
            expected_meta = FROZEN_BLIND_MANIFEST.get(cid)
            fp_owner = _FROZEN_BLIND_HASH_TO_ID.get(fp)
            if expected_meta is not None or fp_owner is not None:
                matched_blind_ids.append(cid)
            if expected_meta is not None:
                if c.get("kind") != expected_meta["kind"] or fp != expected_meta["sha256"]:
                    tampered_or_renamed.append(f"{cid}(内容或题型与冻结清单不一致)")
            elif fp_owner is not None:
                tampered_or_renamed.append(f"{cid}(命中冻结盲测题 {fp_owner} 指纹)")
        if matched_blind_ids or args.split == "blind":
            if not args.allow_blind:
                parser.error(
                    f"冻结前不许在盲测集实跑（命中题号: {', '.join(matched_blind_ids) or args.split}；冻结后需显式传 --allow-blind）"
                )
            if args.samples != 2:
                parser.error("正式盲测必须锁死两次采样（--samples 2）")
            if tampered_or_renamed:
                parser.error(f"冻结盲测清单核验失败: {', '.join(tampered_or_renamed)}")

    out_dir = path_guard(args.output) if args.output else None
    if out_dir and out_dir.is_relative_to(BACKEND.parent):
        parser.error("--output 必须位于产品仓目录之外")

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=BACKEND, text=True).strip()

    with ExitStack() as stack:
        live_config = None
        guard = None
        if args.mode == "live":
            if out_dir is None:
                parser.error("live 模式必须指定 --output")
            need_gemini = any(g in {"B0", "E1", "E2"} for g in groups)
            need_deepseek = any(g in {"E2", "E3", "B0d"} for g in groups)
            if args.cap_cny is not None:
                if need_gemini and need_deepseek:
                    parser.error("跨厂组请分别使用 --gemini-cap-cny 和 --deepseek-cap-cny")
                if need_gemini:
                    args.gemini_cap_cny = args.cap_cny
                if need_deepseek:
                    args.deepseek_cap_cny = args.cap_cny
            if need_gemini and args.gemini_cap_cny is not None and (not args.gemini_cap_cny.is_finite() or args.gemini_cap_cny <= Decimal(0)):
                parser.error("--gemini-cap-cny 须为有限正数")
            if need_deepseek and (not args.deepseek_cap_cny.is_finite() or not Decimal(0) < args.deepseek_cap_cny <= Decimal(DEEPSEEK_CASH_CAP_CNY)):
                parser.error(f"--deepseek-cap-cny 须在 (0, {DEEPSEEK_CASH_CAP_CNY}] 内")
            if need_deepseek and not args.allow_peak and not has_dual_window(utc_now()):
                parser.error("DeepSeek 实跑只在谷价窗口启动（距下个峰窗至少 2.5 小时）")

            cc_key = os.environ.get("COMMANDCODE_API_KEY", "").strip() if need_gemini else ""
            ds_key = os.environ.get("DEEPSEEK_API_KEY", "").strip() if need_deepseek else ""
            if need_gemini and not cc_key:
                parser.error("环境变量 COMMANDCODE_API_KEY 未设置")
            if need_deepseek and not ds_key:
                parser.error("环境变量 DEEPSEEK_API_KEY 未设置")

            raw_ledger_root = (args.ops_root or Path.cwd()) / "_local-artifacts" / "610-eval"
            try:
                compatible.reject_linked_path(raw_ledger_root.absolute() / ".usage.lock")
                compatible.reject_linked_path(args.output.absolute())
            except (ValueError, OSError):
                parser.error("无法核实累计用量：账本路径不能包含符号链接或目录联接")

            ops = path_guard(args.ops_root or Path.cwd())
            ledger_root = path_guard(ops / "_local-artifacts" / "610-eval")
            if not out_dir.is_relative_to(ledger_root) or out_dir == ledger_root:
                parser.error("live 产物须位于 <ops-root>/_local-artifacts/610-eval 下")
            ledger_root.mkdir(parents=True, exist_ok=True)
            try:
                stack.enter_context(budget.lock(ledger_root))
            except (LockException, OSError):
                parser.error("已有另一 [610] 实跑持有账本锁")

            cc_root = ledger_root / "commandcode"
            ds_root = ledger_root / "deepseek"
            try:
                cc_prior = pilot610_prior_usage(cc_root)
                ds_prior = pilot610_prior_usage(ds_root)
                rem_cc = (args.gemini_cap_cny - cc_prior) if args.gemini_cap_cny is not None else None
                rem_ds = args.deepseek_cap_cny - ds_prior
            except (ValueError, OSError) as exc:
                parser.error(f"无法确认剩余额度，停止运行: {exc}")
            if need_gemini and rem_cc is not None and rem_cc <= 0:
                parser.error("Gemini 标价累计预算已用尽")
            if need_deepseek and rem_ds <= 0:
                parser.error("DeepSeek 实扣累计预算已用尽")

            hosts: list[str] = []
            if need_gemini:
                hosts.append("api.commandcode.ai")
            if need_deepseek:
                hosts.append(DEEPSEEK_HOST)
            guard = MultiHostNetworkGuard(tuple(hosts))

            out_dir.mkdir(parents=True, exist_ok=False)
            live_config = {
                "need_gemini": need_gemini,
                "need_deepseek": need_deepseek,
                "cc_key": cc_key,
                "ds_key": ds_key,
                "rem_cc": rem_cc,
                "rem_ds": rem_ds,
                "cc_ledger": cc_root / out_dir.name / "usage.jsonl",
                "ds_ledger": ds_root / out_dir.name / "usage.jsonl",
            }
        else:
            guard = MultiHostNetworkGuard(())
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=False)

        temp_root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="amadeus-610-")))
        env = isolated_environ(run_root=temp_root, candidate=temp_root / "data", backend_port=18610, frontend_port=18611)
        original_local = os.environ.get("LOCALAPPDATA")
        if original_local:
            env["AMADEUS_239_ORIGINAL_LOCALAPPDATA"] = original_local
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        with patch.dict(os.environ, env, clear=True), asyncio.Runner() as runner:
            return runner.run(
                _run_cli_async(
                    args,
                    cases,
                    out_dir,
                    revision,
                    live_config=live_config,
                    guard=guard,
                )
            )


if __name__ == "__main__":
    raise SystemExit(main())
