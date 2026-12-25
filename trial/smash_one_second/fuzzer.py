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

from trial.smash_one_second.actions import generate_sequence
from trial.smash_one_second.harness import run_sequence
from trial.smash_one_second.shrinker import load_repro, save_repro, shrink_sequence

DEFAULT_REPRO_DIR = Path(__file__).resolve().parent / "repros"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trial.smash_one_second",
        description="AMADEUS smash-one-second turn-pipeline & streaming fuzzer (offline, budget 0).",
    )
    parser.add_argument("--seed", type=int, default=1, help="Base integer seed for deterministic generation.")
    parser.add_argument("--sequences", type=int, default=1, help="Number of sequences to execute (seed, seed+1, ...).")
    parser.add_argument("--steps", type=int, default=12, help="Number of actions per generated sequence.")
    parser.add_argument("--replay", type=Path, default=None, help="Replay a saved repro JSON file.")
    parser.add_argument(
        "--repro-dir",
        type=Path,
        default=DEFAULT_REPRO_DIR,
        help="Directory where minimal failing repro JSONs are written.",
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

    failures: list[dict[str, object]] = []
    seen_invariants: set[str] = set()
    total = max(1, int(args.sequences))

    for offset in range(total):
        seq_seed = args.seed + offset
        spec = generate_sequence(seq_seed, steps=args.steps)
        result = run_sequence(spec)
        if result.passed:
            if not args.json_output:
                print(f"[PASS] seed={seq_seed} steps={len(spec.actions)} frames={result.frames_seen} ({result.elapsed_seconds}s)")
            continue

        key = result.primary_key() or "UNKNOWN"
        repro_path: Path | None = None
        minimal_spec = spec
        minimal_result = result
        if not args.no_shrink:
            minimal_spec, minimal_result = shrink_sequence(spec, result)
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
            f"{len(failures)} failed, {len(seen_invariants)} distinct invariant(s)."
        )
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
