"""Replay the /ws/chat frame sequences the dev-mock replays too (contracts/sequences.v1.json)."""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from contract_validator import validate_ws_frame
from foreground_gates import SG, Peer, env  # noqa: F401  (env is a fixture)

SEQUENCES = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "sequences.v1.json").read_text(encoding="utf-8")
)["sequences"]

pytestmark = pytest.mark.timeout(30)


def fill(value, names: dict[str, str]):
    if isinstance(value, str):
        for name, replacement in sorted(names.items(), key=lambda item: -len(item[0])):
            value = value.replace(f"${name}", replacement)
        return value
    if isinstance(value, dict):
        return {key: fill(item, names) for key, item in value.items()}
    return value


def expect(peer: Peer, wanted: dict) -> dict:
    while True:
        frame = peer.next()
        validate_ws_frame("/ws/chat", "server_to_client", frame)
        if all(frame.get(key) == item for key, item in wanted.items()):
            return frame


@pytest.mark.parametrize("sequence", SEQUENCES, ids=[sequence["name"] for sequence in SEQUENCES])
def test_shared_sequence(env, sequence):
    names = {
        name: env.conv(fields.get("worldline", SG), **{k: v for k, v in fields.items() if k != "worldline"})
        for name, fields in sequence["conversations"].items()
    }
    with ExitStack() as stack:
        chat = env.chat(stack)
        for step in sequence["steps"]:
            if "send" in step:
                frame = fill(step["send"], names)
                if "content_length" in step:
                    frame["content"] = "あ" * step["content_length"]
                if step.get("hold"):
                    env.provider.hold(frame["content"])
                chat.send(frame)
            elif "expect" in step:
                frame = expect(chat, fill(step["expect"], names))
                names.update({name: frame[field] for name, field in step.get("capture", {}).items()})
            else:
                request = fill(step["http"], names)
                response = env.client.request(
                    request["method"], request["path"], params=env.params(), json=request.get("body"),
                )
                assert response.status_code == step["status"], response.text
                if "code" in step:
                    assert response.json()["detail"]["code"] == step["code"]
