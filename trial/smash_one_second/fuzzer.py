"""CLI entry point for the smash-one-second turn-pipeline & streaming fuzzer.

Examples:
    python -m trial.smash_one_second --seed 1 --sequences 50 --steps 12
    python -m trial.smash_one_second --replay trial/smash_one_second/repros/example.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from trial.smash_one_second.actions import SequenceSpec, generate_sequence
from trial.smash_one_second.harness import (
    DEFAULT_KNOWN_DEFECTS,
    RunResult,
    matches_known_defect,
    run_sequence,
)
from trial.smash_one_second.shrinker import load_repro, save_repro, shrink_sequence

DEFAULT_REPRO_DIR = Path(__file__).resolve().parent / "repros"


def _filter_result(result: RunResult, ignored: set[str]) -> tuple[RunResult, int]:
    if not ignored or result.passed:
        return result, 0
    novel = [v for v in result.violations if not matches_known_defect(v, ignored)]
    known_count = len(result.violations) - len(novel)
    filtered = RunResult(
        seed=result.seed,
        passed=len(novel) == 0,
        violations=novel,
        trace=result.trace,
        frames_seen=result.frames_seen,
        elapsed_seconds=result.elapsed_seconds,
    )
    return filtered, known_count


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trial.smash_one_second",
        description="AMADEUS smash-one-second turn-pipeline & streaming fuzzer (offline, budget 0).",
    )
    parser.add_argument("--seed", type=int, default=1, help="Base integer seed for deterministic generation.")
    parser.add_argument("--sequences", type=int, default=1, help="Number of sequences to execute (seed, seed+1, ...).")
    parser.add_argument("--steps", type=int, default=12, help="Number of actions per generated sequence.")
    parser.add_argument(
        "--fault-rate",
        type=float,
        default=0.45,
        help="Probability of injecting non-ok provider faults per provider (0.05..0.95).",
    )
    parser.add_argument("--replay", type=Path, default=None, help="Replay a saved repro JSON file.")
    parser.add_argument(
        "--repro-dir",
        type=Path,
        default=DEFAULT_REPRO_DIR,
        help="Directory where minimal failing repro JSONs are written.",
    )
    parser.add_argument(
        "--ignore-known-defects",
        action="store_true",
        help="During sweeps, ignore already-recorded known defect signatures so sweeps keep finding novel bugs.",
    )
    parser.add_argument(
        "--known-defect",
        action="append",
        default=[],
        help="Additional known defect signature or invariant name to ignore during sweeps (repeatable).",
    )
    parser.add_argument("--no-shrink", action="store_true", help="Disable automatic shrinking on failure.")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON summary to stdout.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.replay is not None:
        spec = load_repro(args.replay)
        result = run_sequence(spec)
        summary = {
            "mode": "replay",
            "repro": str(args.replay),
            "seed": spec.seed,
            "steps": len(spec.actions),
            "passed": result.passed,
            "violations": [v.to_dict() for v in result.violations],
            "elapsed_seconds": result.elapsed_seconds,
        }
        if args.json_output:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            status = "PASS" if result.passed else "FAIL"
            print(f"[{status}] replay {args.replay} (seed={spec.seed}, steps={len(spec.actions)}, {result.elapsed_seconds}s)")
            for v in result.violations:
                print(f"  - {v.invariant}: {v.message}")
        return 0 if result.passed else 1

    ignored_known: set[str] = set(args.known_defect or [])
    if args.ignore_known_defects:
        ignored_known.update(DEFAULT_KNOWN_DEFECTS)

    def filtered_runner(candidate: SequenceSpec) -> RunResult:
        raw = run_sequence(candidate)
        filtered, _ = _filter_result(raw, ignored_known)
        return filtered

    failures: list[dict[str, object]] = []
    seen_invariants: set[str] = set()
    known_hits = 0
    consecutive_clean = 0
    total = max(1, int(args.sequences))

    for offset in range(total):
        seq_seed = args.seed + offset
        spec = generate_sequence(seq_seed, steps=args.steps, fault_rate=args.fault_rate)
        raw_result = run_sequence(spec)
        result, seq_known = _filter_result(raw_result, ignored_known)
        if seq_known:
            known_hits += 1
        if result.passed:
            consecutive_clean += 1
            if not args.json_output:
                suffix = f" [ignored {seq_known} known]" if seq_known else ""
                print(
                    f"[PASS] seed={seq_seed} steps={len(spec.actions)} "
                    f"frames={result.frames_seen} ({result.elapsed_seconds}s){suffix}"
                )
            continue

        consecutive_clean = 0
        key = result.primary_key() or "UNKNOWN"
        repro_path: Path | None = None
        minimal_spec = spec
        minimal_result = result
        if not args.no_shrink:
            minimal_spec, minimal_result = shrink_sequence(spec, result, runner=filtered_runner)
        if key not in seen_invariants:
            seen_invariants.add(key)
            repro_path = save_repro(minimal_spec, minimal_result, args.repro_dir)

        failure_entry = {
            "seed": seq_seed,
            "invariant": key,
            "original_steps": len(spec.actions),
            "minimal_steps": len(minimal_spec.actions),
            "repro": str(repro_path) if repro_path else None,
            "violations": [v.to_dict() for v in minimal_result.violations],
        }
        failures.append(failure_entry)
        if not args.json_output:
            print(
                f"[FAIL] seed={seq_seed} invariant={key} "
                f"steps={len(spec.actions)}->{len(minimal_spec.actions)}"
                + (f" saved={repro_path}" if repro_path else "")
            )
            for v in minimal_result.violations:
                print(f"  - {v.invariant}: {v.message}")

    summary = {
        "mode": "fuzz",
        "base_seed": args.seed,
        "sequences": total,
        "steps": args.steps,
        "fault_rate": args.fault_rate,
        "ignored_known_defects": sorted(ignored_known),
        "known_defect_hits": known_hits,
        "consecutive_clean": consecutive_clean,
        "passed": len(failures) == 0,
        "failure_count": len(failures),
        "distinct_invariants": sorted(seen_invariants),
        "failures": failures,
    }
    if args.json_output:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"Summary: {total - len(failures)}/{total} passed, "
            f"{len(failures)} failed ({known_hits} known-defect hit(s) filtered), "
            f"{len(seen_invariants)} distinct novel invariant(s), "
            f"consecutive_clean={consecutive_clean}."
        )
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
