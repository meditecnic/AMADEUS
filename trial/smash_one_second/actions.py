"""Action alphabet and deterministic seeded sequence generator for smash-one-second."""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import Any

from trial.smash_one_second.providers import FAULT_MODES, FaultProfile

ALL_ACTIONS: tuple[str, ...] = (
    "send",
    "rapid_send",
    "prestart_burst",
    "stop",
    "send_while_speaking",
    "regenerate",
    "switch_conversation",
    "switch_worldline",
    "switch_identity",
    "disconnect_reconnect",
    "takeover_ws",
    "resend_same_send_id",
    "delete_speaking_turn",
    "mid_turn_truncate",
    "interrupt_translation_tts",
    "draft_switch_race",
    "takeover_chain",
    "search_attach_regen_reopen",
    "cut_in_reply",
    "cut_in_rapid_chain",
    "cut_in_race",
    "late_subtitle_race",
    "attachments",
    "close_and_reopen",
)

LATE_SUBTITLE_RACERS: tuple[str, ...] = (
    "settle_and_reopen",
    "cut_in_reply",
    "cut_in_cancel",
    "stop",
    "voice_stop",
    "delete_speaking_turn",
    "mid_turn_truncate",
    "regenerate",
    "takeover_ws",
    "switch_conversation",
    "switch_worldline",
    "switch_identity",
    "disconnect_reconnect",
    "close_and_reopen",
)

CUT_IN_RACERS: tuple[str, ...] = (
    "stop",
    "delete_speaking_turn",
    "mid_turn_truncate",
    "regenerate",
    "switch_conversation",
    "switch_worldline",
    "switch_identity",
    "takeover_ws",
    "disconnect_reconnect",
    "close_and_reopen",
)

WORLDLINES: tuple[str, ...] = ("steins_gate", "beta")
IDENTITIES: tuple[str, ...] = ("okabe", "self")
MID_PHASES: tuple[str, ...] = ("model", "search", "translation", "tts")


@dataclass(frozen=True)
class ActionSpec:
    op: str
    params: dict[str, Any] = field(default_factory=dict)
    faults: FaultProfile = field(default_factory=FaultProfile)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "params": dict(self.params),
            "faults": self.faults.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActionSpec:
        return cls(
            op=str(data["op"]),
            params=dict(data.get("params") or {}),
            faults=FaultProfile.from_dict(data.get("faults")),
        )


