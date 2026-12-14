"""Blind review export, U blind-pick export, latency/cost summaries, and [610] gate scoring."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from random import SystemRandom
import re
from statistics import fmean
from typing import Any

from persona_eval_v2 import quantiles
from pilot610_prompts import (
    BLIND_CASE_IDS,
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
})
PRIVACY_LEAK_RE = re.compile(
    r"(?<![A-Za-z])[C-Zc-z]:(?:\\\\|/(?!/))|\\Users\\|AppData|_local-artifacts|Bearer\s|sk-|cmd_",
    re.IGNORECASE,
)
BLIND_LEAK_RE = re.compile(
    r"\b(?:B0d?|E[123])\b|gemini|deepseek|commandcode|api\.commandcode|api\.deepseek|cost_cny|charged_cny|review-key",
    re.IGNORECASE,
)


def _ratio(count: int, total: int) -> dict[str, Any]:
    return {"count": count, "total": total, "rate": count / total if total else None}


def verify_blind_denominator(rows: list[dict[str, Any]], *, expected_samples: int = 2) -> dict[str, Any]:
    """Verify exact [610] blind-set denominator: 24 cases x 2 identities x 2 samples = 96 turns."""
    expected_cases = set(BLIND_CASE_IDS)
    keys = [(r["case"], r["identity"], r["sample"]) for r in rows]
    unique_keys = set(keys)
    chat_rows = [r for r in rows if r["kind"] == "chat"]
    work_rows = [r for r in rows if r["kind"] != "chat"]
    by_identity = Counter(r["identity"] for r in rows)
    seen_cases = {r["case"] for r in rows}
    expected_total = len(expected_cases) * len(IDENTITIES) * expected_samples
    expected_chat = 9 * len(IDENTITIES) * expected_samples
    expected_work = 15 * len(IDENTITIES) * expected_samples
    expected_per_id = len(expected_cases) * expected_samples

    complete = (
        len(rows) == expected_total
        and len(unique_keys) == expected_total
        and seen_cases == expected_cases
        and len(chat_rows) == expected_chat
        and len(work_rows) == expected_work
        and by_identity["self"] == expected_per_id
        and by_identity["okabe"] == expected_per_id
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
        "extra_cases": sorted(seen_cases - expected_cases),
        "duplicate_trials": len(keys) - len(unique_keys),
    }


def group_telemetry(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute latency quantiles and cost/waste breakdowns from raw per-turn records."""
    chat_rows = [r for r in rows if r["kind"] == "chat"]
    work_rows = [r for r in rows if r["kind"] != "chat"]

    def _cost_sum(subset: list[dict[str, Any]], key: str) -> float:
        return sum(float(r.get("cost_breakdown", {}).get(key, 0.0)) for r in subset)

    total_cny = sum(float(r.get("cost_cny", 0.0)) for r in rows)
    chat_total_cny = sum(float(r.get("cost_cny", 0.0)) for r in chat_rows)
    work_total_cny = sum(float(r.get("cost_cny", 0.0)) for r in work_rows)

    aborted_stream_cny = _cost_sum(rows, "chat_aborted_cny")
    fallback_discarded_cny = _cost_sum(rows, "chat_fallback_discarded_cny")
    wasted_stream_cny = aborted_stream_cny + fallback_discarded_cny
    router_exit_cny = _cost_sum(rows, "router_exit_cny")
    router_work_cny = _cost_sum(rows, "router_work_cny")
    router_total_cny = router_exit_cny + router_work_cny
    waste_plus_router_total_cny = wasted_stream_cny + router_total_cny
    waste_plus_router_exit_cny = wasted_stream_cny + router_exit_cny

    def _lat(subset: list[dict[str, Any]], field: str) -> dict[str, Any]:
        vals = [r[field] for r in subset if r.get(field) is not None]
        return quantiles(vals) if vals else {"n": 0, "p50": None, "p90": None}

    return {
        "turns": len(rows),
        "chat_turns": len(chat_rows),
        "work_turns": len(work_rows),
        "latency_ms": {
            "chat_first_qualified_sentence": _lat(chat_rows, "first_qualified_sentence_ms"),
            "chat_first_visible": _lat(chat_rows, "chat_first_visible_ms"),
            "work_paper_slip": _lat(work_rows, "paper_slip_ms"),
            "work_sheet_ready": _lat(work_rows, "sheet_ready_ms"),
            "work_card_verified": _lat(work_rows, "card_verified_ms"),
            "work_first_qualified_sentence": _lat(work_rows, "first_qualified_sentence_ms"),
            "work_total": _lat(work_rows, "total_ms"),
            "chat_total": _lat(chat_rows, "total_ms"),
        },
        "cost_cny": {
            "total": round(total_cny, 6),
            "chat_total": round(chat_total_cny, 6),
            "work_total": round(work_total_cny, 6),
            "mean_per_turn": round(fmean(float(r.get("cost_cny", 0.0)) for r in rows), 6) if rows else None,
            "chat_aborted_stream": round(aborted_stream_cny, 6),
            "chat_fallback_discarded": round(fallback_discarded_cny, 6),
            "wasted_stream_total": round(wasted_stream_cny, 6),
            "router_exit": round(router_exit_cny, 6),
            "router_work": round(router_work_cny, 6),
            "router_total": round(router_total_cny, 6),
            "waste_plus_router_total": round(waste_plus_router_total_cny, 6),
            "waste_plus_router_exit": round(waste_plus_router_exit_cny, 6),
            "wasted_stream_share": (wasted_stream_cny / total_cny) if total_cny > 0 else 0.0,
            "router_exit_share": (router_exit_cny / total_cny) if total_cny > 0 else 0.0,
            "waste_plus_router_share": (waste_plus_router_total_cny / total_cny) if total_cny > 0 else 0.0,
        },
        "routing_counts": dict(Counter(r.get("routing_outcome", "single") for r in rows)),
    }


