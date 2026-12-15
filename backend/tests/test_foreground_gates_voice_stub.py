"""P2-4: the gate fixture's voice recognition stub must not outlive its case.

The two cases run in this order in one process: a gate case that speaks,
then a case that stubs recognition on the speech service's class.
"""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock
from uuid import uuid4

from foreground_gates import env, voice_commit  # noqa: F401  (env is a fixture)
from foreground_gates import Peer


def test_a_gate_case_speaks(env):
    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        assert voice.expect("stt.final")["content"] == "音声の質問"
        voice.expect("status", state="done")


def test_a_class_level_recognition_stub_is_heard_after_a_gate_case(app_client, monkeypatch):
    from app.routers import voice_ws

    monkeypatch.setattr(
        type(voice_ws.speech_service), "transcribe_pcm", AsyncMock(return_value=("クラスの替身", "neutral", 0.9)),
    )
    with app_client.websocket_connect(f"/ws/voice?session_id=stub-{uuid4()}") as socket:
        voice = Peer(socket)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        heard = voice.next()
        while heard["type"] == "stt.status":
            heard = voice.next()
        assert heard == {"type": "stt.final", "content": "クラスの替身", "emotion": "neutral", "confidence": 0.9}
