"""Her words and her voice do not wait for the Chinese: a subtitle comes when it is there, to its own sentence."""

import asyncio
import time
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.services.conversations import conversation_service
from app.services.memory_v11 import jobs
from app.services.provider_runtime import deepseek_service
from app.services.tts_queue import tts_manager
from pipeline_patch import patch_pipeline

pytestmark = pytest.mark.timeout(15)

FIRST, SECOND = "今日はいい天気ね。", "散歩にでも行けばいいのに。"
ZH = {FIRST: "今天天气真好。", SECOND: "去散散步也好啊。"}
END = ("turn.completed", "turn.history_saved", "turn.cancelled")


class World:
    """A provider that says two sentences and hands over a translation only when it is let go."""

    def __init__(self):
        self.free: set[str] = set()
        self.broken: set[str] = set()
        self.asked: list[str] = []
        self.after = "end"

    async def talk(self, **_kwargs):
        yield {"content": f"[EMO:happy] {FIRST}", "tool_calls": None}
        yield {"content": SECOND, "tool_calls": None}
        while self.after == "hang":
            await asyncio.sleep(0.005)
        if self.after == "break":
            await asyncio.sleep(0.1)
            raise ConnectionError("reset")

    async def translate(self, text, **_kwargs):
        self.asked.append(text)
        while text not in self.free:
            await asyncio.sleep(0.005)
        if text in self.broken:
            raise ValueError("no")
        return ZH.get(text, "整段。")


@pytest.fixture
def world(monkeypatch):
    fake = World()
    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(fake.talk))
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", staticmethod(fake.translate))
    monkeypatch.setattr(type(tts_manager), "synthesize_async", AsyncMock(return_value=b"voice"))
    patch_pipeline(monkeypatch, "supports_batch_translation", lambda _provider: False)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="TEST"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", Mock())
    monkeypatch.setattr(jobs, "enqueue_memory_job", AsyncMock())
    yield fake
    fake.free.update([FIRST, SECOND, FIRST + SECOND])


class Chat:
    def __init__(self, client, ws, session_id):
        self.client, self.ws, self.session_id, self.conversation_id = client, ws, session_id, None
        self.frames = []
        ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "draft", "enable_tts": True})
        assert ws.receive_json()["type"] == "session.ready"

    def send(self, text="何しよう"):
        self.ws.send_json({"type": "chat.send", "content": text})

    def until(self, wanted, count=1):
        """Reads on until so many frames of the kind have come since the last call."""
        kinds = (wanted,) if isinstance(wanted, str) else wanted
        frames = []
        while sum(frame["type"] in kinds for frame in frames) < count:
            frames.append(self.ws.receive_json())
            self.conversation_id = self.conversation_id or frames[-1].get("conversation_id")
        self.frames += frames
        return frames

    def translation(self, wanted):
        """The Chinese of the stored reply, once it is what it should become."""
        for _ in range(200):
            rows = self.client.get(
                f"/api/conversations/{self.conversation_id}/messages", params={"session_id": self.session_id},
            ).json()
            if rows[-1]["translation"] == wanted:
                break
            time.sleep(0.01)
        return rows[-1]["translation"]


@pytest.fixture
def chat(app_client, world):
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        yield Chat(app_client, ws, session_id)


def said(frames):
    return [frame["ja"] for frame in frames if frame["type"] == "segment.ready"]


def subtitles(frames):
    return [(frame["segment_id"], frame["zh"]) for frame in frames if frame["type"] == "segment.translated"]


def test_she_speaks_and_is_heard_while_the_translation_is_not_there(chat, world):
    chat.send()
    frames = chat.until("turn.completed")
    assert said(frames) == [FIRST, SECOND]
    assert [frame["segment_id"] for frame in frames if frame["type"] == "segment.audio"] == [0, 1]
    assert subtitles(frames) == []
    assert "zh" not in frames[-1]