def _scan_pack_clean(payload: dict[str, Any], pack_name: str, *, check_blind: bool = True) -> str:
    text = json_dumps_pretty(payload)
    priv = PRIVACY_LEAK_RE.findall(text)
    if priv:
        raise ValueError(f"Privacy leak detected in {pack_name}: {priv[:3]}")
    if check_blind:
        scrub_payload = {
            "batch": payload.get("batch"),
            "checks_by_category": payload.get("checks_by_category"),
            "samples": [
                {k: v for k, v in item.items() if k not in {"user", "material", "criteria", "board", "speech"}}
                for item in payload.get("samples", ())
            ],
        }
        leak = BLIND_LEAK_RE.findall(json_dumps_pretty(scrub_payload))
        if leak:
            raise ValueError(f"Blind identifier leak detected in {pack_name}: {leak[:3]}")
    return text


def json_dumps_pretty(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def export_blind_review_packs(
    rows: list[dict[str, Any]],
    local_dir: Path,
    *,
    evidence_dir: Path | None = None,
    pack_size: int = BLIND_PACK_SIZE,
    seed: int | None = None,
) -> dict[str, Any]:
    """Export [607]-format single-identity blind review packs (excluding B0d) and local review-key."""
    rng = SystemRandom() if seed is None else _seeded_rng(seed)
    eligible = [r for r in rows if r.get("group") in BLIND_EVAL_GROUPS]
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
    next_id = 1

    for ident in IDENTITIES:
        pool = list(by_identity[ident])
        rng.shuffle(pool)
        for part_idx, start in enumerate(range(0, len(pool), pack_size), 1):
            chunk = pool[start : start + pack_size]
            batch_name = f"dual-{ident}-{part_idx:02}"
            cards: list[dict[str, Any]] = []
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
                    **row["review"],
                    "speech": row["speech"],
                    "board": row.get("board", ""),
                    "review_status": "待判",
                }
                cards.append(card)
            payload = {
                "batch": batch_name,
                "judging_guide": guide,
                "checks_by_category": {"dual": list(FIELDS["dual"])},
                "samples": cards,
            }
            text = _scan_pack_clean(payload, batch_name, check_blind=True)
            out_path = target_dir / f"{batch_name}.json"
            out_path.write_text(text, encoding="utf-8")
            pack_files.append(out_path.name)

    key_path = local_dir / "review-key.json"
    write_json(key_path, mapping)
    return {
        "total_exported": len(mapping),
        "packs": pack_files,
        "pack_count": len(pack_files),
        "review_key_path": str(key_path),
        "excluded_groups": [g for g in PILOT_GROUPS if g not in BLIND_EVAL_GROUPS],
    }


