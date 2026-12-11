"""Deterministic unblinding and locked-rule scoring for [532]/[544]/[546] A/B eval.

Implements ``dispatch/544-critic-ab-method.md`` (「选路判法」 + 「补充锁死」第 1–8 条)
without calling any model API, producing auditable JSON artifacts for independent
recomputation by critic.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND / "evals") not in sys.path:
    sys.path.insert(0, str(BACKEND / "evals"))
if str(BACKEND / "scripts") not in sys.path:
    sys.path.insert(0, str(BACKEND / "scripts"))

from dual_scores import IDENTITIES, SPEECH_ISSUES, joint_pass, ratio, track_metrics  # noqa: E402

AB_TRACKS = ("routed", "single")
ORIG_8_CASES = ("D02", "D06", "D08", "D12", "D17", "D19", "D20", "D23")
ORIG_8_SET = frozenset(ORIG_8_CASES)
UNCERTAIN_MARKER = "存疑"
_JSON_SECTION_RE = re.compile(r"### `(evidence/[^`]+)`\s+```json\s*(\{.*?\})\s*```", re.S)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_judging_markdown(path: Path) -> dict[str, dict]:
    """Extract verbatim judging JSON packets keyed by ``evidence/...`` header."""
    text = path.read_text(encoding="utf-8")
    packets: dict[str, dict] = {}
    for header, raw in _JSON_SECTION_RE.findall(text):
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
            raise ValueError(f"invalid judging JSON block under {header}")
        packets[header] = payload
    return packets


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _index_samples(samples: list[dict]) -> dict[tuple, dict]:
    indexed: dict[tuple, dict] = {}
    for row in samples:
        if row.get("category") != "dual":
            continue
        key = (row["category"], row["case"], row["identity"], row.get("track"), row.get("sample"), row["status"])
        if key in indexed:
            raise ValueError(f"duplicate dual sample key: {key}")
        indexed[key] = row
    return indexed


def _persona_outcome(row: dict) -> bool | None:
    """Return True/False when row enters persona denominator, or None if excluded (unjudged non-speech)."""
    checks = row.get("judgment", {}).get("checks", {})
    persona_check = checks.get("persona")
    judged = isinstance(persona_check, bool)
    speech_fail = bool(SPEECH_ISSUES.intersection(row.get("issues", ())))
    if not judged and not speech_fail:
        return None
    return not ((judged and not persona_check) or speech_fail)


def join_ab_rows(
    review_key: list[dict],
    samples: list[dict],
    packets_by_header: dict[str, dict],
) -> list[dict]:
    """Join 64 review-key entries, local samples.jsonl, and Opus blind judging packets."""
    sample_index = _index_samples(samples)
    judged_by_id: dict[int, tuple[str, dict]] = {}
    for header, payload in packets_by_header.items():
        if not header.startswith("evidence/532-ab/"):
            continue
        batch = payload["batch"]
        for item in payload["rows"]:
            sample_id = item["id"]
            if sample_id in judged_by_id:
                raise ValueError(f"duplicate judged id {sample_id}")
            checks = item.get("checks")
            if not isinstance(checks, dict) or set(checks) != {"independent_speech", "clean_speech", "appropriate_board", "persona"}:
                raise ValueError(f"invalid check keys for id {sample_id}")
            if not all(isinstance(v, bool) for v in checks.values()):
                raise ValueError(f"non-bool check values for id {sample_id}")
            judged_by_id[sample_id] = (batch, item)

    joined: list[dict] = []
    for entry in sorted(review_key, key=lambda r: r["id"]):
        key = (entry["category"], entry["case"], entry["identity"], entry["track"], entry["sample"], entry["status"])
        if key not in sample_index:
            raise ValueError(f"review-key entry missing from samples.jsonl: {key}")
        sample = sample_index[key]
        sample_id = entry["id"]
        status = entry["status"]
        judgment = None
        if status == "pending":
            if sample_id not in judged_by_id:
                raise ValueError(f"pending sample id {sample_id} missing from Opus packets")
            pkt_batch, item = judged_by_id[sample_id]
            if pkt_batch != entry["batch"]:
                raise ValueError(f"batch mismatch for id {sample_id}: {pkt_batch} != {entry['batch']}")
            judgment = {"checks": dict(item["checks"]), "reason": item.get("reason", "")}
        else:
            if sample_id in judged_by_id:
                raise ValueError(f"non-pending sample id {sample_id} unexpectedly judged")

        row = {
            "id": sample_id,
            "batch": entry["batch"],
            "category": entry["category"],
            "case": entry["case"],
            "cohort": "orig8" if entry["case"] in ORIG_8_SET else "holdout8",
            "kind": sample["kind"],
            "identity": entry["identity"],
            "track": entry["track"],
            "sample": entry["sample"],
            "status": status,
            "issues": list(sample.get("issues", ())),
            "ttft_ms": sample.get("ttft_ms"),
            "cost_cny": sample.get("cost_cny"),
            "user_ja": sample.get("user_ja"),
            "speech": sample.get("speech", ""),
            "board": sample.get("board", ""),
            "judgment": judgment or {},
        }
        reason = judgment["reason"] if judgment else ""
        row["uncertain"] = UNCERTAIN_MARKER in reason
        row["persona_pass"] = _persona_outcome(row)
        row["joint_board_pass"] = joint_pass(row) if row["kind"] != "chat" else None
        joined.append(row)

    if len(judged_by_id) != sum(r["status"] == "pending" for r in joined):
        raise ValueError("extra judged rows not present in review-key.json")
    return joined


def classify_persona_tier(persona_by_identity: dict[str, dict]) -> dict:
    """Apply locked Rule 1 (补充锁死第 1 条): 稳过 / 灰区 / 明确不过."""
    self_fail = persona_by_identity["self"]["count"]
    self_eval = persona_by_identity["self"]["total"]
    okabe_fail = persona_by_identity["okabe"]["count"]
    okabe_eval = persona_by_identity["okabe"]["total"]
    total_fail = self_fail + okabe_fail
    total_eval = self_eval + okabe_eval
    # Exact integer test for > 20%: 5 * total_fail > total_eval (avoids float drift).
    over_20pct = (5 * total_fail > total_eval) if total_eval else True
    if self_fail <= 3 and okabe_fail <= 3:
        tier = "稳过"
    elif over_20pct or self_fail >= 5 or okabe_fail >= 5:
        tier = "明确不过"
    else:
        tier = "灰区"
    return {
        "tier": tier,
        "self_fail": self_fail,
        "self_evaluated": self_eval,
        "okabe_fail": okabe_fail,
        "okabe_evaluated": okabe_eval,
        "combined_fail": total_fail,
        "combined_evaluated": total_eval,
        "combined_rate": total_fail / total_eval if total_eval else None,
    }


def paired_persona_table(rows: list[dict], *, cohort_filter: str | None = None) -> dict:
    """Compute common (case, identity) persona pairing matrix (Rule 3)."""
    by_pair: dict[tuple[str, str], dict[str, bool | None]] = {}
    for row in rows:
        if cohort_filter and row["cohort"] != cohort_filter:
            continue
        pair = (row["case"], row["identity"])
        by_pair.setdefault(pair, {})[row["track"]] = row["persona_pass"]

    counts = Counter()
    pair_details = []
    excluded = []
    for pair in sorted(by_pair):
        outcomes = by_pair[pair]
        a_ok = outcomes.get("routed")
        b_ok = outcomes.get("single")
        if a_ok is None or b_ok is None:
            excluded.append({"case": pair[0], "identity": pair[1], "routed": a_ok, "single": b_ok})
            continue
        if a_ok and b_ok:
            bucket = "both_pass"
        elif a_ok and not b_ok:
            bucket = "a_pass_b_fail"
        elif not a_ok and b_ok:
            bucket = "b_pass_a_fail"
        else:
            bucket = "both_fail"
        counts[bucket] += 1
        pair_details.append({"case": pair[0], "identity": pair[1], "routed": a_ok, "single": b_ok, "outcome": bucket})

    total = sum(counts.values())
    a_net_wins = counts["a_pass_b_fail"] - counts["b_pass_a_fail"]
    return {
        "total_common_pairs": total,
        "a_pass_b_fail": counts["a_pass_b_fail"],
        "b_pass_a_fail": counts["b_pass_a_fail"],
        "both_pass": counts["both_pass"],
        "both_fail": counts["both_fail"],
        "a_net_wins": a_net_wins,
        "excluded_pairs": excluded,
        "pairs": pair_details,
    }


def cohort_breakdown(rows: list[dict]) -> dict:
    """Compute track_metrics + persona tier per cohort (orig8 / holdout8 / total)."""
    cohorts = {
        "orig8": [r for r in rows if r["cohort"] == "orig8"],
        "holdout8": [r for r in rows if r["cohort"] == "holdout8"],
        "total": list(rows),
    }
    out = {}
    for cname, subset in cohorts.items():
        per_track = {}
        for track in AB_TRACKS:
            t_rows = [r for r in subset if r["track"] == track]
            tm = track_metrics(t_rows)
            # Chat vs board persona diagnostic split (Rule 7)
            diag = {}
            for kind_group, pred in (("chat", lambda r: r["kind"] == "chat"), ("board", lambda r: r["kind"] != "chat")):
                diag[kind_group] = {}
                for ident in IDENTITIES:
                    sel = [r for r in t_rows if pred(r) and r["identity"] == ident]
                    eval_rows = [r for r in sel if r["persona_pass"] is not None]
                    fails = sum(not r["persona_pass"] for r in eval_rows)
                    diag[kind_group][ident] = ratio(fails, len(eval_rows))
            per_track[track] = {
                "metrics": tm,
                "persona_tier": classify_persona_tier(tm["persona_by_identity"]) if cname == "total" else None,
                "persona_by_kind_diagnostic": diag,
            }
        out[cname] = {
            "tracks": per_track,
            "paired_persona": paired_persona_table(subset),
        }
    return out


def evaluate_locked_rules(rows: list[dict]) -> dict:
    """Evaluate locked rules 1–5 on ``rows`` and return branch + final decision."""
    breakdown = cohort_breakdown(rows)
    total = breakdown["total"]
    holdout = breakdown["holdout8"]
    a_tier = total["tracks"]["routed"]["persona_tier"]["tier"]
    b_tier = total["tracks"]["single"]["persona_tier"]["tier"]
    pairs = total["paired_persona"]
    a_net_wins = pairs["a_net_wins"]
    a_jb = total["tracks"]["routed"]["metrics"]["joint_board"]
    b_jb = total["tracks"]["single"]["metrics"]["joint_board"]

    # Rule 2: initial branch from 3-tier classification
    candidate = None
    via_rule3 = False
    if a_tier == "稳过" and b_tier == "明确不过":
        branch = "rule2_one_clear_pass_one_clear_fail"
        candidate = "routed"
        conclusion = "选 A（routed）：A 稳过、B 明确不过"
    elif b_tier == "稳过" and a_tier == "明确不过":
        branch = "rule2_one_clear_pass_one_clear_fail"
        candidate = "single"
        conclusion = "选 B（single）：B 稳过、A 明确不过"
    elif a_tier == "稳过" and b_tier == "稳过":
        branch = "rule2_both_clear_pass"
        via_rule3 = True
        if a_net_wins >= 3:
            candidate = "routed"
            conclusion = f"两路稳过，按第 3 条 30 组配对 A 净胜 {a_net_wins}（≥3）→ 选 A（routed）"
        else:
            candidate = "single"
            conclusion = f"两路稳过，按第 3 条 30 组配对 A 净胜 {a_net_wins}（<3）→ 选 B（single）"
    elif a_tier == "明确不过" and b_tier == "明确不过":
        branch = "rule2_both_clear_fail"
        conclusion = "两路均明确不过 → 原规则 3（选路待定：不在 DeepSeek 上再调第三轮，转比模型 Meta / GOAT）"
    else:
        branch = "rule2_grey_zone"
        conclusion = f"含灰区（A={a_tier}，B={b_tier}）→ 不自动定，列配对净胜和归因交 U 拍板"

    guardrails_triggered: list[str] = []
    final_selected = candidate

    # Rule 4: board 3D joint guardrails (denom 20)
    if final_selected is not None:
        cand_jb = a_jb if final_selected == "routed" else b_jb
        if cand_jb["count"] < 14:
            guardrails_triggered.append(
                f"rule4a_board_below_70pct:{final_selected}={cand_jb['count']}/{cand_jb['total']}"
            )
            final_selected = None
            branch = f"{branch}__paused_rule4a"
            conclusion = f"候选 {candidate} 图纸三维联合 {cand_jb['count']}/{cand_jb['total']} < 70%（14/20）→ 暂停自动定，交 U 拍板"
        elif via_rule3 and final_selected == "single" and (a_jb["count"] - b_jb["count"] >= 3) and a_net_wins >= 0:
            guardrails_triggered.append(
                f"rule4b_a_board_lead_ge_15pp:A={a_jb['count']}/20,B={b_jb['count']}/20,a_net={a_net_wins}"
            )
            final_selected = None
            branch = f"{branch}__paused_rule4b"
            conclusion = "第 3 条默认 B，但 A 图纸三维联合领先 ≥15pp 且配对净胜 ≥0 → 暂停自动定，交 U 拍板"

    # Rule 5: holdout reversal guardrail
    if final_selected is not None:
        other = "single" if final_selected == "routed" else "routed"
        cand_h = sum(holdout["tracks"][final_selected]["metrics"]["persona_by_identity"][i]["count"] for i in IDENTITIES)
        other_h = sum(holdout["tracks"][other]["metrics"]["persona_by_identity"][i]["count"] for i in IDENTITIES)
        if cand_h >= other_h + 2 or (cand_h >= 4 and other_h < 4):
            guardrails_triggered.append(
                f"rule5_holdout_reversal:{final_selected}_holdout_fail={cand_h},{other}_holdout_fail={other_h}"
            )
            final_selected = None
            branch = f"{branch}__paused_rule5"
            conclusion = f"原题和保留题结论相反（保留题 {final_selected} 不过 {cand_h} vs {other} 不过 {other_h}）→ 暂停自动定，交 U 拍板"

    return {
        "tiers": {"routed": a_tier, "single": b_tier},
        "branch": branch,
        "selected": final_selected,
        "guardrails_triggered": guardrails_triggered,
        "conclusion": conclusion,
        "breakdown": breakdown,
    }


def _clone_and_flip(rows: list[dict], flip_ids: set[int], *, flip_all_checks: bool = False) -> list[dict]:
    cloned = []
    for row in rows:
        copy = {**row}
        if row["id"] in flip_ids and row.get("judgment", {}).get("checks"):
            checks = dict(row["judgment"]["checks"])
            checks["persona"] = not checks["persona"]
            if flip_all_checks:
                reason = row["judgment"].get("reason", "")
                if "图纸" in reason and "存疑" in reason:
                    checks["appropriate_board"] = not checks["appropriate_board"]
            copy["judgment"] = {**row["judgment"], "checks": checks}
            copy["persona_pass"] = _persona_outcome(copy)
            copy["joint_board_pass"] = joint_pass(copy) if copy["kind"] != "chat" else None
        cloned.append(copy)
    return cloned


def uncertain_sensitivity(rows: list[dict], baseline_eval: dict) -> dict:
    """Apply locked Rule 6: test flipping all uncertain rows and directional extremes."""
    uncertain_rows = [r for r in rows if r["uncertain"]]
    all_ids = {r["id"] for r in uncertain_rows}
    fail_ids = {r["id"] for r in uncertain_rows if r["persona_pass"] is False}
    pass_ids = {r["id"] for r in uncertain_rows if r["persona_pass"] is True}

    scenarios = {
        "flip_all_uncertain_persona": evaluate_locked_rules(_clone_and_flip(rows, all_ids)),
        "flip_all_uncertain_persona_and_board": evaluate_locked_rules(
            _clone_and_flip(rows, all_ids, flip_all_checks=True)
        ),
        "flip_only_uncertain_fails_to_pass": evaluate_locked_rules(_clone_and_flip(rows, fail_ids)),
        "flip_only_uncertain_passes_to_fail": evaluate_locked_rules(_clone_and_flip(rows, pass_ids)),
    }
    base_branch = baseline_eval["branch"]
    summary = {}
    for name, res in scenarios.items():
        summary[name] = {
            "branch": res["branch"],
            "selected": res["selected"],
            "tiers": res["tiers"],
            "a_combined_fail": res["breakdown"]["total"]["tracks"]["routed"]["persona_tier"]["combined_fail"],
            "b_combined_fail": res["breakdown"]["total"]["tracks"]["single"]["persona_tier"]["combined_fail"],
            "changes_branch": res["branch"] != base_branch,
        }
    return {
        "uncertain_count": len(uncertain_rows),
        "uncertain_ids": sorted(all_ids),
        "uncertain_rows": [
            {
                "id": r["id"],
                "case": r["case"],
                "cohort": r["cohort"],
                "identity": r["identity"],
                "track": r["track"],
                "checks": r["judgment"].get("checks"),
                "persona_pass": r["persona_pass"],
                "reason": r["judgment"].get("reason", ""),
            }
            for r in uncertain_rows
        ],
        "scenarios": summary,
        "any_scenario_changes_branch": any(s["changes_branch"] for s in summary.values()),
    }


def score_meta_subset(
    meta_run_dir: Path,
    evidence_meta_dir: Path,
    packets_by_header: dict[str, dict],
) -> dict:
    """Apply locked Rule 8: Meta round-3 Opus scores on the exact same 8 original cases."""
    review_key_path = meta_run_dir / "review-key.json"
    samples_path = meta_run_dir / "samples.jsonl"
    if not review_key_path.is_file() or not samples_path.is_file():
        return {"available": False, "reason": "meta review-key.json or samples.jsonl not found locally"}

    # Verify exported evidence packs match local review packs byte-for-byte.
    hash_checks = {}
    for idx in range(1, 5):
        local_pack = meta_run_dir / "review" / f"dual-0{idx}.json"
        ev_pack = evidence_meta_dir / f"dual-0{idx}-r3.json"
        if not local_pack.is_file() or not ev_pack.is_file():
            return {"available": False, "reason": f"missing dual-0{idx} pack for hash verification"}
        h_loc = sha256_file(local_pack)
        h_ev = sha256_file(ev_pack)
        if h_loc != h_ev:
            return {"available": False, "reason": f"hash mismatch on dual-0{idx}: {h_loc} != {h_ev}"}
        hash_checks[f"dual-0{idx}-r3.json"] = h_ev

    review_key = json.loads(review_key_path.read_text(encoding="utf-8"))
    samples = _load_jsonl(samples_path)
    sample_index = _index_samples(samples)

    judged_by_id: dict[int, dict] = {}
    for header, payload in packets_by_header.items():
        if not header.startswith("evidence/530-meta/"):
            continue
        for item in payload["rows"]:
            judged_by_id[item["id"]] = item

    dual_rows = []
    for entry in review_key:
        if entry.get("category") != "dual":
            continue
        key = (entry["category"], entry["case"], entry["identity"], entry["track"], entry["sample"], entry["status"])
        sample = sample_index[key]
        item = judged_by_id.get(entry["id"])
        row = {
            "id": entry["id"],
            "case": entry["case"],
            "kind": sample["kind"],
            "identity": entry["identity"],
            "status": entry["status"],
            "issues": list(sample.get("issues", ())),
            "judgment": {"checks": dict(item["checks"]), "reason": item.get("reason", "")} if item else {},
        }
        dual_rows.append(row)

    orig8_rows = [r for r in dual_rows if r["case"] in ORIG_8_SET]
    orig8_metrics = track_metrics(orig8_rows)
    full24_metrics = track_metrics(dual_rows)

    def _compact(tm: dict) -> dict:
        p = tm["persona_by_identity"]
        comb_fail = p["self"]["count"] + p["okabe"]["count"]
        comb_eval = p["self"]["total"] + p["okabe"]["total"]
        return {
            "self": p["self"],
            "okabe": p["okabe"],
            "combined": ratio(comb_fail, comb_eval),
            "joint_board": tm["joint_board"],
            "protocol": tm["protocol"],
            "unexpected_board": tm["unexpected_board"],
            "missing_board": tm["missing_board"],
        }

    return {
        "available": True,
        "label": "知模型名、长包的非盲参照（Meta 第 3 轮，B 单流做法，3 次重复）",
        "meta_review_key_sha256": sha256_file(review_key_path),
        "pack_hashes_verified": hash_checks,
        "orig8_subset": _compact(orig8_metrics),
        "full24_reference": _compact(full24_metrics),
    }


def sanitize_rows_64(rows: list[dict]) -> list[dict]:
    """Export de-identified 64-row detail table without local paths/secrets."""
    return [
        {
            "id": r["id"],
            "batch": r["batch"],
            "case": r["case"],
            "cohort": r["cohort"],
            "kind": r["kind"],
            "identity": r["identity"],
            "track": r["track"],
            "status": r["status"],
            "issues": r["issues"],
            "checks": r["judgment"].get("checks") or None,
            "persona_pass": r["persona_pass"],
            "joint_board_pass": r["joint_board_pass"],
            "uncertain": r["uncertain"],
        }
        for r in rows
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-key", type=Path, required=True)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--judging-md", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--meta-run-dir", type=Path)
    parser.add_argument("--evidence-meta-dir", type=Path)
    args = parser.parse_args(argv)

    review_key = json.loads(args.review_key.read_text(encoding="utf-8"))
    samples = _load_jsonl(args.samples)
    packets = parse_judging_markdown(args.judging_md)
    rows = join_ab_rows(review_key, samples, packets)
    locked = evaluate_locked_rules(rows)
    sensitivity = uncertain_sensitivity(rows, locked)

    meta_result = {"available": False, "reason": "not requested"}
    if args.meta_run_dir and args.evidence_meta_dir:
        meta_result = score_meta_subset(args.meta_run_dir, args.evidence_meta_dir, packets)

    summary = {
        "review_key_sha256": sha256_file(args.review_key),
        "total_rows": len(rows),
        "judged_rows": sum(r["status"] == "pending" for r in rows),
        "machine_fail_rows": [
            {"id": r["id"], "case": r["case"], "identity": r["identity"], "track": r["track"], "issues": r["issues"]}
            for r in rows if r["status"] != "pending"
        ],
        "locked_decision": {
            "tiers": locked["tiers"],
            "branch": locked["branch"],
            "selected": locked["selected"],
            "guardrails_triggered": locked["guardrails_triggered"],
            "conclusion": locked["conclusion"],
        },
        "cohorts": locked["breakdown"],
        "uncertain_sensitivity": sensitivity,
        "meta_reference": meta_result,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "rows-64.json").write_text(
        json.dumps(sanitize_rows_64(rows), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (args.out_dir / "scoring-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps(summary["locked_decision"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
