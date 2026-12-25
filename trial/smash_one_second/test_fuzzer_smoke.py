"""Fast self-tests for the smash-one-second fuzzer harness, fake providers, and shrinker."""

from __future__ import annotations

from pathlib import Path

from trial.smash_one_second.actions import ALL_ACTIONS, ActionSpec, SequenceSpec, generate_sequence
from trial.smash_one_second.fuzzer import _filter_result, main as fuzzer_main
from trial.smash_one_second.harness import (
    DEFAULT_KNOWN_DEFECTS,
    InvariantViolation,
    RunResult,
    matches_known_defect,
    run_sequence,
)
from trial.smash_one_second.providers import FAULT_MODES, FaultProfile
from trial.smash_one_second.shrinker import load_repro, save_repro, shrink_sequence


def test_trial_which_stays_live():
    which_path = Path(__file__).resolve().parents[1] / "which"
    assert which_path.read_text(encoding="utf-8").strip() == "live"


def test_seeded_generator_is_deterministic_and_covers_alphabet():
    seq_a = generate_sequence(42, steps=40, fault_rate=0.8)
    seq_b = generate_sequence(42, steps=40, fault_rate=0.8)
    assert seq_a == seq_b
    seen_ops = {action.op for seed in range(1, 45) for action in generate_sequence(seed, steps=24).actions}
    for expected_op in (
        "takeover_ws",
        "prestart_burst",
        "mid_turn_truncate",
        "interrupt_translation_tts",
        "draft_switch_race",
        "takeover_chain",
        "search_attach_regen_reopen",
        "cut_in_reply",
        "cut_in_rapid_chain",
        "cut_in_race",
        "late_subtitle_race",
    ):
        assert expected_op in ALL_ACTIONS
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