def test_a_subtitle_that_comes_after_the_end_finds_its_sentence_and_the_stored_reply(chat, world):
    chat.send()
    chat.until("turn.completed")
    world.free.add(SECOND)
    assert subtitles(chat.until("segment.translated")) == [(1, ZH[SECOND])]
    world.free.add(FIRST)
    assert subtitles(chat.until("segment.translated")) == [(0, ZH[FIRST])]
    assert chat.translation(ZH[FIRST] + ZH[SECOND]) == ZH[FIRST] + ZH[SECOND]


def test_a_slow_first_subtitle_does_not_hold_up_the_next(chat, world):
    world.free.add(SECOND)
    chat.send()
    assert subtitles(chat.until("segment.translated")) == [(1, ZH[SECOND])]


def test_a_subtitle_still_comes_after_the_next_line_was_sent(chat, world):
    chat.send()
    first = chat.until("turn.completed")[-1]["turn_id"]
    chat.send("それで？")
    second = chat.until("turn.completed")[-1]["turn_id"]
    assert second != first
    world.free.update([FIRST, SECOND])
    late = [frame for frame in chat.until("segment.translated", 4) if frame["type"] == "segment.translated"]
    assert sorted((frame["turn_id"], frame["segment_id"], frame["zh"]) for frame in late) == sorted(
        (turn, index, ZH[text]) for turn in (first, second) for index, text in enumerate((FIRST, SECOND))
    )


def test_after_a_stop_not_a_word_more_appears_but_the_stored_reply_gets_its_chinese(chat, world):
    world.after = "hang"
    chat.send()
    chat.until("segment.ready", 2)
    chat.ws.send_json({"type": "turn.cancel"})
    chat.until("turn.history_saved")
    world.free.update([FIRST, SECOND])
    assert chat.translation(ZH[FIRST] + ZH[SECOND]) == ZH[FIRST] + ZH[SECOND]
    # The answer to this comes after everything the stopped reply could still have sent.
    chat.ws.send_json({"type": "config_update", "reasoning_effort": "high"})
    assert subtitles(chat.until("config_applied")) == []


def test_a_reply_that_broke_off_still_gets_the_subtitles_of_what_she_said(chat, world):
    world.after = "break"
    chat.send()
    frames = chat.until(END)
    assert frames[-1]["ending"]["reason"] != "stopped" and said(frames) == [FIRST, SECOND]
    world.free.update([FIRST, SECOND])
    assert sorted(subtitles(chat.until("segment.translated", 2))) == [(0, ZH[FIRST]), (1, ZH[SECOND])]
    assert chat.translation(ZH[FIRST] + ZH[SECOND]) == ZH[FIRST] + ZH[SECOND]


def test_a_sentence_without_a_translation_says_so_and_the_whole_reply_is_tried_once_more(chat, world):
    world.broken.add(SECOND)
    world.free.update([FIRST, SECOND])
    chat.send()
    if "turn.completed" not in [frame["type"] for frame in chat.until("segment.translated", 2)]:
        chat.until("turn.completed")
    errors = {frame["segment_id"]: frame.get("translation_error")
              for frame in chat.frames if frame["type"] == "segment.translated"}
    assert errors == {0: None, 1: "translation_unavailable"}
    assert chat.translation(ZH[FIRST]) == ZH[FIRST]
    world.free.add(FIRST + SECOND)
    assert chat.until("turn.translation_repaired")[-1]["content"] == "整段。"


