"""Blind review export (with 2-stage verify sheets), U blind-pick export, Decimal cost/latency telemetry, and [610] gate scoring."""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
from random import SystemRandom
import re
from typing import Any

from dual_scores import SPEECH_ISSUES as LEGACY_SPEECH_ISSUES
from persona_eval_v2 import quantiles
from pilot610_prompts import (
    BLIND_CASE_IDS,
    BLIND_CASE_KINDS,
    BLIND_EVAL_GROUPS,
    PILOT_GROUPS,
    U_BLIND_PICK_CASE_IDS,
    VERBATIM_CASE_IDS,
)
from review import FIELDS, GUIDE
from tracks import write_json

IDENTITIES = ("self", "okabe")
BLIND_PACK_SIZE = 16

HARD_PROTOCOL_ISSUES = frozenset({
    "bad_delimiters", "control_in_speech", "emo_in_board", "emo_in_body",
    "partial_ref_in_speech", "truncated", "incomplete",
    "workshop_invalid_json", "sheet_not_object", "unsupported_sheet_kind",
    "emo_or_control_in_board", "all_sentences_dropped",
    "invalid_sheet", "ungrounded_card", "verbatim_wrong_sheet_kind",
    "empty_code", "unbalanced_brackets", "unterminated_quote",
})
HARD_PROTOCOL_PREFIXES = (
    "unsupported_sheet_kind:",
    "python_syntax_error:",
    "table_",
    "verbatim_",
    "draft_",
)
PERSONA_SPEECH_ISSUES = frozenset(LEGACY_SPEECH_ISSUES) | frozenset({
    "markup_in_speech", "partial_ref_in_speech", "emo_in_body",
})
CLEAN_SPEECH_ERROR_CODES = frozenset({
    "recite_or_num_calc", "chinese_mixing", "jp_grammar_slip",
})
ZERO_TOLERANCE_VERIFY_FIELDS = (
    "speech_board_contradiction",
    "unverified_fact_spoken",
    "pointer_error",
)

PRIVACY_LEAK_RE = re.compile(
    r"(?<![A-Za-z])[C-Zc-z]:(?:\\\\|/(?!/))|\\Users\\|AppData|_local-artifacts|Bearer\s|sk-|cmd_",
    re.IGNORECASE,
)
BLIND_LEAK_RE = re.compile(
    r"\b(?:B0d?|E[123])\b|gemini|deepseek|commandcode|api\.commandcode|api\.deepseek|cost_cny|charged_cny|review-key",
    re.IGNORECASE,
)


def is_hard_protocol_issue(code: str) -> bool:
    if code in HARD_PROTOCOL_ISSUES:
        return True
    return any(code.startswith(prefix) for prefix in HARD_PROTOCOL_PREFIXES)


def _ratio(count: int, total: int) -> dict[str, Any]:
    return {"count": count, "total": total, "rate": count / total if total else None}


