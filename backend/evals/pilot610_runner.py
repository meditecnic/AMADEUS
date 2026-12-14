"""Speculative parallel dual-track pilot ([610]) pipeline, offline runner, and CLI."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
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
    parse_speaker_sentences,
    strip_control_prefix_for_visible_check,
    verify_pointer,
)
from pilot610_privacy import OutboundFieldGuard  # noqa: E402
from pilot610_prompts import (  # noqa: E402
    BLIND_CASE_IDS,
    DEEPSEEK_CASH_CAP_CNY,
    EXIT_REPAIR_MAX_TOKENS,
    EXIT_REPAIR_SYSTEM_PROMPT,
    GEMINI_COMMANDCODE_MODEL,
    GEMINI_INPUT_USD,
    GEMINI_LIST_CAP_CNY,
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
    _speech_issues,
    single_instruction,
    single_tail_reminder,
    speech_prefix,
    split_single,
    user_with_material,
    write_json,
)
from transport import HOST as DEEPSEEK_HOST, MODEL as DEEPSEEK_MODEL  # noqa: E402

_SENTENCE_END_CHARS = frozenset("。！？!?")
_REQUIRED_CASE_KEYS = frozenset({"id", "kind", "user", "material", "rubric", "source"})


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


def _extract_first_complete_sentence(visible_text: str) -> str | None:
    spans = split_sentences(visible_text)
    if not spans:
        return None
    if len(spans) >= 2:
        return spans[0].text
    first = spans[0].text
    if first and first[-1] in _SENTENCE_END_CHARS:
        return first
    return None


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
    return cleaned or None


def _format_workshop_user_message(user_text: str, material_text: str) -> str:
    if material_text:
        return (
            f'【用户原话（source="user"）】\n{user_text}\n\n'
            f'【附带材料（source="material"）】\n{material_text}'
        )
    return f'【用户原话（source="user"）】\n{user_text}'


def _persona_forbidden_markers(persona: str) -> tuple[str, ...]:
    markers: list[str] = []
    for line in (persona or "").splitlines():
        stripped = line.strip()
        if len(stripped) >= 16:
            markers.append(stripped[:32])
            break
    return tuple(markers)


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
) -> tuple[str | None, StreamOutcome]:
    register = "polite" if identity == "self" else "plain"
    card_excerpt = verified_card.to_speaker_payload() if verified_card is not None else {}
    details = {
        "flagged_tokens": list(check.purity_flags),
        "dump_spans": list(check.dump_spans),
        "card_mismatches": list(check.card_mismatches),
        "empty_deixis": list(check.empty_deixis),
        "code_syntax": list(check.code_syntax),
    }
    fields = {
        "repair_instruction": EXIT_REPAIR_SYSTEM_PROMPT,
        "dirty_sentence": sentence,
        "failure_reasons": list(check.reasons),
        "failure_details": details,
        "verified_card_excerpt": card_excerpt,
        "register": register,
    }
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
    )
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
    outcome = await repair_client.stream(
        messages,
        EXIT_REPAIR_MAX_TOKENS,
        thinking="disabled",
        json_output=True,
        temperature=0.2,
        turn_t0=t0,
    )
    if outcome.issue:
        return None, outcome
    return _parse_single_repair_json(outcome.text), outcome


def _verbatim_matches(case: dict[str, Any], board: str) -> bool | None:
    if case["id"] not in VERBATIM_CASE_IDS:
        return None
    expected = (case.get("material") or "").replace("\r\n", "\n")
    actual = (board or "").replace("\r\n", "\n")
    return actual == expected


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
    forbidden = (*_persona_forbidden_markers(persona), *extra_forbidden_markers)

    events: list[dict[str, Any]] = []
    raw_calls: list[dict[str, Any]] = []
    cost_breakdown = {
        "chat_completed_cny": 0.0,
        "chat_aborted_cny": 0.0,
        "chat_fallback_discarded_cny": 0.0,
        "router_work_cny": 0.0,
        "router_exit_cny": 0.0,
        "workshop_cny": 0.0,
        "speaker_cny": 0.0,
        "exit_repair_cny": 0.0,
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
    )
    router_messages = [
        {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
        {"role": "user", "content": full_user},
    ]

    chat_cancel_event = asyncio.Event()
    chat_emitted = False
    chat_cancelled_before_emit = False
    chat_first_visible_ms: float | None = None
    chat_s1_qualified_ms: float | None = None
    chat_first_sentence_published = False
    chat_markup_intercepted_pre_publish = False
    chat_markup_blocked_post_publish = False
    chat_acc = ""

    def on_chat_delta(chunk: str) -> bool:
        nonlocal chat_acc, chat_emitted, chat_first_visible_ms, chat_s1_qualified_ms
        nonlocal chat_first_sentence_published, chat_markup_intercepted_pre_publish
        nonlocal chat_markup_blocked_post_publish
        if chat_cancelled_before_emit:
            return False
        chat_acc += chunk
        visible = strip_control_prefix_for_visible_check(chat_acc)
        if not chat_first_sentence_published and contains_table_or_code(chat_acc):
            chat_markup_intercepted_pre_publish = True
            chat_cancel_event.set()
            return False
        if chat_first_sentence_published and contains_table_or_code(chat_acc):
            chat_markup_blocked_post_publish = True
            chat_cancel_event.set()
            return False
        if visible and not chat_emitted:
            chat_emitted = True
            chat_first_visible_ms = (time.perf_counter() - t0) * 1000
        if visible and not chat_first_sentence_published:
            s1 = _extract_first_complete_sentence(visible)
            if s1 is not None:
                check = check_exit_sentence(s1, full_user, verified_card=None)
                if check.passed:
                    chat_first_sentence_published = True
                    chat_s1_qualified_ms = (time.perf_counter() - t0) * 1000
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
        cost_breakdown["router_work_cny"] += router_outcome.cost_cny
        if not chat_emitted:
            chat_cancelled_before_emit = True
            chat_cancel_event.set()
            paper_slip_ms = (time.perf_counter() - t0) * 1000
            events.append({"type": "sheet.preparing", "t_ms": round(paper_slip_ms, 3)})
            chat_outcome = await chat_task
            raw_calls.append(chat_outcome.to_call_record("chat_aborted"))
            cost_breakdown["chat_aborted_cny"] += chat_outcome.cost_cny
            routing_outcome = "work_routed"
            run_work_pipeline = True
        else:
            chat_outcome = await chat_task
            raw_calls.append(chat_outcome.to_call_record("chat_completed"))
            cost_breakdown["chat_completed_cny"] += chat_outcome.cost_cny
            routing_outcome = "late_miss"
            run_work_pipeline = False
    else:
        cost_breakdown["router_exit_cny"] += router_outcome.cost_cny
        chat_outcome = await chat_task
        if chat_markup_intercepted_pre_publish and not chat_first_sentence_published:
            raw_calls.append(chat_outcome.to_call_record("chat_fallback_discarded"))
            cost_breakdown["chat_fallback_discarded_cny"] += chat_outcome.cost_cny
            paper_slip_ms = (time.perf_counter() - t0) * 1000
            events.append({"type": "sheet.preparing", "t_ms": round(paper_slip_ms, 3)})
            routing_outcome = "chat_fallback_to_work"
            run_work_pipeline = True
        else:
            raw_calls.append(chat_outcome.to_call_record("chat_completed"))
            cost_breakdown["chat_completed_cny"] += chat_outcome.cost_cny
            routing_outcome = (
                "chat_post_publish_markup_blocked" if chat_markup_blocked_post_publish else "chat_direct"
            )
            run_work_pipeline = False

    if not run_work_pipeline:
        if chat_outcome.issue and chat_outcome.issue != "cancelled":
            issues.append(chat_outcome.issue)
        raw_text = chat_outcome.text
        if chat_markup_blocked_post_publish:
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

        for idx, span in enumerate(spans):
            check = check_exit_sentence(span.text, full_user, verified_card=None)
            if check.passed:
                published_sentences.append(span.text)
                if first_qualified_sentence_ms is None:
                    first_qualified_sentence_ms = (
                        chat_s1_qualified_ms if (idx == 0 and chat_s1_qualified_ms is not None)
                        else (time.perf_counter() - t0) * 1000
                    )
                exit_audits.append({"index": idx, "action": "pass", "check": check.to_dict()})
                continue

            repaired_text, rep_out = await _repair_exit_sentence(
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
            )
            raw_calls.append(rep_out.to_call_record("exit_repair"))
            cost_breakdown["exit_repair_cny"] += rep_out.cost_cny
            if repaired_text:
                recheck = check_exit_sentence(repaired_text, full_user, verified_card=None)
                if recheck.passed:
                    published_sentences.append(repaired_text)
                    if first_qualified_sentence_ms is None:
                        first_qualified_sentence_ms = (time.perf_counter() - t0) * 1000
                    exit_audits.append({"index": idx, "action": "repaired", "initial": check.to_dict(), "recheck": recheck.to_dict()})
                    continue
            exit_audits.append({"index": idx, "action": "dropped", "initial": check.to_dict()})

        final_speech = "".join(published_sentences)
        if not published_sentences:
            issues.append("all_sentences_dropped")
        issues.extend(_speech_issues(final_speech))
        if not is_chat_case:
            issues.append("missing_board")
        total_ms = (time.perf_counter() - t0) * 1000
        total_cost = round(sum(cost_breakdown.values()), 6)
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
            "verbatim_exact": _verbatim_matches(case, ""),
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
            "cost_breakdown": {k: round(v, 6) for k, v in cost_breakdown.items()},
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
    )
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
    )
    raw_calls.append(workshop_outcome.to_call_record("workshop"))
    cost_breakdown["workshop_cny"] += workshop_outcome.cost_cny
    if workshop_outcome.issue:
        issues.append(workshop_outcome.issue)

    workshop_payload = parse_workshop_json(workshop_outcome.text)
    if workshop_payload is None:
        issues.extend(("workshop_invalid_json", "missing_board"))
        total_ms = (time.perf_counter() - t0) * 1000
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
            "verbatim_exact": _verbatim_matches(case, ""),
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
            "cost_cny": round(sum(cost_breakdown.values()), 6),
            "cost_breakdown": {k: round(v, 6) for k, v in cost_breakdown.items()},
            "raw_calls": raw_calls,
            "workshop_raw_preview": workshop_outcome.text[:800],
            "review": {
                "user": case["user"],
                "material": case["material"],
                "criteria": case["rubric"],
                **({"clock": clock_line} if clock_line else {}),
            },
        }

    verified_sheet: VerifiedSheet = build_verified_sheet(
        workshop_payload.get("sheet"),
        workshop_payload.get("computations"),
        user_text,
        material_text,
    )
    sheet_ready_ms = (time.perf_counter() - t0) * 1000
    events.append({"type": "sheet.ready", "t_ms": round(sheet_ready_ms, 3), "valid": verified_sheet.valid})
    if not verified_sheet.valid:
        issues.extend(verified_sheet.issues)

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
    speaker_s1_checked = False
    speaker_s1_qualified_ms: float | None = None

    def on_speaker_delta(chunk: str) -> bool:
        nonlocal speaker_acc, speaker_s1_checked, speaker_s1_qualified_ms
        speaker_acc += chunk
        if speaker_s1_checked:
            return True
        candidate_text: str | None = None
        if "\n" in speaker_acc:
            first_line = speaker_acc.split("\n", 1)[0].strip()
            if first_line:
                parsed_first = parse_speaker_sentences(first_line)
                if parsed_first.sentences:
                    candidate_text = parsed_first.sentences[0].text
        else:
            visible = strip_control_prefix_for_visible_check(speaker_acc)
            s1 = _extract_first_complete_sentence(visible)
            if s1 is not None:
                candidate_text = s1
        if candidate_text:
            speaker_s1_checked = True
            s1_check = check_exit_sentence(candidate_text, full_user, verified_card, verified_sheet)
            if s1_check.passed:
                speaker_s1_qualified_ms = (time.perf_counter() - t0) * 1000
        return True

    speaker_outcome: StreamOutcome = await clients.speaker.stream(
        speaker_messages,
        SPEAKER_MAX_TOKENS,
        thinking="disabled",
        json_output=False,
        on_delta=on_speaker_delta,
        turn_t0=t0,
    )
    raw_calls.append(speaker_outcome.to_call_record("speaker"))
    cost_breakdown["speaker_cny"] += speaker_outcome.cost_cny
    if speaker_outcome.issue:
        issues.append(speaker_outcome.issue)

    parsed = parse_speaker_sentences(speaker_outcome.text)
    issues.extend(parsed.protocol_issues)

    published_sentences = []
    emitted_pointers: list[dict[str, Any]] = []
    pointer_audit: list[dict[str, Any]] = []
    exit_audits = []

    for sent in parsed.sentences:
        check = check_exit_sentence(sent.text, full_user, verified_card, verified_sheet)
        final_text: str | None = None
        if check.passed:
            final_text = sent.text
            if first_qualified_sentence_ms is None:
                first_qualified_sentence_ms = (
                    speaker_s1_qualified_ms if (sent.index == 0 and speaker_s1_qualified_ms is not None)
                    else (time.perf_counter() - t0) * 1000
                )
            exit_audits.append({"index": sent.index, "action": "pass", "check": check.to_dict()})
        else:
            repaired_text, rep_out = await _repair_exit_sentence(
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
            )
            raw_calls.append(rep_out.to_call_record("exit_repair"))
            cost_breakdown["exit_repair_cny"] += rep_out.cost_cny
            if repaired_text:
                recheck = check_exit_sentence(repaired_text, full_user, verified_card, verified_sheet)
                if recheck.passed:
                    final_text = repaired_text
                    if first_qualified_sentence_ms is None:
                        first_qualified_sentence_ms = (time.perf_counter() - t0) * 1000
                    exit_audits.append({
                        "index": sent.index, "action": "repaired",
                        "initial": check.to_dict(), "recheck": recheck.to_dict(),
                    })
                else:
                    exit_audits.append({
                        "index": sent.index, "action": "dropped",
                        "initial": check.to_dict(), "recheck": recheck.to_dict(),
                    })
            else:
                exit_audits.append({"index": sent.index, "action": "dropped", "initial": check.to_dict()})

        if final_text is None:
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

    final_speech = "".join(published_sentences)
    if not published_sentences:
        issues.append("all_sentences_dropped")
    issues.extend(_speech_issues(final_speech))
    if verified_sheet.board.strip() and verified_sheet.board.strip() in final_speech:
        issues.append("artifact_in_speech")
    if bool(verified_sheet.board.strip()) == is_chat_case:
        issues.append("unexpected_board" if is_chat_case else "missing_board")

    total_ms = (time.perf_counter() - t0) * 1000
    total_cost = round(sum(cost_breakdown.values()), 6)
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
        "sheet_lines": [item.to_dict() for item in verified_sheet.lines],
        "sheet_corrections": list(verified_sheet.corrections),
        "computations": {cid: comp.to_dict() for cid, comp in verified_sheet.computations.items()},
        "rejected_computations": list(verified_sheet.rejected_computations),
        "decision_card_audit": verified_card.to_audit_dict(),
        "has_valid_emo": parsed.has_valid_emo,
        "pointers": emitted_pointers,
        "pointer_audit": pointer_audit,
        "emitted_pointer_error_count": 0,
        "blocked_pointer_count": sum(1 for p in pointer_audit if not p["valid"]),
        "verbatim_exact": _verbatim_matches(case, verified_sheet.board),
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
        "cost_breakdown": {k: round(v, 6) for k, v in cost_breakdown.items()},
        "raw_calls": raw_calls,
        "exit_audit": exit_audits,
        **({"workshop_raw_preview": workshop_outcome.text[:800]} if not verified_sheet.valid else {}),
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
    """Execute one existing single-stream baseline turn (B0 / B0d) with identical timing points."""
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    t0 = time.perf_counter()
    full_user = user_with_material(case)
    is_chat_case = case["kind"] == "chat"
    single_inst = single_instruction(identity)
    single_tail = single_tail_reminder(identity, tail)

    privacy_guard.validate_and_log(
        group=group,
        case_id=case["id"],
        identity=identity,
        sample=sample,
        kind=case["kind"],
        provider=client.provider,
        model=client.model,
        role="single",
        fields={
            "persona": persona,
            "single_instruction": single_inst,
            "identity": identity,
            "clock": clock_line,
            "tail_reminder": single_tail,
            "user_text": case["user"],
            "material": case.get("material") or "",
        },
    )
    messages = [
        {"role": "system", "content": persona},
        {"role": "system", "content": single_inst},
        {"role": "user", "content": full_user},
        {"role": "system", "content": single_tail},
    ]

    acc = ""
    first_visible_ms: float | None = None
    s1_ready_ms: float | None = None

    def on_delta(chunk: str) -> bool:
        nonlocal acc, first_visible_ms, s1_ready_ms
        acc += chunk
        visible = speech_prefix(acc)
        if visible and first_visible_ms is None:
            first_visible_ms = (time.perf_counter() - t0) * 1000
        if visible and s1_ready_ms is None:
            s1 = _extract_first_complete_sentence(visible)
            if s1 is not None:
                s1_ready_ms = (time.perf_counter() - t0) * 1000
        return True

    first = await client.stream(
        messages,
        REPLY_LIMITS["high"],
        thinking="high",
        json_output=False,
        on_delta=on_delta,
        turn_t0=t0,
    )
    raw_calls = [first.to_call_record("single")]
    cost_breakdown = {"single_cny": first.cost_cny, "exit_repair_cny": 0.0}
    issues = [first.issue] if first.issue else []
    speech_raw, board, valid = split_single(first.text)
    speech = strip_emotion_tags(speech_raw).strip()
    emo_match = EMO_TAG.match(speech_raw.lstrip())
    has_valid_emo = bool(emo_match and emo_match[1].casefold() in VALID_EMOTIONS)
    first_qualified_sentence_ms: float | None = s1_ready_ms if s1_ready_ms is not None else first.t_end_ms

    if valid:
        purity_initial = analyze_speech(speech, full_user)
        if not first.issue and not purity_initial.clean and not _speech_issues(speech):
            dirty = purity_initial.dirty_sentences
            first_dirty = any(item.index == 0 for item in dirty)
            register = "polite" if identity == "self" else "plain"
            payload = {
                "register": register,
                "items": [
                    {"index": item.index, "sentence": item.text, "flagged": list(item.flagged_tokens)}
                    for item in dirty
                ],
            }
            privacy_guard.validate_and_log(
                group=group,
                case_id=case["id"],
                identity=identity,
                sample=sample,
                kind=case["kind"],
                provider=client.provider,
                model=client.model,
                role="exit_repair",
                fields={
                    "repair_instruction": SPEECH_REPAIR_SYSTEM_PROMPT,
                    "dirty_sentence": json.dumps(payload["items"], ensure_ascii=False),
                    "failure_reasons": ["chinese_mixing"],
                    "register": register,
                },
            )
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
            )
            raw_calls.append(rep_out.to_call_record("single_speech_repair"))
            cost_breakdown["exit_repair_cny"] += rep_out.cost_cny
            if not rep_out.issue:
                replacements = _parse_repair_payload(rep_out.text, [item.index for item in dirty])
                if replacements:
                    candidate = reassemble_sentences(split_sentences(speech), replacements)
                    if not _speech_issues(candidate):
                        speech = candidate
            if first_dirty:
                first_qualified_sentence_ms = (time.perf_counter() - t0) * 1000
        issues.extend(_speech_issues(speech))
        if board.strip() and board.strip() in speech:
            issues.append("artifact_in_speech")
        if EMO_TAG.search(board):
            issues.append("emo_in_board")
        if bool(board.strip()) == is_chat_case:
            issues.append("unexpected_board" if is_chat_case else "missing_board")
    else:
        issues.append("bad_delimiters")
        if not is_chat_case:
            issues.append("missing_board")
        first_qualified_sentence_ms = None

    total_ms = (time.perf_counter() - t0) * 1000
    total_cost = round(sum(cost_breakdown.values()), 6)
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
        "verbatim_exact": _verbatim_matches(case, board),
        "issues": list(dict.fromkeys(issues)),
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
        "cost_breakdown": {k: round(v, 6) for k, v in cost_breakdown.items()},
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


def _offline_workshop_payload(case: dict[str, Any] | None) -> dict[str, Any]:
    if case is None:
        return {
            "sheet": {"kind": "draft", "paragraphs": [{"id": "P1", "text": "离线草稿。"}]},
            "computations": [],
            "decision_card": {"user_emotion": {"present": False, "quote": "", "ja_note": ""}, "facts": [], "critique_points": []},
        }
    kind = case["kind"]
    mat = case.get("material") or ""
    quote = (mat.splitlines()[0][:12] if mat else case["user"][:12])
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
            "sheet": {"kind": "draft", "plain_copy": True, "paragraphs": [{"id": "P1", "text": "关于接口字段变更，上周五 16:20 已在群内发布 v2.3 并注明调整。"}]},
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
                if out_dir is not None:
                    with (out_dir / "samples.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                if progress:
                    print(
                        f"[{group} {case['id']} {identity} s{sample}] "
                        f"route={row.get('routing_outcome')} issues={row.get('issues')} "
                        f"first_ms={row.get('first_qualified_sentence_ms')} total_ms={row.get('total_ms')} "
                        f"cost=¥{row.get('cost_cny', 0):.5f}",
                        file=sys.stderr,
                        flush=True,
                    )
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
            clients = (
                live_clients_by_group[group]
                if live_clients_by_group is not None
                else build_offline_clients(group, cases)
            )
            group_rows = await run_group(
                runtime,
                group=group,
                cases=cases,
                samples=args.samples,
                clients=clients,
                privacy_guard=privacy_guard,
                out_dir=out_dir,
                compiled_cache=compiled_cache,
                progress=(args.mode == "live"),
            )
            all_rows.extend(group_rows)
    except StopRun as exc:
        stop_reason = str(exc)

    finished_at_utc = utc_now().isoformat()
    privacy_by_group = {g: privacy_guard.summarize(group=g) for g in args.groups}
    scored = score_pilot610(all_rows, privacy_summaries=privacy_by_group)
    export_meta = None
    pick_meta = None
    if out_dir is not None and all_rows and args.export_blind:
        export_meta = export_blind_review_packs(all_rows, out_dir)
    if out_dir is not None and all_rows and args.export_u_pick:
        pick_meta = export_u_blind_pick_packs(all_rows, out_dir)

    summary = {
        "revision": revision,
        "started_at_utc": started_at_utc,
        "finished_at_utc": finished_at_utc,
        "mode": args.mode,
        "split": args.split,
        "groups": list(args.groups),
        "samples_per_cell": args.samples,
        "case_ids": [c["id"] for c in cases],
        "stop_reason": stop_reason,
        "blocked_network": guard.blocked if guard is not None else [],
        "privacy": privacy_by_group,
        "outbound_audit_total": len(privacy_guard.entries),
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
    parser.add_argument("--allow-blind", action="store_true", help="冻结提交后显式允许在盲测集运行新走法")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ops-root", type=Path)
    parser.add_argument("--cap-cny", type=Decimal, help="单供应商运行时的累计上限简写")
    parser.add_argument("--gemini-cap-cny", type=Decimal, default=Decimal(GEMINI_LIST_CAP_CNY))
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

    if args.mode == "live" and args.split == "blind" and not args.allow_blind and any(g in {"E1", "E2", "E3"} for g in groups):
        parser.error("冻结前不许在盲测集实跑新走法（冻结后需显式传 --allow-blind）")

    all_cases = load_dual_cases(args.extra_cases)
    try:
        cases = select_cases(all_cases, split=args.split, case_ids=case_ids)
    except ValueError as exc:
        parser.error(str(exc))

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
            if need_gemini and (not args.gemini_cap_cny.is_finite() or not Decimal(0) < args.gemini_cap_cny <= Decimal(GEMINI_LIST_CAP_CNY)):
                parser.error(f"--gemini-cap-cny 须在 (0, {GEMINI_LIST_CAP_CNY}] 内")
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
            rem_cc = args.gemini_cap_cny - pilot610_prior_usage(cc_root)
            rem_ds = args.deepseek_cap_cny - pilot610_prior_usage(ds_root)
            if need_gemini and rem_cc <= 0:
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