def test_a_reply_nobody_is_looking_at_is_stored_together_with_its_subtitles(chat, world, app_client):
    other = app_client.post(
        "/api/conversations", json={"session_id": chat.session_id, "worldline": "steins_gate"},
    ).json()["id"]
    world.after = "hang"
    chat.send()
    chat.until("segment.ready", 2)
    chat.ws.send_json({"type": "conversation.switch", "request_id": "away", "conversation_id": other})
    chat.until("conversation.switched")
    world.after = "end"
    world.free.update([FIRST, SECOND])
    frames = chat.until("turn.history_saved")
    assert sorted(subtitles(frames)) == [(0, ZH[FIRST]), (1, ZH[SECOND])]
    rows = app_client.get(
        f"/api/conversations/{chat.conversation_id}/messages", params={"session_id": chat.session_id},
    ).json()
    assert rows[-1]["translation"] == ZH[FIRST] + ZH[SECOND]


def test_deleting_the_conversation_ends_the_translation_under_way(chat, world, app_client):
    chat.send()
    chat.until("turn.completed")
    response = app_client.delete(
        f"/api/conversations/{chat.conversation_id}", params={"session_id": chat.session_id},
    )
    assert response.status_code < 300, response.text
    world.free.update([FIRST, SECOND])
    chat.ws.send_json({"type": "config_update", "reasoning_effort": "high"})
    assert subtitles(chat.until("config_applied")) == []


def test_a_reply_that_was_broken_into_gets_the_chinese_of_what_she_had_said_and_no_more(chat, world):
    world.after = "hang"
    chat.send()
    running = chat.until("segment.ready", 2)[-1]["turn_id"]
    world.after = "end"
    chat.ws.send_json({"type": "chat.send", "content": "それより", "conversation_id": chat.conversation_id,
                       "cut": {"turn_id": running, "said": 1}})
    chat.until("turn.completed")
    world.free.update([FIRST, SECOND])
    while (running, 0) not in [(f.get("turn_id"), f["segment_id"]) for f in chat.frames if f["type"] == "segment.translated"]:
        chat.until("segment.translated")

    def first_reply():
        rows = chat.client.get(
            f"/api/conversations/{chat.conversation_id}/messages", params={"session_id": chat.session_id},
        ).json()
        return rows[1]["content"], rows[1]["translation"]

    assert (running, 1) not in [(f.get("turn_id"), f["segment_id"]) for f in chat.frames if f["type"] == "segment.translated"]
    for _ in range(100):
        if first_reply()[1]:
            break
        time.sleep(0.01)
    assert first_reply() == (f"[EMO:happy] {FIRST}", ZH[FIRST])


def test_stopping_her_voice_after_the_end_also_stops_the_subtitles(chat, world):
    chat.send()
    done = chat.until("turn.completed")[-1]["turn_id"]
    chat.ws.send_json({"type": "turn.cancel", "cut": {"turn_id": done, "said": 2, "heard": 1}})
    chat.until("status")
    world.free.update([FIRST, SECOND])
    assert chat.translation(ZH[FIRST] + ZH[SECOND]) == ZH[FIRST] + ZH[SECOND]
    chat.ws.send_json({"type": "config_update", "reasoning_effort": "high"})
    assert subtitles(chat.until("config_applied")) == []


@pytest.mark.parametrize("over", ["stopped", "ended"])
def test_a_line_can_be_taken_back_while_the_chinese_of_her_reply_is_on_its_way(chat, world, over):
    world.after = "hang" if over == "stopped" else "end"
    chat.send()
    if over == "stopped":
        chat.until("segment.ready", 2)
        chat.ws.send_json({"type": "turn.cancel"})
    chat.until(END)
    url, owner = f"/api/conversations/{chat.conversation_id}", {"session_id": chat.session_id}
    asked, reply = chat.client.get(f"{url}/messages", params=owner).json()

    taken_back = chat.client.post(f"{url}/truncate", params=owner,
                                  json={"from_message_id": asked["id"], "expected_last_message_id": reply["id"]})

    assert taken_back.status_code == 200, taken_back.json()
    world.free.update([FIRST, SECOND])
    chat.ws.send_json({"type": "config_update", "reasoning_effort": "high"})
    assert subtitles(chat.until("config_applied")) == []
    assert chat.client.get(f"{url}/messages", params=owner).json() == []
