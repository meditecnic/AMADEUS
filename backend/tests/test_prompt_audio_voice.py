from __future__ import annotations

import struct

from app.services.prompt_compiler import PromptCompiler, PromptInputs, ResidentProfile
from app.services.soul_engine import soul_engine
from app.services.speech import SpeechService


def test_prompt_budget_preserves_identity_and_persona():
    from app.services.persona_bible import persona_bible
    from app.services.prompt_compiler import render_persona_examples

    persona = persona_bible.render_prompt("steins_gate", identity_mode="okabe")
    examples = render_persona_examples("okabe")
    fixed = PromptCompiler().token_counter(
        "\n\n".join(["IDENTITY AND SECURITY\nIMMUTABLE IDENTITY", persona, examples])
    )
    # Persona and examples are never cut; everything else must fit in 800 more.
    compiler = PromptCompiler(input_budget=fixed + 800)
    facts = [{"fact_id": f"fact-{i}", "display_text": "fact " + str(i) + " x" * 80} for i in range(30)]
    prompt = compiler.compile(PromptInputs(
        worldline="steins_gate",
        base_identity="IMMUTABLE IDENTITY",
        emotion=soul_engine.profile("steins_gate").baselines,
        resident_profile=ResidentProfile(facts=facts, candidate_count=len(facts)),
        episodic=[],
        web_evidence=[],
        working_summary="summary " * 500,
        recent_history=[{"role": "user", "content": "old " * 500}],
        current_user_message="CURRENT MESSAGE MUST SURVIVE",
    ))
    assert "IMMUTABLE IDENTITY" in prompt
    assert persona in prompt and examples in prompt
    # The current message is sent as the last chat message, not in the system prompt.
    assert "CURRENT MESSAGE MUST SURVIVE" not in prompt
    assert compiler.token_counter(prompt) <= fixed + 800


def test_pcm_speech_energy_detection():
    silence = b"\x00\x00" * 1000
    speech = struct.pack("<" + "h" * 1000, *([10000] * 1000))
    assert SpeechService.pcm_has_speech(silence) is False
    assert SpeechService.pcm_has_speech(speech) is True
