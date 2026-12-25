"""Action alphabet and deterministic seeded sequence generator for smash-one-second."""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import Any

from trial.smash_one_second.providers import FAULT_MODES, FaultProfile

ALL_ACTIONS: tuple[str, ...] = (
    "send",
    "rapid_send",
    "stop",
    "send_while_speaking",
    "regenerate",
    "switch_conversation",
    "switch_worldline",
    "switch_identity",
    "disconnect_reconnect",
    "resend_same_send_id",
    "delete_speaking_turn",
    "attachments",
    "close_and_reopen",
)

WORLDLINES: tuple[str, ...] = ("steins_gate", "beta")
IDENTITIES: tuple[str, ...] = ("okabe", "self")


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


def _pick_faults(rng: random.Random, *, allow_stall: bool = True) -> FaultProfile:
    # Bias toward ok so normal paths and mixed faults both get deep coverage.
    def pick_one(can_stall: bool) -> str:
        roll = rng.random()
        if roll < 0.55:
            return "ok"
        choices = [m for m in FAULT_MODES if m != "ok" and (can_stall or m != "stall")]
        return rng.choice(choices)

    model = pick_one(allow_stall)
    return FaultProfile(
        model=model,  # type: ignore[arg-type]
        translation=pick_one(allow_stall),  # type: ignore[arg-type]
        tts=pick_one(allow_stall),  # type: ignore[arg-type]
        search=pick_one(allow_stall),  # type: ignore[arg-type]
        use_search=rng.random() < 0.25,
        error_mid_stream=(model == "error" and rng.random() < 0.5),
    )


def generate_sequence(seed: int, steps: int = 12) -> SequenceSpec:
    """Deterministically generate a fuzzing sequence of `steps` actions from `seed`."""
    rng = random.Random(seed)
    actions: list[ActionSpec] = []

    for idx in range(steps):
        if idx == 0:
            op = rng.choice(("send", "attachments", "rapid_send"))
        else:
            op = rng.choice(ALL_ACTIONS)

        faults = _pick_faults(rng)
        params: dict[str, Any] = {}

        if op == "send":
            params = {
                "explicit_conv": rng.random() < 0.6,
                "wait_settle": rng.random() < 0.5,
            }
        elif op == "rapid_send":
            params = {
                "burst": rng.choice((2, 3)),
                "explicit_conv": rng.random() < 0.7,
            }
            faults = FaultProfile(
                model=rng.choice(("ok", "slow", "reorder")),
                translation=rng.choice(("ok", "reorder", "error")),
                tts=rng.choice(("ok", "reorder", "error")),
                search="ok",
                use_search=rng.random() < 0.2,
            )
        elif op == "stop":
            params = {
                "kind": rng.choice(("turn.cancel", "turn.cancel", "voice.stop")),
                "start_if_idle": True,
            }
            faults = FaultProfile(
                model=rng.choice(("slow", "stall")),
                translation=rng.choice(("ok", "slow")),
                tts=rng.choice(("ok", "slow")),
                search=rng.choice(("ok", "slow")),
                use_search=rng.random() < 0.3,
            )
        elif op == "send_while_speaking":
            params = {
                "wait_for": rng.choice(("turn.started", "segment.text")),
            }
            faults = FaultProfile(
                model="slow",
                translation=rng.choice(("ok", "reorder")),
                tts=rng.choice(("ok", "reorder")),
                search="ok",
                use_search=rng.random() < 0.2,
            )
        elif op == "regenerate":
            params = {
                "interrupt_with": rng.choice(("none", "none", "stop", "switch_conversation")),
            }
        elif op == "switch_conversation":
            params = {
                "create_new": rng.random() < 0.45,
                "mid_stream": rng.random() < 0.5,
            }
            if params["mid_stream"]:
                faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")
        elif op == "switch_worldline":
            params = {
                "target_worldline": rng.choice(WORLDLINES),
                "mode": rng.choice(("history", "draft")),
                "mid_stream": rng.random() < 0.5,
            }
            if params["mid_stream"]:
                faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")
        elif op == "switch_identity":
            params = {
                "target_identity": rng.choice(IDENTITIES),
                "send_after": True,
            }
        elif op == "disconnect_reconnect":
            params = {
                "mid_stream": rng.random() < 0.65,
                "reauth_mode": rng.choice(("history", "draft")),
            }
            if params["mid_stream"]:
                faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")
        elif op == "resend_same_send_id":
            params = {
                "timing": rng.choice(("immediate", "mid_stream", "after_reconnect", "after_reopen")),
                "explicit_conv": rng.random() < 0.65,
            }
            if params["timing"] in ("mid_stream", "after_reconnect"):
                faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")
        elif op == "delete_speaking_turn":
            params = {
                "erasure_op": rng.choice(("delete", "forget", "truncate")),
            }
            faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")
        elif op == "attachments":
            params = {
                "kind": rng.choice(("image", "text")),
            }
        elif op == "close_and_reopen":
            params = {
                "mid_stream": rng.random() < 0.4,
            }
            if params["mid_stream"]:
                faults = FaultProfile(model="slow", translation="ok", tts="ok", search="ok")

        actions.append(ActionSpec(op=op, params=params, faults=faults))

    return SequenceSpec(seed=seed, actions=tuple(actions))
