"""Fast self-tests for the smash-one-second fuzzer harness, fake providers, and shrinker."""

from __future__ import annotations

from pathlib import Path

from trial.smash_one_second.actions import ALL_ACTIONS, ActionSpec, SequenceSpec, generate_sequence
from trial.smash_one_second.harness import InvariantViolation, RunResult, run_sequence
from trial.smash_one_second.providers import FAULT_MODES, FaultProfile
from trial.smash_one_second.shrinker import load_repro, save_repro, shrink_sequence


def test_trial_which_stays_live():
    which_path = Path(__file__).resolve().parents[1] / "which"
    assert which_path.read_text(encoding="utf-8").strip() == "live"


def test_seeded_generator_is_deterministic_and_covers_alphabet():
    seq_a = generate_sequence(42, steps=40)
    seq_b = generate_sequence(42, steps=40)
    assert seq_a == seq_b
    seen_ops = {action.op for seed in range(1, 20) for action in generate_sequence(seed, steps=15).actions}
    assert set(ALL_ACTIONS).issubset(seen_ops)


def test_harness_smoke_all_fault_modes_and_core_actions():
    actions = (
        ActionSpec("send", {"explicit_conv": True, "wait_settle": True}, FaultProfile(model="ok", use_search=True)),
        ActionSpec("send", {"explicit_conv": True, "wait_settle": True}, FaultProfile(model="reorder", translation="reorder", tts="reorder")),
        ActionSpec("send", {"explicit_conv": True, "wait_settle": True}, FaultProfile(model="error", translation="error", tts="error")),
        ActionSpec("stop", {"kind": "turn.cancel"}, FaultProfile(model="stall")),
        ActionSpec("switch_worldline", {"target_worldline": "beta", "mode": "history", "mid_stream": False}),
        ActionSpec("switch_identity", {"target_identity": "self", "send_after": True}),
        ActionSpec("attachments", {"kind": "text"}),
        ActionSpec("close_and_reopen", {"mid_stream": False}),
    )
    result = run_sequence(SequenceSpec(seed=9001, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_shrinker_reduces_sequence_and_simplifies_faults(tmp_path: Path):
    def synthetic_runner(spec: SequenceSpec) -> RunResult:
        # Fails only if there is a 'stop' followed later by 'regenerate' with model='slow'
        saw_stop = False
        for act in spec.actions:
            if act.op == "stop":
                saw_stop = True
            elif saw_stop and act.op == "regenerate" and act.faults.model == "slow":
                return RunResult(
                    seed=spec.seed,
                    passed=False,
                    violations=[InvariantViolation("SYNTHETIC_BUG", "stop before slow regenerate")],
                )
        return RunResult(seed=spec.seed, passed=True)

    noisy = SequenceSpec(
        seed=7,
        actions=(
            ActionSpec("send", {}, FaultProfile(tts="error")),
            ActionSpec("stop", {}, FaultProfile(model="stall", tts="error")),
            ActionSpec("rapid_send", {"burst": 2}, FaultProfile(translation="reorder")),
            ActionSpec("switch_conversation", {}),
            ActionSpec("regenerate", {}, FaultProfile(model="slow", translation="error", tts="reorder")),
            ActionSpec("attachments", {"kind": "image"}),
        ),
    )
    initial = synthetic_runner(noisy)
    assert not initial.passed

    minimal, min_res = shrink_sequence(noisy, initial, runner=synthetic_runner)
    assert not min_res.passed
    assert [a.op for a in minimal.actions] == ["stop", "regenerate"]
    assert minimal.actions[0].faults == FaultProfile()
    assert minimal.actions[1].faults == FaultProfile(model="slow")

    saved = save_repro(minimal, min_res, tmp_path)
    loaded = load_repro(saved)
    assert loaded == minimal
    assert FAULT_MODES == ("ok", "slow", "error", "stall", "reorder")