def test_harness_smoke_round2_takeover_and_mid_phase_races():
    actions = (
        ActionSpec(
            "takeover_ws",
            {"mid_phase": "search", "send_after": True, "reauth_mode": "history"},
            FaultProfile(model="ok", search="slow", use_search=True, translation="error", tts="error"),
        ),
        ActionSpec(
            "stop",
            {"kind": "turn.cancel", "mid_phase": "translation"},
            FaultProfile(model="ok", translation="stall", tts="reorder", use_search=True),
        ),
        ActionSpec(
            "regenerate",
            {"while_speaking": True, "interrupt_with": "none"},
            FaultProfile(model="ok", tts="slow"),
        ),
        ActionSpec(
            "attachments",
            {"kind": "text", "close_and_reopen_after": "after_send"},
            FaultProfile(model="ok", translation="error", tts="error", use_search=True),
        ),
        ActionSpec(
            "close_and_reopen",
            {"mid_stream": False, "with_search_faults": True},
            FaultProfile(model="ok", translation="error", tts="error", search="ok", use_search=True),
        ),
        ActionSpec(
            "switch_identity",
            {"target_identity": "self", "send_after": True, "mid_stream": True, "mid_phase": "tts"},
            FaultProfile(model="ok", tts="slow"),
        ),
    )
    result = run_sequence(SequenceSpec(seed=9002, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_harness_smoke_round3_prestart_truncate_and_translation_tts_chaos():
    actions = (
        ActionSpec(
            "prestart_burst",
            {"mode": "distinct_send_ids", "burst": 2, "cancel_kind": "turn.cancel"},
            FaultProfile(model="reorder", translation="reorder", tts="error"),
        ),
        ActionSpec(
            "prestart_burst",
            {"mode": "same_send_id_explicit", "burst": 3, "cancel_kind": "none"},
            FaultProfile(model="ok", translation="ok", tts="ok"),
        ),
        ActionSpec(
            "prestart_burst",
            {"mode": "regen_cancel_race", "cancel_kind": "voice.stop", "follow_up_send": True},
            FaultProfile(model="slow", translation="error", tts="stall"),
        ),
        ActionSpec(
            "mid_turn_truncate",
            {"phase": "mid_stream", "mutation": "truncate_partial", "mid_phase": "model"},
            FaultProfile(model="slow", translation="reorder", tts="ok"),
        ),
        ActionSpec(
            "mid_turn_truncate",
            {"phase": "mid_regenerate", "mutation": "truncate_all", "mid_phase": "tts"},
            FaultProfile(model="ok", translation="error", tts="stall"),
        ),
        ActionSpec(
            "resend_same_send_id",
            {"timing": "after_reopen", "explicit_conv": True},
            FaultProfile(model="ok", translation="reorder", tts="error", use_search=True),
        ),
        ActionSpec(
            "resend_same_send_id",
            {"timing": "after_reopen_mid_stream", "explicit_conv": True},
            FaultProfile(model="slow", translation="error", tts="stall"),
        ),
        ActionSpec(
            "interrupt_translation_tts",
            {"interrupter": "switch_worldline", "target_worldline": "beta", "reauth_mode": "history", "send_after": True},
            FaultProfile(model="reorder", translation="reorder", tts="stall", use_search=True),
        ),
        ActionSpec(
            "interrupt_translation_tts",
            {"interrupter": "takeover_ws", "reauth_mode": "history", "send_after": True},
            FaultProfile(model="ok", translation="error", tts="reorder"),
        ),
    )
    result = run_sequence(SequenceSpec(seed=9003, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_harness_smoke_round4_draft_race_takeover_chain_and_search_attach_regen():
    actions = (
        ActionSpec(
            "draft_switch_race",
            {
                "draft_worldline": "steins_gate",
                "draft_identity": "okabe",
                "racer": "switch_worldline",
                "timing": "pre_start",
                "send_after": True,
            },
            FaultProfile(model="slow", translation="reorder", tts="error"),
        ),
        ActionSpec(
            "draft_switch_race",
            {
                "draft_worldline": "beta",
                "draft_identity": "self",
                "racer": "switch_identity",
                "timing": "mid_stream",
                "send_after": True,
            },
            FaultProfile(model="ok", tts="stall"),
        ),
        ActionSpec(
            "draft_switch_race",
            {
                "draft_worldline": "steins_gate",
                "draft_identity": "okabe",
                "racer": "disconnect_reconnect",
                "timing": "pre_start",
                "send_after": True,
            },
            FaultProfile(model="reorder", translation="error", tts="reorder"),
        ),
        ActionSpec(
            "takeover_chain",
            {"mid_phase_a": "search", "mid_phase_b": "tts", "reauth_mode": "history", "send_after": True},
            FaultProfile(model="ok", search="slow", use_search=True, translation="error", tts="error"),
        ),
        ActionSpec(
            "search_attach_regen_reopen",
            {"kind": "text", "stop_kind": "turn.cancel", "regen_phase": "model", "reopen_sourced_followup": True},
            FaultProfile(model="reorder", translation="error", tts="error", search="ok", use_search=True),
        ),
        ActionSpec(
            "search_attach_regen_reopen",
            {"kind": "image", "stop_kind": "voice.stop", "regen_phase": "tts", "reopen_sourced_followup": True},
            FaultProfile(model="ok", translation="reorder", tts="error", search="ok", use_search=True),
        ),
    )
    result = run_sequence(SequenceSpec(seed=9004, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_harness_smoke_round5_cut_in_actions_and_races():
    actions = (
        ActionSpec(
            "cut_in_reply",
            {
                "wait_stage": "seg_1",
                "said": 1,
                "heard": 0,
                "explicit_conv": True,
                "with_send_id": True,
                "via_cancel": False,
                "probe_bad_cut": True,
                "follow_up_send": True,
            },
            FaultProfile(model="slow", translation="reorder", tts="error", sentences=3),
        ),
        ActionSpec(
            "cut_in_reply",
            {
                "wait_stage": "completed",
                "said": 1,
                "heard": 0,
                "explicit_conv": False,
                "with_send_id": True,
                "via_cancel": False,
                "follow_up_send": True,
            },
            FaultProfile(model="ok", translation="ok", tts="ok", sentences=2),
        ),
        ActionSpec(
            "cut_in_reply",
            {
                "wait_stage": "pre_segment",
                "said": 0,
                "heard": None,
                "explicit_conv": True,
                "with_send_id": True,
                "via_cancel": True,
                "follow_up_send": True,
            },
            FaultProfile(model="stall", translation="error", tts="stall", sentences=2),
        ),
        ActionSpec(
            "cut_in_rapid_chain",
            {
                "chain_len": 3,
                "explicit_conv": True,
                "with_send_id": True,
                "said_first": 1,
                "said_second": 0,
                "follow_up_send": True,
            },
            FaultProfile(model="slow", translation="reorder", tts="stall", sentences=3),
        ),
        ActionSpec(
            "cut_in_race",
            {
                "racer": "stop",
                "said": 1,
                "explicit_conv": True,
                "with_send_id": True,
            },
            FaultProfile(model="slow", translation="error", tts="reorder", sentences=2),
        ),
        ActionSpec(
            "cut_in_race",
            {
                "racer": "takeover_ws",
                "said": 1,
                "explicit_conv": True,
                "with_send_id": True,
                "reauth_mode": "history",
            },
            FaultProfile(model="slow", translation="reorder", tts="stall", sentences=2),
        ),
        ActionSpec(
            "cut_in_race",
            {
                "racer": "close_and_reopen",
                "said": 0,
                "explicit_conv": True,
                "with_send_id": True,
            },
            FaultProfile(model="slow", translation="ok", tts="ok", sentences=2),
        ),
    )
    result = run_sequence(SequenceSpec(seed=9005, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_harness_smoke_round6_late_subtitle_races():
    actions = (
        ActionSpec(
            "late_subtitle_race",
            {"racer": "settle_and_reopen", "wait_until": "turn.completed"},
            FaultProfile(model="ok", translation="slow", tts="ok", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {
                "racer": "cut_in_reply",
                "wait_until": "segment.ready",
                "said": 1,
                "heard": 0,
                "explicit_conv": True,
                "with_send_id": True,
            },
            FaultProfile(model="slow", translation="slow", tts="ok", sentences=3, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "cut_in_cancel", "wait_until": "turn.completed", "said": 1, "heard": 0},
            FaultProfile(model="ok", translation="stall", tts="ok", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "stop", "wait_until": "segment.ready"},
            FaultProfile(model="ok", translation="stall", tts="reorder", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "delete_speaking_turn", "wait_until": "turn.completed"},
            FaultProfile(model="ok", translation="slow", tts="ok", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "takeover_ws", "wait_until": "turn.completed", "reauth_mode": "history"},
            FaultProfile(model="ok", translation="slow", tts="ok", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "close_and_reopen", "wait_until": "turn.completed"},
            FaultProfile(model="ok", translation="stall", tts="error", sentences=2, late_translation=True),
        ),
        ActionSpec(
            "late_subtitle_race",
            {"racer": "settle_and_reopen", "wait_until": "turn.completed"},
            FaultProfile(model="ok", translation="error", tts="ok", sentences=2, late_translation=False),
        ),
    )
    result = run_sequence(SequenceSpec(seed=9006, actions=actions))
    assert result.passed, f"Unexpected violations: {result.violations}"
    assert result.frames_seen > 0


def test_known_defect_filter_is_exact_and_replay_stays_failing():
    known_v = InvariantViolation(
        "INV1_DUPLICATE_USER_MESSAGE",
        "User token TOK-S60-001 stored 2 times",
        {"token": "TOK-S60-001", "explicit_conv": False, "send_id": "sid-60-001"},
    )
    novel_explicit_v = InvariantViolation(
        "INV1_DUPLICATE_USER_MESSAGE",
        "User token TOK-S99-001 stored 2 times",
        {"token": "TOK-S99-001", "explicit_conv": True, "send_id": "sid-99-001"},
    )
    ignored = set(DEFAULT_KNOWN_DEFECTS)
    assert matches_known_defect(known_v, ignored)
    assert not matches_known_defect(novel_explicit_v, ignored)

    mixed = RunResult(seed=99, passed=False, violations=[known_v, novel_explicit_v])
    filtered, known_count = _filter_result(mixed, ignored)
    assert known_count == 1
    assert not filtered.passed
    assert filtered.violations == [novel_explicit_v]

    repro = Path(__file__).resolve().parent / "repros" / "inv1_duplicate_user_message_seed60.json"
    assert fuzzer_main(["--replay", str(repro)]) == 1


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