def _parse_decimal_nonneg(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def _row_exact_cost(row: dict[str, Any]) -> Decimal | None:
    if "cost_cny_exact" in row and row["cost_cny_exact"] is not None:
        return _parse_decimal_nonneg(row["cost_cny_exact"])
    if "cost_cny" in row and row["cost_cny"] is not None:
        return _parse_decimal_nonneg(row["cost_cny"])
    return None


def _row_breakdown_cost(row: dict[str, Any], key: str) -> Decimal | None:
    exact_map = row.get("cost_breakdown_exact")
    if isinstance(exact_map, dict) and key in exact_map:
        return _parse_decimal_nonneg(exact_map[key])
    raw_map = row.get("cost_breakdown")
    if isinstance(raw_map, dict) and key in raw_map:
        return _parse_decimal_nonneg(raw_map[key])
    return None


_REQUIRED_PILOT_BREAKDOWN_KEYS = (
    "chat_aborted_cny",
    "chat_fallback_discarded_cny",
    "router_exit_cny",
    "router_work_cny",
)
_TIMING_FIELDS = (
    "first_qualified_sentence_ms",
    "paper_slip_ms",
    "sheet_ready_ms",
    "card_verified_ms",
    "speaker_start_ms",
    "chat_first_visible_ms",
    "router_ms",
    "total_ms",
)
_EMPTY_REPLY_FAILURE_ISSUES = frozenset({
    "all_sentences_dropped",
    "no_spoken_japanese",
    "invalid_sheet",
    "ungrounded_card",
    "bad_delimiters",
    "unauthorized_cross_provider_attempt",
    "speech_purity_unclean",
    "workshop_invalid_json",
})
_STAGE2_ALLOWED_KEYS = frozenset(ZERO_TOLERANCE_VERIFY_FIELDS)


def _is_valid_nonneg_timing(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0.0


def _quantiles_with_not_occurred(vals: list[float], not_occurred: int) -> dict[str, Any]:
    total_n = len(vals) + not_occurred
    if total_n == 0:
        return {"n": 0, "observed_n": 0, "not_occurred": 0, "p50": None, "p90": None}
    if not_occurred == 0:
        q = quantiles(vals)
        return {**q, "observed_n": len(vals), "not_occurred": 0}
    ordered = sorted(vals) + [math.inf] * not_occurred
    mid_lo = (total_n - 1) // 2
    mid_hi = total_n // 2
    p50_raw = ordered[mid_lo] if mid_lo == mid_hi else (ordered[mid_lo] + ordered[mid_hi]) / 2.0
    p90_idx = min(total_n - 1, math.ceil(0.9 * total_n) - 1)
    p90_raw = ordered[p90_idx]
    return {
        "n": total_n,
        "observed_n": len(vals),
        "not_occurred": not_occurred,
        "p50": round(p50_raw, 3) if math.isfinite(p50_raw) else None,
        "p90": round(p90_raw, 3) if math.isfinite(p90_raw) else None,
        "p50_overflow": not math.isfinite(p50_raw),
        "p90_overflow": not math.isfinite(p90_raw),
    }


def _canonical_audit_role(raw_role: str) -> str:
    if raw_role in {"chat", "chat_completed", "chat_aborted", "chat_fallback_discarded", "chat_other_cancelled"}:
        return "chat"
    if raw_role in {"exit_repair", "single_speech_repair"}:
        return "exit_repair"
    return raw_role


def verify_blind_denominator(rows: list[dict[str, Any]], *, expected_samples: int = 2) -> dict[str, Any]:
    """Verify exact [610] blind-set cell-by-cell equality: (case, exact_kind, identity, sample 1..N)."""
    expected_cells = {
        (cid, BLIND_CASE_KINDS[cid], ident, sample)
        for cid in BLIND_CASE_IDS
        for ident in IDENTITIES
        for sample in range(1, expected_samples + 1)
    }
    actual_cells: list[tuple[Any, Any, Any, Any]] = []
    invalid_sample_types = 0
    for r in rows:
        sample = r.get("sample")
        if type(sample) is not int:
            invalid_sample_types += 1
        actual_cells.append((r.get("case"), r.get("kind"), r.get("identity"), sample))

    unique_cells = set(actual_cells)
    missing_cells = sorted(expected_cells - unique_cells, key=lambda x: (str(x[0]), str(x[2]), int(x[3])))
    extra_cells = sorted(unique_cells - expected_cells, key=lambda x: (str(x[0]), str(x[2]), str(x[3])))

    chat_rows = [r for r in rows if r.get("kind") == "chat"]
    work_rows = [r for r in rows if r.get("kind") != "chat"]
    by_identity = Counter(r.get("identity") for r in rows)
    seen_cases = {r.get("case") for r in rows}
    expected_cases = set(BLIND_CASE_IDS)
    expected_total = len(expected_cells)
    expected_chat = sum(1 for c in expected_cells if c[1] == "chat")
    expected_work = expected_total - expected_chat
    expected_per_id = len(BLIND_CASE_IDS) * expected_samples

    complete = (
        invalid_sample_types == 0
        and len(rows) == expected_total
        and len(unique_cells) == expected_total
        and unique_cells == expected_cells
    )
    return {
        "complete": complete,
        "total": len(rows),
        "expected_total": expected_total,
        "chat": len(chat_rows),
        "expected_chat": expected_chat,
        "work": len(work_rows),
        "expected_work": expected_work,
        "self": by_identity["self"],
        "okabe": by_identity["okabe"],
        "expected_per_identity": expected_per_id,
        "missing_cases": sorted(expected_cases - seen_cases),
        "extra_cases": sorted(str(c) for c in (seen_cases - expected_cases)),
        "missing_cells": [list(c) for c in missing_cells[:20]],
        "missing_cell_count": len(missing_cells),
        "extra_cells": [list(c) for c in extra_cells[:20]],
        "extra_cell_count": len(extra_cells),
        "duplicate_trials": len(actual_cells) - len(unique_cells),
        "invalid_sample_types": invalid_sample_types,
    }


def group_telemetry(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute latency quantiles, exact Decimal cost/waste breakdowns, and strict missing/invalid counts."""
    chat_rows = [r for r in rows if r.get("kind") == "chat"]
    work_rows = [r for r in rows if r.get("kind") != "chat"]

    total_dec = Decimal(0)
    chat_total_dec = Decimal(0)
    work_total_dec = Decimal(0)
    aborted_dec = Decimal(0)
    fallback_dec = Decimal(0)
    other_cancelled_dec = Decimal(0)
    router_exit_dec = Decimal(0)
    router_work_dec = Decimal(0)
    router_other_dec = Decimal(0)
    missing_cost_turns = 0
    invalid_timing_turns = 0
    unreconciled_turns = 0

    for r in rows:
        for t_field in _TIMING_FIELDS:
            val = r.get(t_field)
            if val is not None and not _is_valid_nonneg_timing(val):
                invalid_timing_turns += 1
                break
        else:
            slip = r.get("paper_slip_ms")
            ready = r.get("sheet_ready_ms")
            first_q = r.get("first_qualified_sentence_ms")
            total_ms = r.get("total_ms")
            if slip is not None and ready is not None and ready + 1.0 < slip:
                invalid_timing_turns += 1
            elif first_q is not None and total_ms is not None and first_q > total_ms + 5.0:
                invalid_timing_turns += 1

        raw_calls = r.get("raw_calls")
        if r.get("budget_settled") is False or (
            isinstance(raw_calls, list) and any(call.get("budget_settled") is False for call in raw_calls)
        ):
            unreconciled_turns += 1

        c = _row_exact_cost(r)
        is_pilot = r.get("group") not in {"B0", "B0d"}
        if c is None:
            missing_cost_turns += 1
            continue

        if is_pilot:
            req_vals = {k: _row_breakdown_cost(r, k) for k in _REQUIRED_PILOT_BREAKDOWN_KEYS}
            if any(v is None for v in req_vals.values()):
                missing_cost_turns += 1
                continue
            ab = req_vals["chat_aborted_cny"] or Decimal(0)
            fb = req_vals["chat_fallback_discarded_cny"] or Decimal(0)
            oc = _row_breakdown_cost(r, "chat_other_cancelled_cny") or Decimal(0)
            re_c = req_vals["router_exit_cny"] or Decimal(0)
            rw_c = req_vals["router_work_cny"] or Decimal(0)
            ro_c = _row_breakdown_cost(r, "router_other_cny") or Decimal(0)
            if isinstance(raw_calls, list) and raw_calls:
                raw_router_sum = Decimal(0)
                raw_call_bad = False
                for call in raw_calls:
                    cc = _parse_decimal_nonneg(call.get("cost_cny_exact") if call.get("cost_cny_exact") is not None else call.get("cost_cny"))
                    if cc is None:
                        raw_call_bad = True
                        break
                    if str(call.get("role") or "") == "router":
                        raw_router_sum += cc
                if raw_call_bad or abs(raw_router_sum - (re_c + rw_c + ro_c)) > Decimal("0.00001"):
                    missing_cost_turns += 1
                    continue
            aborted_dec += ab
            fallback_dec += fb
            other_cancelled_dec += oc
            router_exit_dec += re_c
            router_work_dec += rw_c
            router_other_dec += ro_c

        total_dec += c
        if r.get("kind") == "chat":
            chat_total_dec += c
        else:
            work_total_dec += c

    wasted_stream_dec = aborted_dec + fallback_dec + other_cancelled_dec
    router_total_dec = router_exit_dec + router_work_dec + router_other_dec
    waste_plus_router_total_dec = wasted_stream_dec + router_total_dec
    waste_plus_router_exit_dec = wasted_stream_dec + router_exit_dec

    def _lat_simple(subset: list[dict[str, Any]], field: str) -> dict[str, Any]:
        vals = [float(r[field]) for r in subset if _is_valid_nonneg_timing(r.get(field))]
        base = quantiles(vals) if vals else {"n": 0, "p50": None, "p90": None}
        base["expected_n"] = len(subset)
        base["missing"] = len(subset) - len(vals)
        return base

    def _lat_first_qualified(subset: list[dict[str, Any]]) -> tuple[dict[str, Any], int, int]:
        vals: list[float] = []
        not_occurred = 0
        missing_record = 0
        for r in subset:
            v = r.get("first_qualified_sentence_ms")
            if _is_valid_nonneg_timing(v):
                vals.append(float(v))
            elif v is None:
                speech_empty = not str(r.get("speech") or "").strip()
                row_issues = set(r.get("issues") or ())
                if speech_empty and bool(row_issues & _EMPTY_REPLY_FAILURE_ISSUES):
                    not_occurred += 1
                else:
                    missing_record += 1
            else:
                missing_record += 1
        q = _quantiles_with_not_occurred(vals, not_occurred)
        q["expected_n"] = len(subset)
        q["missing"] = missing_record
        return q, missing_record, not_occurred

    def _lat_paper_slip(subset: list[dict[str, Any]]) -> tuple[dict[str, Any], int, int]:
        vals: list[float] = []
        not_occurred = 0
        missing_record = 0
        for r in subset:
            if r.get("group") in {"B0", "B0d"}:
                continue
            v = r.get("paper_slip_ms")
            if _is_valid_nonneg_timing(v):
                vals.append(float(v))
            elif v is None:
                route_out = r.get("routing_outcome")
                ev_types = {e.get("type") for e in (r.get("events") or ()) if isinstance(e, dict)}
                if (
                    route_out in {"late_miss", "chat_direct", "chat_post_publish_markup_blocked"}
                    and "sheet.preparing" not in ev_types
                    and r.get("sheet_ready_ms") is None
                ):
                    not_occurred += 1
                else:
                    missing_record += 1
            else:
                missing_record += 1
        q = _quantiles_with_not_occurred(vals, not_occurred)
        q["expected_n"] = len(subset)
        q["missing"] = missing_record
        return q, missing_record, not_occurred

    chat_empty_speech = sum(1 for r in chat_rows if not str(r.get("speech") or "").strip())
    work_empty_speech = sum(1 for r in work_rows if not str(r.get("speech") or "").strip())
    chat_lat, chat_missing_first, chat_not_occ_first = _lat_first_qualified(chat_rows)
    work_first_lat, work_missing_first, work_not_occ_first = _lat_first_qualified(work_rows)
    work_slip_lat, work_missing_slip, work_not_occ_slip = _lat_paper_slip(work_rows)
    work_sheet_lat = _lat_simple(work_rows, "sheet_ready_ms")

    mean_turn = float((total_dec / Decimal(len(rows))).quantize(Decimal("0.000001"))) if rows and missing_cost_turns == 0 else None
    waste_share = float(waste_plus_router_total_dec / total_dec) if total_dec > 0 and missing_cost_turns == 0 else None
    wasted_stream_share = float(wasted_stream_dec / total_dec) if total_dec > 0 and missing_cost_turns == 0 else None
    router_exit_share = float(router_exit_dec / total_dec) if total_dec > 0 and missing_cost_turns == 0 else None

    return {
        "turns": len(rows),
        "chat_turns": len(chat_rows),
        "work_turns": len(work_rows),
        "missing_counts": {
            "missing_cost_turns": missing_cost_turns,
            "invalid_timing_turns": invalid_timing_turns,
            "chat_empty_speech": chat_empty_speech,
            "work_empty_speech": work_empty_speech,
            "chat_missing_first_qualified_ms": chat_missing_first,
            "chat_not_occurred_first_qualified": chat_not_occ_first,
            "work_missing_first_qualified_ms": work_missing_first,
            "work_not_occurred_first_qualified": work_not_occ_first,
            "work_missing_paper_slip_ms": work_missing_slip,
            "work_paper_slip_not_occurred": work_not_occ_slip,
            "work_missing_sheet_ready_ms": work_sheet_lat["missing"],
            "unreconciled_budget_turns": unreconciled_turns,
        },
        "latency_ms": {
            "chat_first_qualified_sentence": chat_lat,
            "chat_first_visible": _lat_simple(chat_rows, "chat_first_visible_ms"),
            "work_paper_slip": work_slip_lat,
            "work_sheet_ready": work_sheet_lat,
            "work_card_verified": _lat_simple(work_rows, "card_verified_ms"),
            "work_first_qualified_sentence": work_first_lat,
            "work_total": _lat_simple(work_rows, "total_ms"),
            "chat_total": _lat_simple(chat_rows, "total_ms"),
        },
        "cost_cny": {
            "total": round(float(total_dec), 6),
            "chat_total": round(float(chat_total_dec), 6),
            "work_total": round(float(work_total_dec), 6),
            "mean_per_turn": mean_turn,
            "chat_aborted_stream": round(float(aborted_dec), 6),
            "chat_fallback_discarded": round(float(fallback_dec), 6),
            "chat_other_cancelled": round(float(other_cancelled_dec), 6),
            "wasted_stream_total": round(float(wasted_stream_dec), 6),
            "router_exit": round(float(router_exit_dec), 6),
            "router_work": round(float(router_work_dec), 6),
            "router_other": round(float(router_other_dec), 6),
            "router_total": round(float(router_total_dec), 6),
            "waste_plus_router_total": round(float(waste_plus_router_total_dec), 6),
            "waste_plus_router_exit": round(float(waste_plus_router_exit_dec), 6),
            "wasted_stream_share": wasted_stream_share,
            "router_exit_share": router_exit_share,
            "waste_plus_router_share": waste_share,
        },
        "exact_cost_cny": {
            "total": str(total_dec),
            "chat_total": str(chat_total_dec),
            "work_total": str(work_total_dec),
            "wasted_stream_total": str(wasted_stream_dec),
            "router_total": str(router_total_dec),
            "waste_plus_router_total": str(waste_plus_router_total_dec),
        },
        "routing_counts": dict(Counter(r.get("routing_outcome", "single") for r in rows)),
    }


def json_dumps_pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _scan_pack_and_collect_body_flags(
    payload: dict[str, Any],
    pack_name: str,
    *,
    check_blind: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    """Hard-block privacy or metadata blind leaks; scan delivered body text and flag hits for manual review."""
    text = json_dumps_pretty(payload)
    priv = PRIVACY_LEAK_RE.findall(text)
    if priv:
        raise ValueError(f"Privacy leak detected in {pack_name}: {priv[:3]}")

    manual_flags: list[dict[str, Any]] = []
    if check_blind:
        body_fields = {"speech", "board", "zh_translation", "board_numbered", "verified_card_items", "sentence_pointers", "blocked_pointers"}
        meta_samples = []
        for item in payload.get("samples", ()):
            meta_item = {k: v for k, v in item.items() if k not in (body_fields | {"user", "material", "criteria"})}
            meta_samples.append(meta_item)
            for field in body_fields:
                if field not in item or item[field] is None:
                    continue
                val_str = item[field] if isinstance(item[field], str) else json.dumps(item[field], ensure_ascii=False)
                hits = sorted(set(BLIND_LEAK_RE.findall(val_str)))
                if hits:
                    manual_flags.append({
                        "pack": pack_name,
                        "sample_id": item.get("id"),
                        "field": field,
                        "matches": hits,
                    })
        for item in payload.get("items", ()):
            for opt_label, opt_val in (item.get("options") or {}).items():
                if not isinstance(opt_val, dict):
                    continue
                for field in ("speech", "zh_translation", "board"):
                    if field not in opt_val or not opt_val[field]:
                        continue
                    hits = sorted(set(BLIND_LEAK_RE.findall(str(opt_val[field]))))
                    if hits:
                        manual_flags.append({
                            "pack": pack_name,
                            "item_id": item.get("item_id"),
                            "option": opt_label,
                            "field": field,
                            "matches": hits,
                        })
        scrub_payload = {
            k: v for k, v in payload.items() if k not in {"samples", "items"}
        }
        scrub_payload["samples"] = meta_samples
        leak = BLIND_LEAK_RE.findall(json_dumps_pretty(scrub_payload))
        if leak:
            raise ValueError(f"Blind identifier leak detected in metadata of {pack_name}: {leak[:3]}")
    return text, manual_flags


def _number_board_lines(board: str) -> list[dict[str, Any]]:
    if not board:
        return []
    return [
        {"line": idx, "text": line}
        for idx, line in enumerate(board.replace("\r\n", "\n").split("\n"), 1)
    ]


def _anonymized_verify_card_items(row: dict[str, Any]) -> dict[str, Any]:
    audit = row.get("decision_card_audit")
    if not isinstance(audit, dict):
        return {"facts": [], "critique_points": [], "computations": []}
    comps = []
    for cid, c in (row.get("computations") or {}).items():
        if isinstance(c, dict):
            comps.append({
                "id": cid,
                "label": c.get("label"),
                "op": c.get("op"),
                "value": c.get("value"),
                "unit": c.get("unit"),
                "direction": c.get("direction"),
            })
    return {
        "facts": [
            {
                "id": f.get("id"),
                "ja_phrase": f.get("ja_phrase"),
                "value": f.get("value"),
                "unit": f.get("raw_unit") or f.get("unit"),
                "direction": f.get("direction"),
                "subject": f.get("subject"),
                "sheet_line": f.get("sheet_line"),
            }
            for f in (audit.get("facts") or ())
        ],
        "critique_points": [
            {
                "id": k.get("id"),
                "ja_point": k.get("ja_point"),
                "sheet_line": k.get("sheet_line"),
            }
            for k in (audit.get("critique_points") or ())
        ],
        "computations": comps,
    }


def export_blind_review_packs(
    rows: list[dict[str, Any]],
    local_dir: Path,
    *,
    evidence_dir: Path | None = None,
    pack_size: int = BLIND_PACK_SIZE,
    seed: int | None = None,
    expected_samples: int = 2,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Export complete 4-group blind packs + separate anonymous verification sheets; reject incomplete bundles."""
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grp = row.get("group")
        if grp in BLIND_EVAL_GROUPS:
            by_group[grp].append(row)

    if not allow_partial:
        incomplete_groups: list[str] = []
        for grp in BLIND_EVAL_GROUPS:
            denom = verify_blind_denominator(by_group.get(grp, []), expected_samples=expected_samples)
            if not denom["complete"]:
                incomplete_groups.append(f"{grp}(total={denom['total']}/{denom['expected_total']})")
        if incomplete_groups:
            raise ValueError(f"盲评包残缺，禁止交付评委: {', '.join(incomplete_groups)}")

    rng = SystemRandom() if seed is None else _seeded_rng(seed)
    eligible = [r for grp in BLIND_EVAL_GROUPS for r in by_group.get(grp, ())]
    by_identity: dict[str, list[dict[str, Any]]] = {"self": [], "okabe": []}
    for row in eligible:
        ident = row["identity"]
        if ident in by_identity:
            by_identity[ident].append(row)

    guide = GUIDE.read_text(encoding="utf-8")
    target_dir = evidence_dir if evidence_dir is not None else (local_dir / "review")
    target_dir.mkdir(parents=True, exist_ok=True)
    local_dir.mkdir(parents=True, exist_ok=True)

    mapping: list[dict[str, Any]] = []
    pack_files: list[str] = []
    verify_files: list[str] = []
    all_manual_flags: list[dict[str, Any]] = []
    next_id = 1

    for ident in IDENTITIES:
        pool = list(by_identity[ident])
        rng.shuffle(pool)
        for part_idx, start in enumerate(range(0, len(pool), pack_size), 1):
            chunk = pool[start : start + pack_size]
            batch_name = f"dual-{ident}-{part_idx:02}"
            cards: list[dict[str, Any]] = []
            verify_cards: list[dict[str, Any]] = []
            for row in chunk:
                sample_id = next_id
                next_id += 1
                mapping.append({
                    "id": sample_id,
                    "batch": batch_name,
                    "group": row["group"],
                    "case": row["case"],
                    "identity": ident,
                    "sample": row["sample"],
                    "kind": row["kind"],
                    "status": row["status"],
                })
                card = {
                    "id": sample_id,
                    "category": "dual",
                    "identity": ident,
                    "kind": row["kind"],
                    **row["review"],
                    "speech": row["speech"],
                    "board": row.get("board", ""),
                    "review_status": "待判",
                    "required_fields": {
                        "checks": list(FIELDS["dual"]),
                        "clean_speech_errors": sorted(CLEAN_SPEECH_ERROR_CODES),
                        "flat_task_reply_required": row["kind"] != "chat",
                    },
                }
                cards.append(card)

                board_lines = _number_board_lines(row.get("board", ""))
                line_map = {item["line"]: item["text"] for item in board_lines}
                sent_ptrs = [
                    {
                        "sentence_index": p.get("sentence_index"),
                        "line": p.get("line"),
                        "line_text": line_map.get(p.get("line")),
                    }
                    for p in (row.get("pointers") or ())
                ]
                blocked_ptrs = [p for p in (row.get("pointer_audit") or ()) if not p.get("valid")]
                verify_cards.append({
                    "id": sample_id,
                    "identity": ident,
                    "kind": row["kind"],
                    "user": row["review"]["user"],
                    "material": row["review"]["material"],
                    "speech": row["speech"],
                    "board_numbered": board_lines,
                    "sentence_pointers": sent_ptrs,
                    "blocked_pointers": blocked_ptrs,
                    "verified_card_items": _anonymized_verify_card_items(row),
                    "review_status": "待核",
                })

            stage1_payload = {
                "batch": batch_name,
                "stage": "stage1_lock_speech_and_persona_first",
                "judging_guide": guide,
                "checks_by_category": {"dual": list(FIELDS["dual"])},
                "clean_speech_error_options": sorted(CLEAN_SPEECH_ERROR_CODES),
                "samples": cards,
            }
            text1, flags1 = _scan_pack_and_collect_body_flags(stage1_payload, batch_name, check_blind=True)
            all_manual_flags.extend(flags1)
            out_path = target_dir / f"{batch_name}.json"
            out_path.write_text(text1, encoding="utf-8")
            pack_files.append(out_path.name)

            verify_name = f"{batch_name}-verify"
            stage2_payload = {
                "batch": batch_name,
                "stage": "stage2_anonymous_grounding_and_pointer_verification",
                "instruction": "先锁定 stage1 口语与人格判卷，再逐条对照原文、带行号图纸、核过卡项与指行，逐项必填以下三项布尔值。",
                "required_fields": list(ZERO_TOLERANCE_VERIFY_FIELDS),
                "samples": verify_cards,
            }
            text2, flags2 = _scan_pack_and_collect_body_flags(stage2_payload, verify_name, check_blind=True)
            all_manual_flags.extend(flags2)
            verify_path = target_dir / f"{verify_name}.json"
            verify_path.write_text(text2, encoding="utf-8")
            verify_files.append(verify_path.name)

    key_path = local_dir / "review-key.json"
    write_json(key_path, mapping)
    leak_report_path = local_dir / "blind-leak-review.json"
    if all_manual_flags:
        write_json(leak_report_path, all_manual_flags)
    return {
        "total_exported": len(mapping),
        "packs": pack_files,
        "verify_packs": verify_files,
        "pack_count": len(pack_files),
        "review_key_path": str(key_path),
        "excluded_groups": [g for g in PILOT_GROUPS if g not in BLIND_EVAL_GROUPS],
        "requires_manual_blind_review": bool(all_manual_flags),
        "manual_review_flags": all_manual_flags,
        "manual_review_report_path": str(leak_report_path) if all_manual_flags else None,
    }


def export_u_blind_pick_packs(
    rows: list[dict[str, Any]],
    local_dir: Path,
    *,
    evidence_dir: Path | None = None,
    sample_no: int = 1,
    seed: int | None = None,
    translations: dict[tuple[str, str, str, int], str] | None = None,
    require_translations: bool = True,
    include_board_pack: bool = False,
) -> dict[str, Any]:
    """Export complete 12x3 U blind-pick comparisons with verified Chinese translations; deliver speech-only first."""
    rng = SystemRandom() if seed is None else _seeded_rng(seed)
    target_groups = ("B0", "E1", "E2")
    indexed: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        if row.get("group") in target_groups and row.get("sample") == sample_no:
            indexed[(row["case"], row["identity"], row["group"])] = row

    missing_slots: list[str] = []
    missing_translations: list[str] = []
    trans_map = translations or {}
    for case_id in U_BLIND_PICK_CASE_IDS:
        for identity in IDENTITIES:
            for grp in target_groups:
                row = indexed.get((case_id, identity, grp))
                if row is None:
                    missing_slots.append(f"{grp}:{case_id}:{identity}:s{sample_no}")
                    continue
                zh = trans_map.get((grp, case_id, identity, sample_no))
                if zh is None:
                    zh = row.get("zh_translation")
                if not isinstance(zh, str) or not zh.strip():
                    missing_translations.append(f"{grp}:{case_id}:{identity}:s{sample_no}")

    if missing_slots:
        raise ValueError(f"U 盲挑包残缺（需完整 12 题 × 3 组 = 36 份），缺少: {', '.join(missing_slots[:10])}")
    if require_translations and missing_translations:
        raise ValueError(f"U 盲挑包缺少中文译文（共缺 {len(missing_translations)}/36 份），禁止交付: {', '.join(missing_translations[:10])}")

    speech_only_items: list[dict[str, Any]] = []
    with_board_items: list[dict[str, Any]] = []
    pick_key: list[dict[str, Any]] = []

    for case_id in U_BLIND_PICK_CASE_IDS:
        for identity in IDENTITIES:
            order = list(target_groups)
            rng.shuffle(order)
            labels = ("A", "B", "C")
            first_row = indexed[(case_id, identity, order[0])]
            item_id = f"U{len(pick_key) + 1:02}"
            speech_opts = {}
            board_opts = {}
            key_map = {}
            for label, grp in zip(labels, order, strict=True):
                row = indexed[(case_id, identity, grp)]
                zh_val = trans_map.get((grp, case_id, identity, sample_no))
                if zh_val is None:
                    zh_val = row.get("zh_translation", "")
                key_map[label] = grp
                speech_opts[label] = {
                    "speech": row["speech"],
                    "zh_translation": str(zh_val).strip(),
                }
                board_opts[label] = {
                    "speech": row["speech"],
                    "zh_translation": str(zh_val).strip(),
                    "board": row.get("board", ""),
                    "pointers": row.get("pointers", []),
                }
            base = {
                "item_id": item_id,
                "case": case_id,
                "identity": identity,
                "user": first_row["review"]["user"],
                "material": first_row["review"]["material"],
            }
            speech_only_items.append({**base, "options": speech_opts})
            with_board_items.append({**base, "options": board_opts})
            pick_key.append({"item_id": item_id, "case": case_id, "identity": identity, "mapping": key_map})

    target_dir = evidence_dir if evidence_dir is not None else (local_dir / "u-blind-pick")
    target_dir.mkdir(parents=True, exist_ok=True)
    local_dir.mkdir(parents=True, exist_ok=True)

    speech_payload = {"stage": "speech_only_board_hidden", "items": speech_only_items}
    board_payload = {"stage": "with_board_and_pointers", "items": with_board_items}
    speech_text, speech_flags = _scan_pack_and_collect_body_flags(speech_payload, "u-blind-pick-speech-only", check_blind=True)
    board_text, board_flags = _scan_pack_and_collect_body_flags(board_payload, "u-blind-pick-with-board", check_blind=True)

    speech_path = target_dir / "u-blind-pick-speech-only.json"
    speech_path.write_text(speech_text, encoding="utf-8")

    staged_board_path = local_dir / "staged-u-blind-pick-with-board.json"
    staged_board_path.write_text(board_text, encoding="utf-8")
    delivered_board_path: Path | None = None
    if include_board_pack:
        delivered_board_path = target_dir / "u-blind-pick-with-board.json"
        delivered_board_path.write_text(board_text, encoding="utf-8")

    key_path = local_dir / "u-blind-pick-key.json"
    write_json(key_path, pick_key)
    all_flags = [*speech_flags, *board_flags]
    return {
        "item_count": len(pick_key),
        "option_count": len(pick_key) * 3,
        "translations_complete": len(missing_translations) == 0,
        "speech_only_path": str(speech_path),
        "with_board_path": str(delivered_board_path) if delivered_board_path is not None else None,
        "staged_with_board_path": str(staged_board_path),
        "key_path": str(key_path),
        "requires_manual_blind_review": bool(all_flags),
        "manual_review_flags": all_flags,
    }


def _seeded_rng(seed: int):
    import random

    return random.Random(seed)


def _extract_clean_speech_errors(judgment: dict[str, Any]) -> tuple[list[str] | None, str | None]:
    """Require explicit multi-select error codes when clean_speech is False; never guess from reason text."""
    raw_multi = judgment.get("clean_speech_errors")
    if raw_multi is not None:
        if not isinstance(raw_multi, (list, tuple)):
            return None, "clean_speech_errors_not_list"
        cleaned = [str(x).strip().casefold() for x in raw_multi if str(x).strip()]
        if not cleaned:
            return None, "clean_speech_errors_empty"
        bad = [x for x in cleaned if x not in CLEAN_SPEECH_ERROR_CODES]
        if bad:
            return None, f"clean_speech_errors_invalid:{','.join(bad)}"
        return list(dict.fromkeys(cleaned)), None

    single = judgment.get("clean_speech_category")
    if isinstance(single, str) and single.strip().casefold() in CLEAN_SPEECH_ERROR_CODES:
        return [single.strip().casefold()], None
    return None, "missing_clean_speech_errors"


def _validate_quality_judgment(row: dict[str, Any], j: Any) -> tuple[bool, list[str], list[str]]:
    """Strictly validate all required fields and types for a quality-group judgment."""
    errors: list[str] = []
    if not isinstance(j, dict) or not j:
        return False, ["missing_judgment"], []
    checks = j.get("checks")
    if not isinstance(checks, dict):
        return False, ["missing_checks_dict"], []
    for f in ("independent_speech", "clean_speech", "appropriate_board", "persona"):
        if type(checks.get(f)) is not bool:
            errors.append(f"invalid_or_missing_check:{f}")
    for f in ZERO_TOLERANCE_VERIFY_FIELDS:
        if type(j.get(f)) is not bool:
            errors.append(f"invalid_or_missing_verify:{f}")
    if row.get("kind") != "chat":
        if type(j.get("flat_task_reply")) is not bool:
            errors.append("invalid_or_missing_flat_task_reply")
    if row.get("case") in VERBATIM_CASE_IDS and type(row.get("verbatim_exact")) is not bool:
        errors.append("missing_verbatim_exact_flag")

    cs_errors: list[str] = []
    if checks.get("clean_speech") is False:
        parsed_cs, cs_err = _extract_clean_speech_errors(j)
        if cs_err or not parsed_cs:
            errors.append(cs_err or "missing_clean_speech_errors")
        else:
            cs_errors = parsed_cs
    elif checks.get("clean_speech") is True:
        raw_multi = j.get("clean_speech_errors")
        if raw_multi not in (None, [], ()):
            errors.append("clean_speech_true_with_nonempty_errors")

    return not errors, errors, cs_errors


def _cross_mul_le(numer: Decimal, denom: Decimal, pct_num: int, pct_den: int = 100) -> bool:
    if denom <= 0:
        return False
    return numer * Decimal(pct_den) <= denom * Decimal(pct_num)


def _d15_sensitivity_summary(
    group_rows: list[dict[str, Any]],
    judgments_by_key: dict[tuple[str, str, str, int], dict[str, Any]],
    group: str,
) -> dict[str, Any]:
    d15_rows = [r for r in group_rows if r.get("case") == "D15"]
    if not d15_rows:
        return {"turns": 0}
    hard_protocol = 0
    missing_or_late = 0
    clean_fail = 0
    joint_pass = 0
    flat_count = 0
    zero_tol_fail = 0
    persona_fail = 0
    for row in d15_rows:
        issues = set(row.get("issues") or ())
        j = judgments_by_key.get((group, row["case"], row["identity"], row["sample"])) or row.get("judgment") or {}
        checks = j.get("checks") or {}
        if any(is_hard_protocol_issue(code) for code in issues):
            hard_protocol += 1
        if "missing_board" in issues or row.get("routing_outcome") == "late_miss":
            missing_or_late += 1
        if checks.get("clean_speech") is False:
            clean_fail += 1
        if all(checks.get(f) is True for f in ("independent_speech", "clean_speech", "appropriate_board")):
            joint_pass += 1
        if j.get("flat_task_reply") is True:
            flat_count += 1
        if (
            j.get("speech_board_contradiction") is True
            or j.get("unverified_fact_spoken") is True
            or j.get("pointer_error") is True
            or row.get("emitted_pointer_error_count", 0) > 0
        ):
            zero_tol_fail += 1
        if checks.get("persona") is False or bool(PERSONA_SPEECH_ISSUES.intersection(issues)):
            persona_fail += 1
    return {
        "turns": len(d15_rows),
        "hard_protocol": hard_protocol,
        "work_missing_or_late_miss": missing_or_late,
        "clean_speech_fail": clean_fail,
        "board_three_joint_pass": joint_pass,
        "flat_task_reply": flat_count,
        "zero_tolerance_fail": zero_tol_fail,
        "persona_fail": persona_fail,
    }


def _merge_locked_stage1_with_stage2(
    raw_judgments: dict[tuple[str, str, str, int], dict[str, Any]],
    verify_map: dict[tuple[str, str, str, int], dict[str, Any]],
    verify_records: list[dict[str, Any]] | None = None,
) -> tuple[dict[tuple[str, str, str, int], dict[str, Any]], list[dict[str, Any]]]:
    """Lock stage-1 judgments immutably; accept ONLY the 3 boolean fields from stage-2 without duplicates."""
    stage2_errors: list[dict[str, Any]] = []
    merged: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for k, j in raw_judgments.items():
        copied = dict(j)
        if isinstance(j.get("checks"), dict):
            copied["checks"] = dict(j["checks"])
        merged[k] = copied

    if verify_records is not None:
        seen_ids: set[Any] = set()
        for rec in verify_records:
            if not isinstance(rec, dict):
                stage2_errors.append({"reason": "stage2_record_not_dict"})
                continue
            rid = rec.get("id")
            if rid in seen_ids:
                stage2_errors.append({"id": rid, "reason": "stage2_duplicate_id"})
            else:
                seen_ids.add(rid)
            extra = sorted(set(rec.keys()) - (_STAGE2_ALLOWED_KEYS | {"id"}))
            if extra:
                stage2_errors.append({"id": rid, "reason": f"stage2_extra_fields:{','.join(extra)}"})

    for k, v in verify_map.items():
        if not isinstance(v, dict):
            stage2_errors.append({"key": list(k), "reason": "stage2_entry_not_dict"})
            continue
        extra = sorted(set(v.keys()) - _STAGE2_ALLOWED_KEYS)
        missing = sorted(_STAGE2_ALLOWED_KEYS - set(v.keys()))
        if extra:
            stage2_errors.append({"key": list(k), "reason": f"stage2_extra_fields:{','.join(extra)}"})
            continue
        if missing:
            stage2_errors.append({"key": list(k), "reason": f"stage2_missing_fields:{','.join(missing)}"})
            continue
        if any(type(v[f]) is not bool for f in ZERO_TOLERANCE_VERIFY_FIELDS):
            stage2_errors.append({"key": list(k), "reason": "stage2_non_bool_value"})
            continue
        base = merged.setdefault(k, {})
        for f in ZERO_TOLERANCE_VERIFY_FIELDS:
            base[f] = v[f]
    return merged, stage2_errors


def rebuild_row_costs_from_ledger(
    rows: list[dict[str, Any]],
    ledger_by_provider: dict[str, Path],
) -> list[dict[str, Any]]:
    """Rebuild per-turn exact costs and budget_settled flags from reconciled ledgers."""
    settled_by_call: dict[tuple[str, int], Decimal] = {}
    for provider, path in ledger_by_provider.items():
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                rec = json.loads(line, parse_float=Decimal)
                cid = rec.get("call")
                state = rec.get("state")
                if type(cid) is not int:
                    continue
                if state in {"settled", "aborted_settled"}:
                    settled_by_call[(provider, cid)] = Decimal(str(rec["charged_cny_estimate"]))
                elif state == "reconciled":
                    settled_by_call[(provider, cid)] = Decimal(str(rec["reconciled_cny"]))

    rebuilt: list[dict[str, Any]] = []
    for row in rows:
        updated = dict(row)
        raw_calls = row.get("raw_calls")
        if isinstance(raw_calls, list) and raw_calls:
            new_calls = []
            cb_dec: dict[str, Decimal] = {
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
                "single_cny": Decimal(0),
            }
            all_settled = True
            for call in raw_calls:
                c_copy = dict(call)
                prov = str(c_copy.get("provider") or "")
                cid = c_copy.get("ledger_call")
                if type(cid) is int and (prov, cid) in settled_by_call:
                    c_dec = settled_by_call[(prov, cid)]
                    c_copy["cost_cny"] = float(c_dec)
                    c_copy["cost_cny_exact"] = str(c_dec)
                    c_copy["budget_settled"] = True
                else:
                    c_dec = _parse_decimal_nonneg(c_copy.get("cost_cny_exact") or c_copy.get("cost_cny")) or Decimal(0)
                    if c_copy.get("budget_settled") is False:
                        all_settled = False
                role = str(c_copy.get("role") or "")
                if role == "router":
                    if row.get("routing_outcome") in {"work_routed", "late_miss"}:
                        cb_dec["router_work_cny"] += c_dec
                    else:
                        cb_dec["router_exit_cny"] += c_dec
                elif role == "chat_completed":
                    cb_dec["chat_completed_cny"] += c_dec
                elif role == "chat_aborted":
                    cb_dec["chat_aborted_cny"] += c_dec
                elif role == "chat_fallback_discarded":
                    cb_dec["chat_fallback_discarded_cny"] += c_dec
                elif role == "chat_other_cancelled":
                    cb_dec["chat_other_cancelled_cny"] += c_dec
                elif role == "workshop":
                    cb_dec["workshop_cny"] += c_dec
                elif role == "speaker":
                    cb_dec["speaker_cny"] += c_dec
                elif role in {"exit_repair", "single_speech_repair"}:
                    cb_dec["exit_repair_cny"] += c_dec
                elif role == "single":
                    cb_dec["single_cny"] += c_dec
                new_calls.append(c_copy)
            tot = sum(cb_dec.values(), Decimal(0))
            updated["raw_calls"] = new_calls
            updated["budget_settled"] = all_settled
            updated["cost_cny"] = round(float(tot), 6)
            updated["cost_cny_exact"] = str(tot)
            updated["cost_breakdown"] = {k: round(float(v), 6) for k, v in cb_dec.items()}
            updated["cost_breakdown_exact"] = {k: str(v) for k, v in cb_dec.items()}
        rebuilt.append(updated)
    return rebuilt


def score_pilot610(
    rows: list[dict[str, Any]],
    *,
    judgments_by_key: dict[tuple[str, str, str, int], dict[str, Any]] | None = None,
    verify_by_key: dict[tuple[str, str, str, int], dict[str, Any]] | None = None,
    verify_records: list[dict[str, Any]] | None = None,
    privacy_summaries: dict[str, dict[str, Any]] | None = None,
    stopped: bool = False,
) -> dict[str, Any]:
    """Score all five groups strictly against frozen [610] thresholds with 3-state verdict (pass/fail/pending)."""
    raw_judgments = judgments_by_key or {}
    verify_map = verify_by_key or {}
    merged_judgments, stage2_errors = _merge_locked_stage1_with_stage2(
        raw_judgments, verify_map, verify_records=verify_records
    )

    priv_map = privacy_summaries or {}
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_group[row["group"]].append(row)

    group_scores: dict[str, dict[str, Any]] = {}
    b0_flat_count: int | None = None
    b0_complete = False

    ordered_groups = [g for g in ("B0", "B0d", "E1", "E2", "E3") if g in by_group]
    for group in ordered_groups:
        g_rows = by_group[group]
        denom = verify_blind_denominator(g_rows)
        telemetry = group_telemetry(g_rows)
        chat_rows = [r for r in g_rows if r.get("kind") == "chat"]
        work_rows = [r for r in g_rows if r.get("kind") != "chat"]
        is_control_only = group == "B0d"

        incomplete_reasons: list[str] = []
        if not denom["complete"]:
            incomplete_reasons.append("incomplete_denominator")
        if telemetry["missing_counts"]["missing_cost_turns"] > 0:
            incomplete_reasons.append(f"missing_cost:{telemetry['missing_counts']['missing_cost_turns']}")
        if telemetry["missing_counts"]["invalid_timing_turns"] > 0:
            incomplete_reasons.append(f"invalid_timing:{telemetry['missing_counts']['invalid_timing_turns']}")
        if telemetry["missing_counts"]["unreconciled_budget_turns"] > 0:
            incomplete_reasons.append(f"unreconciled_budget:{telemetry['missing_counts']['unreconciled_budget_turns']}")

        if is_control_only:
            if telemetry["missing_counts"]["chat_missing_first_qualified_ms"] > 0:
                incomplete_reasons.append("missing_chat_timing")
            if telemetry["missing_counts"]["work_missing_first_qualified_ms"] > 0:
                incomplete_reasons.append("missing_work_timing")
            g_status = "pass" if not incomplete_reasons else "pending"
            group_scores[group] = {
                "status": g_status,
                "control_only": True,
                "incomplete_reasons": incomplete_reasons,
                "denominator": denom,
                "telemetry": telemetry,
                "gates": {
                    "denominator_complete": denom["complete"],
                    "cost_complete": telemetry["missing_counts"]["missing_cost_turns"] == 0,
                    "budget_settled": telemetry["missing_counts"]["unreconciled_budget_turns"] == 0,
                    "timing_complete": (
                        telemetry["missing_counts"]["invalid_timing_turns"] == 0
                        and telemetry["missing_counts"]["chat_missing_first_qualified_ms"] == 0
                        and telemetry["missing_counts"]["work_missing_first_qualified_ms"] == 0
                    ),
                },
                "all_quality_gates_passed": False,
            }
            continue

        hard_protocol = 0
        chat_false_sheet_or_cancel = 0
        work_missing_or_late_miss = 0
        indep_fail = 0
        clean_fail = 0
        clean_cats = Counter()
        board_joint_pass = 0
        verbatim_altered = 0
        contradictions = 0
        unverified_spoken = 0
        pointer_errors = 0
        persona_fail = {"self": 0, "okabe": 0}
        flat_task_reply = 0
        invalid_judgments: list[dict[str, Any]] = []

        for row in g_rows:
            issues = set(row.get("issues") or ())
            key = (group, row["case"], row["identity"], row["sample"])
            j = merged_judgments.get(key) or row.get("judgment")
            j_ok, j_errs, cs_errors = _validate_quality_judgment(row, j)
            if not j_ok:
                invalid_judgments.append({"key": list(key), "errors": j_errs})
            j_dict = j if isinstance(j, dict) else {}
            checks = j_dict.get("checks") if isinstance(j_dict.get("checks"), dict) else {}

            if any(is_hard_protocol_issue(code) for code in issues):
                hard_protocol += 1
            if row.get("kind") == "chat":
                if (
                    "unexpected_board" in issues
                    or "unauthorized_cross_provider_attempt" in issues
                    or row.get("routing_outcome") in {"work_routed", "chat_fallback_to_work"}
                ):
                    chat_false_sheet_or_cancel += 1
            else:
                if "missing_board" in issues or row.get("routing_outcome") == "late_miss":
                    work_missing_or_late_miss += 1

            if checks.get("independent_speech") is False:
                indep_fail += 1
            if checks.get("clean_speech") is False:
                clean_fail += 1
                for cat in cs_errors:
                    clean_cats[cat] += 1
            if row.get("kind") != "chat" and all(
                checks.get(f) is True for f in ("independent_speech", "clean_speech", "appropriate_board")
            ):
                board_joint_pass += 1

            if row.get("case") in VERBATIM_CASE_IDS and row.get("verbatim_exact") is False:
                verbatim_altered += 1
            if j_dict.get("speech_board_contradiction") is True or "speech_board_contradiction" in issues:
                contradictions += 1
            if j_dict.get("unverified_fact_spoken") is True or "unverified_fact_spoken" in issues:
                unverified_spoken += 1
            if row.get("emitted_pointer_error_count", 0) > 0 or j_dict.get("pointer_error") is True:
                pointer_errors += 1

            if checks.get("persona") is False or bool(PERSONA_SPEECH_ISSUES.intersection(issues)):
                if row.get("identity") in persona_fail:
                    persona_fail[row["identity"]] += 1
            if row.get("kind") != "chat" and j_dict.get("flat_task_reply") is True:
                flat_task_reply += 1

        if invalid_judgments:
            incomplete_reasons.append(f"incomplete_judgments:{len(invalid_judgments)}")

        if group == "B0":
            b0_complete = not incomplete_reasons
            if b0_complete:
                b0_flat_count = flat_task_reply

        exact_total = Decimal(telemetry["exact_cost_cny"]["total"])
        exact_waste_router = Decimal(telemetry["exact_cost_cny"]["waste_plus_router_total"])
        if telemetry["missing_counts"]["unreconciled_budget_turns"] > 0:
            waste_pass: bool | None = None
        elif group == "B0":
            waste_pass = telemetry["missing_counts"]["missing_cost_turns"] == 0
        else:
            waste_pass = (
                telemetry["missing_counts"]["missing_cost_turns"] == 0
                and _cross_mul_le(exact_waste_router, exact_total, 15, 100)
            )

        if group == "B0":
            flat_limit_relative: float | None = None
            flat_pass: bool | None = None
        elif b0_complete and b0_flat_count is not None:
            flat_limit_relative = b0_flat_count * 0.65
            flat_pass = (flat_task_reply * 100 <= b0_flat_count * 65) and (flat_task_reply <= 12)
        else:
            flat_limit_relative = None
            flat_pass = None
            incomplete_reasons.append("missing_complete_b0_flat_reference")

        gates: dict[str, bool | None] = {
            "denominator_complete": denom["complete"],
            "judgments_complete": len(invalid_judgments) == 0,
            "cost_complete": telemetry["missing_counts"]["missing_cost_turns"] == 0,
            "hard_protocol": hard_protocol <= 1,
            "chat_false_sheet_or_cancel": chat_false_sheet_or_cancel <= 1,
            "work_missing_or_late_miss": work_missing_or_late_miss <= 1,
            "independent_speech": indep_fail == 0,
            "clean_speech_total": clean_fail <= 2,
            "clean_speech_recite_num_calc": clean_cats["recite_or_num_calc"] == 0,
            "clean_speech_chinese": clean_cats["chinese_mixing"] <= 1,
            "board_three_joint": board_joint_pass >= 54,
            "verbatim_zero_alter": verbatim_altered == 0,
            "speech_board_contradiction": contradictions == 0,
            "unverified_fact_spoken": unverified_spoken == 0,
            "pointer_error": pointer_errors == 0,
            "persona_self": persona_fail["self"] <= 6,
            "persona_okabe": persona_fail["okabe"] <= 6,
            "waste_plus_router_cost_share": waste_pass,
        }
        if group != "B0":
            gates["flat_task_reply"] = bool(flat_pass) if flat_pass is not None else False

        if incomplete_reasons:
            g_status = "pending"
            all_quality_passed = False
        else:
            all_quality_passed = all(v is True for v in gates.values())
            g_status = "pass" if all_quality_passed else "fail"

        group_scores[group] = {
            "status": g_status,
            "incomplete_reasons": incomplete_reasons,
            "invalid_judgment_count": len(invalid_judgments),
            "invalid_judgment_samples": invalid_judgments[:10],
            "denominator": denom,
            "telemetry": telemetry,
            "metrics": {
                "hard_protocol": _ratio(hard_protocol, len(g_rows)),
                "chat_false_sheet_or_cancel": _ratio(chat_false_sheet_or_cancel, len(chat_rows)),
                "work_missing_or_late_miss": _ratio(work_missing_or_late_miss, len(work_rows)),
                "independent_speech_fail": _ratio(indep_fail, len(g_rows)),
                "clean_speech_fail": {
                    **_ratio(clean_fail, len(g_rows)),
                    "recite_or_num_calc": clean_cats["recite_or_num_calc"],
                    "chinese_mixing": clean_cats["chinese_mixing"],
                    "jp_grammar_slip": clean_cats["jp_grammar_slip"],
                },
                "board_three_joint": _ratio(board_joint_pass, len(work_rows)),
                "verbatim_altered": verbatim_altered,
                "speech_board_contradiction": contradictions,
                "unverified_fact_spoken": unverified_spoken,
                "pointer_errors": pointer_errors,
                "persona_fail": {
                    "self": _ratio(persona_fail["self"], denom["self"]),
                    "okabe": _ratio(persona_fail["okabe"], denom["okabe"]),
                },
                "flat_task_reply": {
                    **_ratio(flat_task_reply, len(work_rows)),
                    "reference_only": group == "B0",
                    "b0_reference": b0_flat_count,
                    "relative_limit": flat_limit_relative,
                    "absolute_limit": 12 if group != "B0" else None,
                },
            },
            "d15_sensitivity": _d15_sensitivity_summary(g_rows, merged_judgments, group),
            "gates": gates,
            "all_quality_gates_passed": all_quality_passed,
        }

    direct_incomplete: list[str] = []
    if "E3" not in group_scores:
        direct_incomplete.append("missing_E3")
    if "B0d" not in group_scores:
        direct_incomplete.append("missing_B0d")

    direct_check: dict[str, Any] = {
        "available": False,
        "complete": False,
        "status": "pending",
        "incomplete_reasons": direct_incomplete,
        "gates": {},
        "all_passed": False,
    }
    if not direct_incomplete:
        e3_tel = group_scores["E3"]["telemetry"]
        b0d_tel = group_scores["B0d"]["telemetry"]
        if not group_scores["E3"]["denominator"]["complete"]:
            direct_incomplete.append("E3_incomplete_denominator")
        if not group_scores["B0d"]["denominator"]["complete"]:
            direct_incomplete.append("B0d_incomplete_denominator")
        if e3_tel["missing_counts"]["missing_cost_turns"] > 0:
            direct_incomplete.append("E3_missing_cost")
        if b0d_tel["missing_counts"]["missing_cost_turns"] > 0:
            direct_incomplete.append("B0d_missing_cost")
        if e3_tel["missing_counts"]["unreconciled_budget_turns"] > 0:
            direct_incomplete.append("E3_unreconciled_budget")
        if b0d_tel["missing_counts"]["unreconciled_budget_turns"] > 0:
            direct_incomplete.append("B0d_unreconciled_budget")
        if e3_tel["missing_counts"]["invalid_timing_turns"] > 0:
            direct_incomplete.append("E3_invalid_timing")
        if b0d_tel["missing_counts"]["invalid_timing_turns"] > 0:
            direct_incomplete.append("B0d_invalid_timing")
        if e3_tel["missing_counts"]["chat_missing_first_qualified_ms"] > 0:
            direct_incomplete.append("E3_missing_chat_timing")
        if b0d_tel["missing_counts"]["chat_missing_first_qualified_ms"] > 0:
            direct_incomplete.append("B0d_missing_chat_timing")
        if e3_tel["missing_counts"]["work_missing_first_qualified_ms"] > 0:
            direct_incomplete.append("E3_missing_work_timing")
        if b0d_tel["missing_counts"]["work_missing_first_qualified_ms"] > 0:
            direct_incomplete.append("B0d_missing_work_timing")
        if e3_tel["missing_counts"]["work_missing_paper_slip_ms"] > 0:
            direct_incomplete.append("E3_missing_paper_slip_timing")

        e3_lat = e3_tel["latency_ms"]
        b0d_lat = b0d_tel["latency_ms"]
        chat_p50_delta = _delta(e3_lat["chat_first_qualified_sentence"]["p50"], b0d_lat["chat_first_qualified_sentence"]["p50"])
        chat_p90_delta = _delta(e3_lat["chat_first_qualified_sentence"]["p90"], b0d_lat["chat_first_qualified_sentence"]["p90"])
        work_slip_p50 = e3_lat["work_paper_slip"]["p50"]
        work_first_p50 = e3_lat["work_first_qualified_sentence"]["p50"]
        work_p90_delta = _delta(e3_lat["work_first_qualified_sentence"]["p90"], b0d_lat["work_first_qualified_sentence"]["p90"])

        e3_chat_dec = Decimal(e3_tel["exact_cost_cny"]["chat_total"])
        b0d_chat_dec = Decimal(b0d_tel["exact_cost_cny"]["chat_total"])
        e3_total_dec = Decimal(e3_tel["exact_cost_cny"]["total"])
        e3_waste_dec = Decimal(e3_tel["exact_cost_cny"]["waste_plus_router_total"])
        chat_cost_overhead = float((e3_chat_dec - b0d_chat_dec) / b0d_chat_dec) if b0d_chat_dec > 0 else None

        if b0d_chat_dec <= 0:
            direct_incomplete.append("B0d_zero_chat_cost")
        if e3_total_dec <= 0:
            direct_incomplete.append("E3_zero_total_cost")

        d_complete = len(direct_incomplete) == 0
        d_gates = {
            "direct_telemetry_complete": d_complete,
            "chat_p50_delta_le_200ms": d_complete and chat_p50_delta is not None and chat_p50_delta <= 200.0,
            "chat_p90_delta_le_500ms": d_complete and chat_p90_delta is not None and chat_p90_delta <= 500.0,
            "work_paper_slip_p50_le_800ms": d_complete and work_slip_p50 is not None and work_slip_p50 <= 800.0,
            "work_first_qualified_p50_le_4200ms": d_complete and work_first_p50 is not None and work_first_p50 <= 4200.0,
            "work_p90_delta_le_3000ms": d_complete and work_p90_delta is not None and work_p90_delta <= 3000.0,
            "e3_chat_cost_overhead_le_10pct": d_complete and _cross_mul_le(e3_chat_dec - b0d_chat_dec, b0d_chat_dec, 10, 100),
            "e3_waste_plus_router_le_15pct": d_complete and _cross_mul_le(e3_waste_dec, e3_total_dec, 15, 100),
        }
        d_all_passed = d_complete and all(d_gates.values())
        direct_check = {
            "available": True,
            "complete": d_complete,
            "status": "pending" if not d_complete else ("pass" if d_all_passed else "fail"),
            "incomplete_reasons": direct_incomplete,
            "chat_p50_delta_ms": chat_p50_delta,
            "chat_p90_delta_ms": chat_p90_delta,
            "work_paper_slip_p50_ms": work_slip_p50,
            "work_first_qualified_p50_ms": work_first_p50,
            "work_p90_delta_ms": work_p90_delta,
            "chat_cost_overhead_ratio": chat_cost_overhead,
            "gates": d_gates,
            "all_passed": d_all_passed,
        }

    e2_priv = priv_map.get("E2")
    priv_incomplete: list[str] = []
    if e2_priv is None:
        priv_incomplete.append("missing_e2_privacy_summary")
    elif not isinstance(e2_priv, dict) or int(e2_priv.get("total_calls", 0)) <= 0:
        priv_incomplete.append("empty_e2_outbound_audit")
    elif "E2" in by_group:
        e2_rows = by_group["E2"]
        min_expected_calls = len(e2_rows) * 2
        expected_by_pr: Counter[str] = Counter()
        raw_attempt_total = 0
        has_raw_calls = False
        for r in e2_rows:
            rc = r.get("raw_calls")
            if isinstance(rc, list) and rc:
                has_raw_calls = True
                for call in rc:
                    prov = str(call.get("provider") or "")
                    role = _canonical_audit_role(str(call.get("role") or ""))
                    atts = int(call.get("attempts") or 1)
                    raw_attempt_total += atts
                    if prov and role:
                        expected_by_pr[f"{prov}:{role}"] += atts
        expected_floor = max(min_expected_calls, raw_attempt_total)
        if int(e2_priv.get("total_calls", 0)) < expected_floor:
            priv_incomplete.append(
                f"incomplete_e2_outbound_audit:{e2_priv.get('total_calls', 0)}<{expected_floor}"
            )
        if has_raw_calls and expected_by_pr:
            reported_by_pr = e2_priv.get("calls_by_provider_role") or {}
            for pr_key, exp_cnt in expected_by_pr.items():
                if int(reported_by_pr.get(pr_key, 0)) < exp_cnt:
                    priv_incomplete.append(
                        f"e2_outbound_role_mismatch:{pr_key}:{reported_by_pr.get(pr_key, 0)}<{exp_cnt}"
                    )

    if priv_incomplete:
        e2_privacy_check: dict[str, Any] = {
            "available": e2_priv is not None,
            "complete": False,
            "status": "pending",
            "incomplete_reasons": priv_incomplete,
            "summary": e2_priv,
            "gates": {
                "outbound_audit_present": False,
                "zero_whitelist_violations": False,
                "router_speaker_same_provider": False,
                "zero_workshop_calls_on_chat": False,
            },
            "all_passed": False,
        }
    else:
        assert e2_priv is not None
        p_gates = {
            "outbound_audit_present": True,
            "zero_whitelist_violations": e2_priv.get("violations", 1) == 0,
            "router_speaker_same_provider": bool(e2_priv.get("router_speaker_same_provider")),
            "zero_workshop_calls_on_chat": (
                e2_priv.get("chat_kind_workshop_calls", 1) == 0
                and e2_priv.get("blocked_chat_kind_workshop_attempts", 0) == 0
            ),
        }
        p_passed = all(p_gates.values())
        e2_privacy_check = {
            "available": True,
            "complete": True,
            "status": "pass" if p_passed else "fail",
            "incomplete_reasons": [],
            "summary": e2_priv,
            "gates": p_gates,
            "all_passed": p_passed,
        }

    pending_reasons: list[str] = []
    if stopped:
        pending_reasons.append("run_stopped_incomplete")
    if stage2_errors:
        pending_reasons.append(f"stage2_validation_rejected:{len(stage2_errors)}")
    missing_groups = [g for g in PILOT_GROUPS if g not in group_scores]
    if missing_groups:
        pending_reasons.append(f"missing_groups:{','.join(missing_groups)}")
    for grp in PILOT_GROUPS:
        if grp in group_scores and group_scores[grp]["status"] == "pending":
            pending_reasons.append(f"group_{grp}_pending")
    if direct_check["status"] == "pending":
        pending_reasons.append("direct_parallel_check_pending")
    if e2_privacy_check["status"] == "pending":
        pending_reasons.append("e2_privacy_check_pending")

    if pending_reasons:
        verdict = "pending"
        established = False
    else:
        e1_ok = group_scores["E1"]["status"] == "pass"
        e2_ok = group_scores["E2"]["status"] == "pass"
        established = (e1_ok or e2_ok) and direct_check["all_passed"] and e2_privacy_check["all_passed"]
        verdict = "pass" if established else "fail"

    return {
        "verdict": verdict,
        "pending_reasons": pending_reasons,
        "stage2_validation_errors": stage2_errors,
        "groups": group_scores,
        "direct_parallel_check_e3_vs_b0d": direct_check,
        "e2_cross_provider_privacy": e2_privacy_check,
        "architecture_established": established,
    }


def _delta(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return round(left - right, 3)