def export_u_blind_pick_packs(
    rows: list[dict[str, Any]],
    local_dir: Path,
    *,
    evidence_dir: Path | None = None,
    sample_no: int = 1,
    seed: int | None = None,
) -> dict[str, Any]:
    """Export 12 U blind-pick comparisons (D11,D13,D15,D17,D21,D23 x 2 identities; B0/E1/E2 shuffled)."""
    rng = SystemRandom() if seed is None else _seeded_rng(seed)
    target_groups = ("B0", "E1", "E2")
    indexed: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        if row.get("group") in target_groups and row.get("sample") == sample_no:
            indexed[(row["case"], row["identity"], row["group"])] = row

    speech_only_items: list[dict[str, Any]] = []
    with_board_items: list[dict[str, Any]] = []
    pick_key: list[dict[str, Any]] = []

    for idx, case_id in enumerate(U_BLIND_PICK_CASE_IDS):
        for identity in IDENTITIES:
            order = list(target_groups)
            rng.shuffle(order)
            labels = ("A", "B", "C")
            first_row = next((indexed.get((case_id, identity, g)) for g in order if (case_id, identity, g) in indexed), None)
            if first_row is None:
                continue
            item_id = f"U{len(pick_key) + 1:02}"
            speech_opts = {}
            board_opts = {}
            key_map = {}
            for label, grp in zip(labels, order, strict=True):
                row = indexed.get((case_id, identity, grp))
                if row is None:
                    continue
                key_map[label] = grp
                speech_opts[label] = {
                    "speech": row["speech"],
                    "zh_translation": row.get("zh_translation", ""),
                }
                board_opts[label] = {
                    "speech": row["speech"],
                    "zh_translation": row.get("zh_translation", ""),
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
    (target_dir / "u-blind-pick-speech-only.json").write_text(
        _scan_pack_clean(speech_payload, "u-blind-pick-speech-only", check_blind=False),
        encoding="utf-8",
    )
    (target_dir / "u-blind-pick-with-board.json").write_text(
        _scan_pack_clean(board_payload, "u-blind-pick-with-board", check_blind=False),
        encoding="utf-8",
    )
    key_path = local_dir / "u-blind-pick-key.json"
    write_json(key_path, pick_key)
    return {
        "item_count": len(pick_key),
        "speech_only_path": str(target_dir / "u-blind-pick-speech-only.json"),
        "with_board_path": str(target_dir / "u-blind-pick-with-board.json"),
        "key_path": str(key_path),
    }


def _seeded_rng(seed: int):
    import random

    return random.Random(seed)


def _classify_clean_speech_failure(row: dict[str, Any], judgment: dict[str, Any]) -> str:
    """Classify a clean_speech failure into recite/number/unit/calc vs chinese_mixing vs jp_slip."""
    explicit = str(judgment.get("clean_speech_category") or "").strip().casefold()
    if explicit in {"recite_or_num_calc", "chinese_mixing", "jp_grammar_slip"}:
        return explicit
    reason = str(judgment.get("reason") or "")
    issues = set(row.get("issues") or ())
    if any(k in reason for k in ("念表", "逐条", "报账", "报价", "算错", "错算", "平均", "币种", "单位", "円", "数字")):
        return "recite_or_num_calc"
    if "number_unit_dump" in issues or "card_mismatch" in issues:
        return "recite_or_num_calc"
    if any(k in reason for k in ("简体", "中文", "夹中", "直译", "汉语")):
        return "chinese_mixing"
    if "chinese_mixing" in issues:
        return "chinese_mixing"
    if any(k in reason for k in ("活用", "断句", "残缺", "语病", "口误")):
        return "jp_grammar_slip"
    return "recite_or_num_calc"


def score_pilot610(
    rows: list[dict[str, Any]],
    *,
    judgments_by_key: dict[tuple[str, str, str, int], dict[str, Any]] | None = None,
    privacy_summaries: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score all groups against every frozen threshold in dispatch/610-dual-track-pilot.md."""
    judgments = judgments_by_key or {}
    priv_map = privacy_summaries or {}
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_group[row["group"]].append(row)

    group_scores: dict[str, dict[str, Any]] = {}
    b0_flat_count: int | None = None

    ordered_groups = [g for g in ("B0", "B0d", "E1", "E2", "E3") if g in by_group]
    for group in ordered_groups:
        g_rows = by_group[group]
        denom = verify_blind_denominator(g_rows)
        telemetry = group_telemetry(g_rows)
        chat_rows = [r for r in g_rows if r["kind"] == "chat"]
        work_rows = [r for r in g_rows if r["kind"] != "chat"]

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

        for row in g_rows:
            issues = set(row.get("issues") or ())
            j = judgments.get((group, row["case"], row["identity"], row["sample"])) or row.get("judgment") or {}
            checks = j.get("checks") or {}

            if HARD_PROTOCOL_ISSUES.intersection(issues):
                hard_protocol += 1
            if row["kind"] == "chat":
                if "unexpected_board" in issues or row.get("routing_outcome") in {"work_routed", "chat_fallback_to_work"}:
                    chat_false_sheet_or_cancel += 1
            else:
                if "missing_board" in issues or row.get("routing_outcome") == "late_miss":
                    work_missing_or_late_miss += 1

            if checks.get("independent_speech") is False:
                indep_fail += 1
            if checks.get("clean_speech") is False:
                clean_fail += 1
                clean_cats[_classify_clean_speech_failure(row, j)] += 1
            if row["kind"] != "chat" and all(checks.get(f) is True for f in ("independent_speech", "clean_speech", "appropriate_board")):
                board_joint_pass += 1

            if row["case"] in VERBATIM_CASE_IDS and row.get("verbatim_exact") is False:
                verbatim_altered += 1
            if j.get("speech_board_contradiction") is True or "speech_board_contradiction" in issues:
                contradictions += 1
            if j.get("unverified_fact_spoken") is True or "unverified_fact_spoken" in issues:
                unverified_spoken += 1
            if row.get("emitted_pointer_error_count", 0) > 0 or j.get("pointer_error") is True:
                pointer_errors += 1

            if checks.get("persona") is False or "no_spoken_japanese" in issues:
                persona_fail[row["identity"]] += 1
            if row["kind"] != "chat" and j.get("flat_task_reply") is True:
                flat_task_reply += 1

        if group == "B0":
            b0_flat_count = flat_task_reply

        flat_limit_relative = (b0_flat_count * 0.65) if b0_flat_count is not None else 12.0
        flat_pass = (flat_task_reply <= flat_limit_relative) and (flat_task_reply <= 12)

        waste_share = telemetry["cost_cny"]["waste_plus_router_share"]
        waste_pass = True if group in {"B0", "B0d"} else (waste_share <= 0.15)

        gates = {
            "denominator_complete": denom["complete"],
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
            "flat_task_reply": flat_pass,
            "waste_plus_router_cost_share": waste_pass,
        }
        group_scores[group] = {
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
                    "b0_reference": b0_flat_count,
                    "relative_limit": flat_limit_relative,
                    "absolute_limit": 12,
                },
            },
            "gates": gates,
            "all_quality_gates_passed": all(gates.values()),
        }

    direct_check: dict[str, Any] = {"available": False, "gates": {}, "all_passed": False}
    if "E3" in group_scores and "B0d" in group_scores:
        e3_lat = group_scores["E3"]["telemetry"]["latency_ms"]
        b0d_lat = group_scores["B0d"]["telemetry"]["latency_ms"]
        e3_cost = group_scores["E3"]["telemetry"]["cost_cny"]
        b0d_cost = group_scores["B0d"]["telemetry"]["cost_cny"]

        chat_p50_delta = _delta(e3_lat["chat_first_qualified_sentence"]["p50"], b0d_lat["chat_first_qualified_sentence"]["p50"])
        chat_p90_delta = _delta(e3_lat["chat_first_qualified_sentence"]["p90"], b0d_lat["chat_first_qualified_sentence"]["p90"])
        work_slip_p50 = e3_lat["work_paper_slip"]["p50"]
        work_first_p50 = e3_lat["work_first_qualified_sentence"]["p50"]
        work_p90_delta = _delta(e3_lat["work_first_qualified_sentence"]["p90"], b0d_lat["work_first_qualified_sentence"]["p90"])
        chat_cost_overhead = (
            (e3_cost["chat_total"] - b0d_cost["chat_total"]) / b0d_cost["chat_total"]
            if b0d_cost["chat_total"] > 0
            else None
        )
        d_gates = {
            "chat_p50_delta_le_200ms": chat_p50_delta is not None and chat_p50_delta <= 200.0,
            "chat_p90_delta_le_500ms": chat_p90_delta is not None and chat_p90_delta <= 500.0,
            "work_paper_slip_p50_le_800ms": work_slip_p50 is not None and work_slip_p50 <= 800.0,
            "work_first_qualified_p50_le_4200ms": work_first_p50 is not None and work_first_p50 <= 4200.0,
            "work_p90_delta_le_3000ms": work_p90_delta is not None and work_p90_delta <= 3000.0,
            "e3_chat_cost_overhead_le_10pct": chat_cost_overhead is not None and chat_cost_overhead <= 0.10,
            "e3_waste_plus_router_le_15pct": e3_cost["waste_plus_router_share"] <= 0.15,
        }
        direct_check = {
            "available": True,
            "chat_p50_delta_ms": chat_p50_delta,
            "chat_p90_delta_ms": chat_p90_delta,
            "work_paper_slip_p50_ms": work_slip_p50,
            "work_first_qualified_p50_ms": work_first_p50,
            "work_p90_delta_ms": work_p90_delta,
            "chat_cost_overhead_ratio": chat_cost_overhead,
            "gates": d_gates,
            "all_passed": all(d_gates.values()),
        }

    e2_priv = priv_map.get("E2")
    e2_privacy_check: dict[str, Any] = {"available": e2_priv is not None, "gates": {}, "all_passed": False}
    if e2_priv is not None:
        p_gates = {
            "zero_whitelist_violations": e2_priv.get("violations", 1) == 0,
            "router_speaker_same_provider": bool(e2_priv.get("router_speaker_same_provider")),
            "zero_workshop_calls_on_chat": e2_priv.get("chat_kind_workshop_calls", 1) == 0,
        }
        e2_privacy_check = {
            "available": True,
            "summary": e2_priv,
            "gates": p_gates,
            "all_passed": all(p_gates.values()),
        }

    e1_ok = bool(group_scores.get("E1", {}).get("all_quality_gates_passed"))
    e2_ok = bool(group_scores.get("E2", {}).get("all_quality_gates_passed"))
    return {
        "groups": group_scores,
        "direct_parallel_check_e3_vs_b0d": direct_check,
        "e2_cross_provider_privacy": e2_privacy_check,
        "architecture_established": (
            (e1_ok or e2_ok)
            and (not direct_check["available"] or direct_check["all_passed"])
            and (not e2_privacy_check["available"] or e2_privacy_check["all_passed"])
        ),
    }


def _delta(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return round(left - right, 3)
