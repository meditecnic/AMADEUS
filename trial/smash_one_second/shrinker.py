"""Automatic sequence shrinker (delta-debugging + fault simplification) for smash-one-second."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from trial.smash_one_second.actions import ActionSpec, SequenceSpec
from trial.smash_one_second.harness import RunResult, run_sequence
from trial.smash_one_second.providers import FaultProfile


def _still_fails(
    candidate: SequenceSpec,
    target_invariant: str,
    runner: Callable[[SequenceSpec], RunResult],
) -> RunResult | None:
    res = runner(candidate)
    if not res.passed and any(v.invariant == target_invariant for v in res.violations):
        return res
    return None


def shrink_sequence(
    spec: SequenceSpec,
    initial_result: RunResult,
    *,
    runner: Callable[[SequenceSpec], RunResult] = run_sequence,
) -> tuple[SequenceSpec, RunResult]:
    """Shrink a failing SequenceSpec to a minimal repro preserving the same invariant failure."""
    target = initial_result.primary_key()
    if target is None or len(spec.actions) <= 1:
        return spec, initial_result

    best_spec = spec
    best_res = initial_result

    # Phase 1: Delta-debugging (ddmin) chunk removal
    actions = list(best_spec.actions)
    n = 2
    while len(actions) >= 2:
        chunk_size = max(1, len(actions) // n)
        reduced = False
        for start in range(0, len(actions), chunk_size):
            subset = actions[:start] + actions[start + chunk_size :]
            if not subset:
                continue
            cand = SequenceSpec(seed=best_spec.seed, actions=tuple(subset))
            res = _still_fails(cand, target, runner)
            if res is not None:
                actions = subset
                best_spec = cand
                best_res = res
                n = max(n - 1, 2)
                reduced = True
                break
        if not reduced:
            if n >= len(actions):
                break
            n = min(len(actions), n * 2)

    # Phase 2: Greedy single-action removal pass until fixed point
    changed = True
    while changed and len(best_spec.actions) > 1:
        changed = False
        for idx in range(len(best_spec.actions)):
            subset = best_spec.actions[:idx] + best_spec.actions[idx + 1 :]
            cand = SequenceSpec(seed=best_spec.seed, actions=subset)
            res = _still_fails(cand, target, runner)
            if res is not None:
                best_spec = cand
                best_res = res
                changed = True
                break

    # Phase 3: Simplify non-ok fault profiles to ok where failure persists
    simplified_actions = list(best_spec.actions)
    for idx, action in enumerate(simplified_actions):
        f = action.faults
        for field_name, default_val in (
            ("model", "ok"),
            ("translation", "ok"),
            ("tts", "ok"),
            ("search", "ok"),
            ("use_search", False),
            ("error_mid_stream", False),
        ):
            if getattr(f, field_name) == default_val:
                continue
            simpler_faults = replace(f, **{field_name: default_val})
            trial_actions = list(simplified_actions)
            trial_actions[idx] = ActionSpec(op=action.op, params=action.params, faults=simpler_faults)
            cand = SequenceSpec(seed=best_spec.seed, actions=tuple(trial_actions))
            res = _still_fails(cand, target, runner)
            if res is not None:
                simplified_actions = trial_actions
                action = trial_actions[idx]
                f = action.faults
                best_spec = cand
                best_res = res

    return best_spec, best_res


def save_repro(
    spec: SequenceSpec,
    result: RunResult,
    repro_dir: Path,
    *,
    name: str | None = None,
) -> Path:
    repro_dir.mkdir(parents=True, exist_ok=True)
    invariant = result.primary_key() or "UNKNOWN"
    filename = name or f"{invariant.lower()}_seed{spec.seed}.json"
    path = repro_dir / filename
    payload: dict[str, Any] = {
        "schema_version": 1,
        "seed": spec.seed,
        "invariant": invariant,
        "violations": [v.to_dict() for v in result.violations],
        "actions": [a.to_dict() for a in spec.actions],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_repro(path: Path) -> SequenceSpec:
    data = json.loads(path.read_text(encoding="utf-8"))
    return SequenceSpec.from_dict(data)
