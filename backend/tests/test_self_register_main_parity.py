"""[503]/[508] The self-initial register wording stays out of every other prompt.

U signed the new self narration for the self conversation prompt while the
familiarity tier is still "initial". Every other prompt that renders the
narration (self from the familiar tier on, okabe, and the legacy session
prompt) must stay byte-identical to main 19464f1. The digests below were
captured on main 19464f1 by running this module with the same inputs; the
tail digests were recaptured in [565], whose reply format adds one sentence.
"""
from __future__ import annotations

import hashlib
from datetime import datetime

import pytest

from app.services.turn_pipeline.generation import turn_tail_message
from app.db import init_db, reset_initialization_cache
from app.routers import chat_ws
from app.security.prompt import SYSTEM_PROMPT_BASE, get_rendered_system_prompt
from app.services.prompt_compiler import compile_for_session

WORLDLINES = ("steins_gate", "beta")
NOW = datetime.fromisoformat("2026-11-17T21:40:00+09:00")
CURRENT = "最近の実験の進め方、どう思いますか？"
SIGNED_SELF_INITIAL = "自分の判断だけで常体へ崩しません"

MAIN_19464F1 = {
    "steins_gate/self/6/prompt": "d0ee8ec2580c8a689eab4033c7cb84ac7e59952270862ad3a48eb7701b7a8b56",
    "steins_gate/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/6/prompt": "093fbf217223683324eef724cb525dcf5b018d9a69f6152b5cd00368ea670e9a",
    "steins_gate/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/1/prompt": "2a8771be3a46b2c672f49a8e82ed7f42c476e3fe13b64f3cf762b00a46694e9b",
    "steins_gate/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/self/legacy": "afa4b28864d94ecb73341539bc5173cc1e5bbf7a1da4b3d9fd5761847bd6b7e3",
    "steins_gate/okabe/legacy": "8b505c23f3e548daf1f7a24f7ef54996c186ae186779cb0033fabaedbdf439aa",
    "beta/self/6/prompt": "b7f4042cc736352d7e3d5cbdf914bf3bcbacae20649c65902e2d6d0b82dcbb26",
    "beta/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/6/prompt": "d36bbaaccf5ae7aa0fdcc92c277fdaa34d046e58f4d4796c6497d9452ec710f6",
    "beta/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/1/prompt": "b346d8071b2be959221b8d30eac47a6bfa688340a0a9b14c5c8315abb32cb164",
    "beta/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/self/legacy": "c74b81790a921930f18e194a7042b70dab1f652360d6a5ba02d12d517988fdc2",
    "beta/okabe/legacy": "fda626d8eef4715262893c3f0fae48bb04f77e7b440eae11646957dc0574b129",
}


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _session(worldline: str, identity_mode: str, user_turns: int) -> chat_ws.SessionState:
    session = chat_ws.SessionState(f"parity-{worldline}-{identity_mode}-{user_turns}")
    session.worldline = worldline
    session.identity_mode = identity_mode
    session.self_name = "ミナ"
    session.client_type = "desktop"
    session.turn_now_local = NOW
    history = []
    for turn in range(1, user_turns):
        history += [
            {"role": "user", "content": f"前の質問{turn}です。"},
            {"role": "assistant", "content": f"[EMO:neutral] 前の返事{turn}です。"},
        ]
    session.history = [*history, {"role": "user", "content": CURRENT}]
    return session


async def _turn_prompts(worldline: str, identity_mode: str, user_turns: int) -> dict[str, str]:
    session = _session(worldline, identity_mode, user_turns)
    prompt = await compile_for_session(session, CURRENT)
    tail = turn_tail_message(session, session.history)["content"]
    return {"prompt": prompt, "tail": tail}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("worldline", WORLDLINES)
async def test_self_familiar_okabe_and_legacy_prompts_match_main(isolated_store, worldline):
    rendered = {}
    # Six user turns move self to the familiar tier; okabe has a single register.
    for mode, user_turns in (("self", 6), ("okabe", 6), ("okabe", 1)):
        for part, text in (await _turn_prompts(worldline, mode, user_turns)).items():
            rendered[f"{worldline}/{mode}/{user_turns}/{part}"] = text
    for mode in ("self", "okabe"):
        rendered[f"{worldline}/{mode}/legacy"] = get_rendered_system_prompt(
            SYSTEM_PROMPT_BASE, worldline, "desktop", identity_mode=mode,
        )

    assert "自然な友人の口調で話す。" in rendered[f"{worldline}/self/6/prompt"]
    assert {name: _digest(text) for name, text in rendered.items()} == {
        name: digest for name, digest in MAIN_19464F1.items() if name.startswith(f"{worldline}/")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("worldline", WORLDLINES)
async def test_signed_self_wording_reaches_only_the_initial_self_prompt(isolated_store, worldline):
    initial = await _turn_prompts(worldline, "self", 1)
    familiar = await _turn_prompts(worldline, "self", 6)
    assert "対等な「です・ます」で話す。" in initial["prompt"]
    assert SIGNED_SELF_INITIAL in initial["prompt"]
    assert SIGNED_SELF_INITIAL not in familiar["prompt"]
    assert "【口調維持】" in initial["tail"]
    assert "【口調維持】" not in familiar["tail"]
