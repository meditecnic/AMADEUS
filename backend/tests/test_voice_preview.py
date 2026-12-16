from __future__ import annotations

import asyncio
from contextlib import ExitStack

import pytest

from app.services.soul_engine import soul_engine
from app.services.speech import speech_service
from foreground_gates import SG, auth, env, voice_commit  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.timeout(30)

TURN_FRAMES = {"turn.started", "llm.text", "turn.completed", "turn.history_saved", "segment.ready"}


def _transcribe_as(monkeypatch, text: str, emotion: str = "ANGRY", confidence: float = 0.9) -> None:
    async def transcribe(_self, pcm, sample_rate, channels):
        return text, emotion, confidence

    monkeypatch.setattr(type(speech_service), "transcribe_pcm", transcribe)


def _irritation(env, identity_mode: str = "okabe") -> float:
    state = env.client.portal.call(
        lambda: soul_engine.restore_emotion(env.owner, SG, identity_mode=identity_mode)
    )
    return state.irritation


def _open_voice(env, stack):
    voice = env.voice(stack)
    voice.send({"type": "auth"})
    voice.expect("voice.ready")
    return voice


def test_commit_returns_text_and_starts_nothing(env):
    _transcribe_as(env.monkeypatch, "今日の実験はどうだった")
    cid = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, cid)
        voice = _open_voice(env, stack)
        before = _irritation(env)
        voice_commit(voice)
        voice.expect("stt.status", state="transcribing")
        final = voice.expect("stt.final")
        assert final["content"] == "今日の実験はどうだった"
        after_voice = voice.drain(0.5)
        after_chat = chat.drain(0.5)
        assert not TURN_FRAMES & {frame["type"] for frame in after_voice + after_chat}
        assert not any(frame["type"] == "turn.accepted" for frame in after_chat)
    assert env.history(cid) == []
    assert env.provider.calls == []
    assert _irritation(env) == pytest.approx(before, abs=0.005)
    assert final.get("preview_id")


def test_edited_preview_is_sent_and_moves_emotion_once(env):
    _transcribe_as(env.monkeypatch, "今日の実験はどうだた")
    cid = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, cid)
        voice = _open_voice(env, stack)
        before = _irritation(env)
        voice_commit(voice)
        final = voice.expect("stt.final")
        assert _irritation(env) == pytest.approx(before, abs=0.005)
        preview_id = final["preview_id"]

        chat.send({"type": "chat.send", "content": "今日の実験はどうだった", "conversation_id": cid,
                   "voice_preview_id": preview_id})
        chat.expect("turn.accepted")
        chat.expect("turn.completed", conversation_id=cid)
        raised = _irritation(env)
        assert raised > before + 0.02

        chat.send({"type": "chat.send", "content": "もう一回", "conversation_id": cid,
                   "voice_preview_id": preview_id})
        chat.expect("turn.accepted")
        chat.expect("turn.completed", conversation_id=cid)
    assert [content for role, content in env.history(cid) if role == "user"] == ["今日の実験はどうだった", "もう一回"]
    assert _irritation(env) <= raised + 0.005


def test_a_spoken_line_goes_out_with_its_attachment_and_moves_emotion_once(env):
    _transcribe_as(env.monkeypatch, "这份笔记帮我看看")
    cid = env.conv()
    uploaded = env.client.post(
        f"/api/conversations/{cid}/attachments",
        params={**env.params(), "name": "notes.txt"},
        content="实验记录：第三组温度偏高".encode(),
        headers={"content-type": "text/plain"},
    )
    assert uploaded.status_code == 201, uploaded.text
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, cid)
        voice = _open_voice(env, stack)
        before = _irritation(env)
        voice_commit(voice)
        preview_id = voice.expect("stt.final")["preview_id"]
        chat.send({"type": "chat.send", "content": "这份笔记帮我看看", "conversation_id": cid,
                   "attachment_ids": [uploaded.json()["id"]], "voice_preview_id": preview_id})
        chat.expect("turn.accepted")
        chat.expect("turn.completed", conversation_id=cid)
    assert "实验记录：第三组温度偏高" in str(env.provider.calls[-1]["history"])
    assert _irritation(env) > before + 0.02

def test_unknown_preview_id_sends_as_typed_text(env):
    cid = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, cid)
        before = _irritation(env)
        chat.send({"type": "chat.send", "content": "手で打った", "conversation_id": cid,
                   "voice_preview_id": "not-a-preview"})
        chat.expect("turn.accepted")
        chat.expect("turn.completed", conversation_id=cid)
    assert ("user", "手で打った") in env.history(cid)
    assert _irritation(env) == pytest.approx(before, abs=0.005)


@pytest.mark.parametrize("text", ["明天下午三点开会", "The lab meeting moved to Friday", "明日の三時に集合ね"])
def test_chinese_english_and_japanese_transcripts_arrive_unchanged(env, text):
    _transcribe_as(env.monkeypatch, text, "NEUTRAL", 0.5)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        assert voice.expect("stt.final")["content"] == text


def _until_pong(voice) -> list[str]:
    seen = []
    while not seen or seen[-1] != "pong":
        seen.append(voice.next()["type"])
    return seen


def test_the_pong_after_a_commit_follows_that_commits_transcript(env):
    async def slow(_self, pcm, sample_rate, channels):
        await asyncio.sleep(0.4)
        return "最后半句也要到", "NEUTRAL", 0.5

    env.monkeypatch.setattr(type(speech_service), "transcribe_pcm", slow)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.send({"type": "ping"})
        seen = _until_pong(voice)
    assert seen[-2:] == ["stt.final", "pong"]


def test_the_pong_after_an_empty_commit_follows_its_discard(env):
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice.send({"type": "voice.commit"})
        voice.send({"type": "ping"})
        seen = _until_pong(voice)
    assert seen == ["voice.discarded", "pong"]