@dataclass(frozen=True)
class SequenceSpec:
    seed: int
    actions: tuple[ActionSpec, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "actions": [action.to_dict() for action in self.actions],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SequenceSpec:
        return cls(
            seed=int(data["seed"]),
            actions=tuple(ActionSpec.from_dict(item) for item in data["actions"]),
        )


def _pick_faults(rng: random.Random, *, allow_stall: bool = True, fault_rate: float = 0.45) -> FaultProfile:
    ok_prob = max(0.05, min(0.95, 1.0 - fault_rate))

    def pick_one(can_stall: bool) -> str:
        roll = rng.random()
        if roll < ok_prob:
            return "ok"
        choices = [m for m in FAULT_MODES if m != "ok" and (can_stall or m != "stall")]
        return rng.choice(choices)

    model = pick_one(allow_stall)
    return FaultProfile(
        model=model,  # type: ignore[arg-type]
        translation=pick_one(allow_stall),  # type: ignore[arg-type]
        tts=pick_one(allow_stall),  # type: ignore[arg-type]
        search=pick_one(allow_stall),  # type: ignore[arg-type]
        use_search=rng.random() < max(0.25, fault_rate * 0.55),
        error_mid_stream=(model == "error" and rng.random() < 0.6),
    )


def _pick_mid_phase_faults(rng: random.Random, phase: str) -> FaultProfile:
    """Build a FaultProfile that blocks specifically during `phase` with secondary faults."""
    blocker = rng.choice(("slow", "stall"))
    secondary = rng.choice(("ok", "error", "reorder"))
    if phase == "search":
        return FaultProfile(
            model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
            translation=secondary,  # type: ignore[arg-type]
            tts=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
            search=blocker,  # type: ignore[arg-type]
            use_search=True,
        )
    if phase == "translation":
        return FaultProfile(
            model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
            translation=blocker,  # type: ignore[arg-type]
            tts=secondary,  # type: ignore[arg-type]
            search=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
            use_search=rng.random() < 0.45,
        )
    if phase == "tts":
        return FaultProfile(
            model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
            translation=secondary,  # type: ignore[arg-type]
            tts=blocker,  # type: ignore[arg-type]
            search=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
            use_search=rng.random() < 0.45,
        )
    return FaultProfile(
        model=blocker,  # type: ignore[arg-type]
        translation=secondary,  # type: ignore[arg-type]
        tts=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
        search=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
        use_search=rng.random() < 0.35,
    )


def generate_sequence(seed: int, steps: int = 12, *, fault_rate: float = 0.45) -> SequenceSpec:
    """Deterministically generate a fuzzing sequence of `steps` actions from `seed`."""
    rng = random.Random(seed)
    actions: list[ActionSpec] = []

    for idx in range(steps):
        if idx == 0:
            op = rng.choice(("send", "attachments", "rapid_send"))
        else:
            op = rng.choice(ALL_ACTIONS)

        faults = _pick_faults(rng, fault_rate=fault_rate)
        params: dict[str, Any] = {}

        if op == "send":
            params = {
                "explicit_conv": rng.random() < 0.65,
                "wait_settle": rng.random() < 0.5,
            }
        elif op == "rapid_send":
            params = {
                "burst": rng.choice((2, 3)),
                "explicit_conv": rng.random() < 0.7,
            }
            faults = FaultProfile(
                model=rng.choice(("ok", "slow", "reorder", "error")),  # type: ignore[arg-type]
                translation=rng.choice(("ok", "reorder", "error", "slow")),  # type: ignore[arg-type]
                tts=rng.choice(("ok", "reorder", "error", "slow")),  # type: ignore[arg-type]
                search=rng.choice(("ok", "reorder", "error")),  # type: ignore[arg-type]
                use_search=rng.random() < 0.35,
                error_mid_stream=rng.random() < 0.5,
            )
        elif op == "prestart_burst":
            mode = rng.choice(
                ("distinct_send_ids", "same_send_id_explicit", "send_cancel_race", "regen_cancel_race")
            )
            cancel_kind = (
                rng.choice(("turn.cancel", "voice.stop"))
                if mode in ("send_cancel_race", "regen_cancel_race")
                else rng.choice(("none", "turn.cancel", "voice.stop"))
            )
            params = {
                "mode": mode,
                "burst": rng.choice((2, 3)),
                "cancel_kind": cancel_kind,
                "follow_up_send": rng.random() < 0.5,
            }
            faults = _pick_faults(rng, allow_stall=True, fault_rate=fault_rate)
        elif op == "stop":
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "kind": rng.choice(("turn.cancel", "turn.cancel", "voice.stop")),
                "start_if_idle": True,
                "mid_phase": mid_phase,
            }
            faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "send_while_speaking":
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "wait_for": rng.choice(("turn.started", "segment.text")),
                "mid_phase": mid_phase,
            }
            faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "regenerate":
            while_speaking = rng.random() < 0.45
            params = {
                "while_speaking": while_speaking,
                "interrupt_with": rng.choice(("none", "stop", "switch_conversation", "delete", "truncate")),
            }
            if while_speaking:
                faults = _pick_mid_phase_faults(rng, rng.choice(MID_PHASES))
        elif op == "switch_conversation":
            mid_stream = rng.random() < 0.65
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "create_new": rng.random() < 0.45,
                "mid_stream": mid_stream,
                "mid_phase": mid_phase,
            }
            if mid_stream:
                faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "switch_worldline":
            mid_stream = rng.random() < 0.65
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "target_worldline": rng.choice(WORLDLINES),
                "mode": rng.choice(("history", "draft")),
                "mid_stream": mid_stream,
                "mid_phase": mid_phase,
            }
            if mid_stream:
                faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "switch_identity":
            mid_stream = rng.random() < 0.5
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "target_identity": rng.choice(IDENTITIES),
                "send_after": True,
                "mid_stream": mid_stream,
                "mid_phase": mid_phase,
            }
            if mid_stream:
                faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "disconnect_reconnect":
            mid_stream = rng.random() < 0.75
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "mid_stream": mid_stream,
                "mid_phase": mid_phase,
                "reauth_mode": rng.choice(("history", "draft")),
            }
            if mid_stream:
                faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "takeover_ws":
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "mid_phase": mid_phase,
                "send_after": rng.random() < 0.75,
                "reauth_mode": rng.choice(("history", "draft")),
            }
            faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "resend_same_send_id":
            timing = rng.choice(("immediate", "mid_stream", "after_reconnect", "after_reopen", "after_reopen_mid_stream"))
            explicit_conv = True if timing in ("after_reopen", "after_reopen_mid_stream") else (rng.random() < 0.7)
            params = {
                "timing": timing,
                "explicit_conv": explicit_conv,
            }
            if timing in ("mid_stream", "after_reconnect", "after_reopen_mid_stream"):
                faults = _pick_mid_phase_faults(rng, rng.choice(MID_PHASES))
        elif op == "delete_speaking_turn":
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "erasure_op": rng.choice(("delete", "forget", "truncate")),
                "with_attachment": rng.random() < 0.35,
                "mid_phase": mid_phase,
            }
            faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "mid_turn_truncate":
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "phase": rng.choice(("mid_stream", "mid_regenerate")),
                "mutation": rng.choice(("truncate_partial", "truncate_all", "delete", "forget")),
                "mid_phase": mid_phase,
            }
            faults = _pick_mid_phase_faults(rng, mid_phase)
        elif op == "interrupt_translation_tts":
            params = {
                "interrupter": rng.choice(("switch_conversation", "switch_worldline", "switch_identity", "takeover_ws")),
                "target_worldline": rng.choice(WORLDLINES),
                "target_identity": rng.choice(IDENTITIES),
                "reauth_mode": rng.choice(("history", "draft")),
                "send_after": rng.random() < 0.7,
            }
            faults = FaultProfile(
                model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                translation=rng.choice(("reorder", "error")),  # type: ignore[arg-type]
                tts=rng.choice(("stall", "reorder", "error")),  # type: ignore[arg-type]
                search=rng.choice(("ok", "error", "reorder")),  # type: ignore[arg-type]
                use_search=rng.random() < 0.45,
            )
        elif op == "draft_switch_race":
            timing = rng.choice(("pre_start", "mid_stream"))
            mid_phase = rng.choice(MID_PHASES)
            params = {
                "draft_worldline": rng.choice(WORLDLINES),
                "draft_identity": rng.choice(IDENTITIES),
                "racer": rng.choice(("switch_worldline", "switch_identity", "disconnect_reconnect")),
                "timing": timing,
                "mid_phase": mid_phase,
                "send_after": rng.random() < 0.75,
            }
            if timing == "mid_stream":
                faults = _pick_mid_phase_faults(rng, mid_phase)
            else:
                faults = _pick_faults(rng, allow_stall=True, fault_rate=fault_rate)
        elif op == "takeover_chain":
            mid_phase_a = rng.choice(MID_PHASES)
            mid_phase_b = rng.choice(MID_PHASES)
            params = {
                "mid_phase_a": mid_phase_a,
                "mid_phase_b": mid_phase_b,
                "reauth_mode": rng.choice(("history", "draft")),
                "send_after": rng.random() < 0.8,
            }
            faults = _pick_mid_phase_faults(rng, mid_phase_a)
        elif op == "search_attach_regen_reopen":
            params = {
                "kind": rng.choice(("image", "text")),
                "stop_kind": rng.choice(("turn.cancel", "voice.stop")),
                "regen_phase": rng.choice(("model", "search", "translation", "tts")),
                "reopen_sourced_followup": rng.random() < 0.7,
            }
            faults = FaultProfile(
                model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                translation=rng.choice(("error", "reorder", "ok")),  # type: ignore[arg-type]
                tts=rng.choice(("error", "reorder", "ok")),  # type: ignore[arg-type]
                search="ok",
                use_search=True,
            )
        elif op == "cut_in_reply":
            mid_phase = rng.choice(MID_PHASES)
            sentences = rng.choice((2, 3))
            wait_stage = rng.choice(("pre_segment", "seg_1", "seg_2", "completed"))
            said_choices: tuple[int | None, ...] = (0, 1, 2, None) if sentences == 3 else (0, 1, None)
            said = rng.choice(said_choices)
            heard_choices: tuple[int | None, ...] = (None, 0, 1)
            heard = rng.choice(heard_choices)
            if isinstance(said, int) and isinstance(heard, int) and heard > said:
                heard = said
            params = {
                "wait_stage": wait_stage,
                "said": said,
                "heard": heard,
                "explicit_conv": rng.random() < 0.65,
                "with_send_id": rng.random() < 0.75,
                "via_cancel": rng.random() < 0.25,
                "probe_bad_cut": rng.random() < 0.15,
                "mid_phase": mid_phase,
                "follow_up_send": rng.random() < 0.55,
            }
            if wait_stage == "completed":
                late_tr = rng.random() < 0.55
                tr_mode = rng.choice(("slow", "stall", "reorder", "error")) if late_tr else rng.choice(("ok", "reorder", "error"))
                faults = FaultProfile(
                    model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                    translation=tr_mode,  # type: ignore[arg-type]
                    tts=rng.choice(("ok", "reorder", "error")),  # type: ignore[arg-type]
                    search=rng.choice(("ok", "error")),  # type: ignore[arg-type]
                    use_search=rng.random() < 0.35,
                    sentences=sentences,
                    late_translation=(late_tr and tr_mode in ("slow", "stall")),
                )
            else:
                base_faults = _pick_mid_phase_faults(rng, mid_phase)
                late_tr = rng.random() < 0.45
                tr_mode = rng.choice(("slow", "stall", "reorder", "error")) if late_tr else base_faults.translation
                faults = FaultProfile(
                    model=base_faults.model,
                    translation=tr_mode,  # type: ignore[arg-type]
                    tts=base_faults.tts,
                    search=base_faults.search,
                    use_search=base_faults.use_search,
                    error_mid_stream=base_faults.error_mid_stream,
                    sentences=sentences,
                    late_translation=(late_tr and tr_mode in ("slow", "stall")),
                )
        elif op == "cut_in_rapid_chain":
            mid_phase = rng.choice(MID_PHASES)
            base_faults = _pick_mid_phase_faults(rng, mid_phase)
            late_tr = rng.random() < 0.5
            tr_mode = rng.choice(("slow", "stall", "reorder", "error")) if late_tr else base_faults.translation
            params = {
                "chain_len": rng.choice((2, 3)),
                "explicit_conv": rng.random() < 0.7,
                "with_send_id": rng.random() < 0.8,
                "said_first": rng.choice((0, 1, None)),
                "said_second": rng.choice((0, 1, None)),
                "mid_phase": mid_phase,
                "follow_up_send": rng.random() < 0.65,
            }
            faults = FaultProfile(
                model=base_faults.model,
                translation=tr_mode,  # type: ignore[arg-type]
                tts=base_faults.tts,
                search=base_faults.search,
                use_search=base_faults.use_search,
                sentences=rng.choice((2, 3)),
                late_translation=(late_tr and tr_mode in ("slow", "stall")),
            )
        elif op == "cut_in_race":
            mid_phase = rng.choice(MID_PHASES)
            racer = rng.choice(CUT_IN_RACERS)
            base_faults = _pick_mid_phase_faults(rng, mid_phase)
            late_tr = rng.random() < 0.45
            tr_mode = rng.choice(("slow", "stall", "reorder", "error")) if late_tr else base_faults.translation
            params = {
                "racer": racer,
                "said": rng.choice((0, 1, None)),
                "heard": rng.choice((None, 0)),
                "explicit_conv": rng.random() < 0.7,
                "with_send_id": rng.random() < 0.8,
                "via_cancel": rng.random() < 0.25,
                "target_worldline": rng.choice(WORLDLINES),
                "target_identity": rng.choice(IDENTITIES),
                "reauth_mode": rng.choice(("history", "draft")),
                "mid_phase": mid_phase,
            }
            faults = FaultProfile(
                model=base_faults.model,
                translation=tr_mode,  # type: ignore[arg-type]
                tts=base_faults.tts,
                search=base_faults.search,
                use_search=base_faults.use_search,
                sentences=rng.choice((2, 3)),
                late_translation=(late_tr and tr_mode in ("slow", "stall")),
            )
        elif op == "late_subtitle_race":
            racer = rng.choice(LATE_SUBTITLE_RACERS)
            trans_mode = rng.choice(("slow", "stall", "reorder", "error"))
            sentences = rng.choice((2, 3))
            said = rng.choice((0, 1, 2, None) if sentences == 3 else (0, 1, None))
            heard = rng.choice((None, 0, 1))
            if isinstance(said, int) and isinstance(heard, int) and heard > said:
                heard = said
            params = {
                "racer": racer,
                "wait_until": rng.choice(("turn.completed", "segment.ready")),
                "said": said,
                "heard": heard,
                "explicit_conv": rng.random() < 0.75,
                "with_send_id": rng.random() < 0.8,
                "target_worldline": rng.choice(WORLDLINES),
                "target_identity": rng.choice(IDENTITIES),
                "reauth_mode": rng.choice(("history", "draft")),
            }
            faults = FaultProfile(
                model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                translation=trans_mode,  # type: ignore[arg-type]
                tts=rng.choice(("ok", "reorder", "error")),  # type: ignore[arg-type]
                search=rng.choice(("ok", "error")),  # type: ignore[arg-type]
                use_search=rng.random() < 0.25,
                sentences=sentences,
                late_translation=(trans_mode in ("slow", "stall")),
            )
        elif op == "attachments":
            params = {
                "kind": rng.choice(("image", "text")),
                "close_and_reopen_after": rng.choice(("none", "none", "before_send", "after_send")),
            }
        elif op == "close_and_reopen":
            mid_stream = rng.random() < 0.5
            with_search_faults = (not mid_stream) and (rng.random() < 0.5)
            params = {
                "mid_stream": mid_stream,
                "with_search_faults": with_search_faults,
            }
            if mid_stream:
                faults = _pick_mid_phase_faults(rng, rng.choice(MID_PHASES))
            elif with_search_faults:
                faults = FaultProfile(
                    model=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                    translation=rng.choice(("error", "reorder", "ok")),  # type: ignore[arg-type]
                    tts=rng.choice(("error", "reorder", "ok")),  # type: ignore[arg-type]
                    search=rng.choice(("ok", "reorder")),  # type: ignore[arg-type]
                    use_search=True,
                )

        actions.append(ActionSpec(op=op, params=params, faults=faults))

    return SequenceSpec(seed=seed, actions=tuple(actions))
