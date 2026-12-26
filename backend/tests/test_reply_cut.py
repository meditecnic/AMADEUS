"""The person breaks into a reply: she stops there, and the next request says how far she had got.

The provider is faked at the HTTP level, so the turn runs through the real adapter.
"""

import asyncio
import json
import threading
import time
from uuid import uuid4

import pytest

from app.db import get_db
from app.services import one_page
from app.services.memory_v11 import jobs
from app.services.memory_v11.material import material_start
from app.services.search import SearchResponse, search_service
from app.services.tts_queue import tts_manager
from foreground_gates import Gate, install, wav
from test_reply_endings import HANG, SAID, Chat, chat, finish, provider, spoken, words  # noqa: F401  (fixtures)

pytestmark = pytest.mark.timeout(20)

ENDS = ("turn.completed", "turn.history_saved", "turn.cancelled")
WHOLE = spoken(finish("stop"), "[DONE]")
ANSWER = [words("[EMO:neutral] うん、聞いてる。"), finish("stop"), "[DONE]"]
FOUND = {"title": "天気", "url": "https://weather.example/today", "snippet": "晴れ"}


def lookup(name, **arguments):
    return [{"choices": [{"index": 0, "finish_reason": None, "delta": {"tool_calls": [{
        "index": 0, "id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}}]}, finish("tool_calls")]


def cut_in(chat, text, turn_id, **counts):
    """Send the next line into a reply. Returns every frame up to the end of the answer to it."""
    line = str(uuid4())
    chat.ws.send_json({"type": "chat.send", "content": text, "conversation_id": chat.conversation_id, "send_id": line,
                       "cut": {"turn_id": turn_id, **counts}})
    frames = []
    while not frames or not (frames[-1]["type"] in ENDS and frames[-1]["turn_id"] == line):
        frames += chat.until(*ENDS, "error")
        assert frames[-1]["type"] != "error", frames[-1]
    return frames


def two_sentences(chat):
    """Both sentences are on the screen; returns the turn."""
    chat.until("segment.ready")
    return chat.until("segment.ready")[-1]["turn_id"]


def lines(chat):
    return [(row["role"], row["content"], (row.get("ending") or {}).get("reason")) for row in chat.rows()]


def last_words(provider):
    return provider.sent("user")[-1]


def test_a_line_sent_into_a_reply_ends_it_there_and_is_answered(chat, provider):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("今日は何しよう")
    running = two_sentences(chat)
    frames = cut_in(chat, "やっぱり映画がいい", running, said=1)

    accepted = next(index for index, frame in enumerate(frames) if frame["type"] == "turn.accepted")
    assert frames[accepted]["queued"] is False
    after = [frame for frame in frames[accepted:] if frame.get("turn_id") == running
             and (frame["type"], frame.get("segment_id")) != ("segment.translated", 0)]
    assert [(frame["type"], frame["ending"]) for frame in after] == [("turn.history_saved", {"reason": "cut_in"})]
    assert lines(chat) == [
        ("user", "今日は何しよう", None), ("assistant", f"[EMO:happy] {SAID[0]}", "cut_in"),
        ("user", "やっぱり映画がいい", None), ("assistant", "[EMO:neutral] うん、聞いてる。", None),
    ]

    # She knows where she was, what she did not get to say, and what the person said instead.
    assert provider.sent("assistant") == [f"[EMO:happy] {SAID[0]}"]
    heard = last_words(provider)
    assert SAID[0] in heard and SAID[1] in heard and heard.endswith("やっぱり映画がいい")
    assert not any(SAID[1] in message for message in provider.sent("system"))


def test_what_was_left_unsaid_stays_with_the_line_that_followed_it(chat, provider):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("今日は何しよう")
    cut_in(chat, "やっぱり映画がいい", two_sentences(chat), said=1)
    before = last_words(provider)
    chat.ask("何時から？")
    assert before in provider.sent("user")
    assert last_words(provider).endswith("何時から？") and SAID[1] not in last_words(provider)


def test_without_the_cut_a_line_waits_until_she_is_done(chat, provider):
    provider.scripts = [WHOLE, ANSWER]
    chat.send("今日は何しよう")
    chat.send("やっぱり映画がいい")
    chat.until("turn.completed")
    chat.until("turn.completed")
    assert [row[2] for row in lines(chat)] == [None] * 4
    assert last_words(provider) == "やっぱり映画がいい"


def test_stop_then_a_line_tells_her_that_she_was_stopped(chat, provider):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("今日は何しよう")
    running = two_sentences(chat)
    chat.ws.send_json({"type": "turn.cancel", "cut": {"turn_id": running, "said": 1}})
    assert chat.until("turn.history_saved")[-1]["ending"] == {"reason": "stopped"}
    assert lines(chat)[-1] == ("assistant", f"[EMO:happy] {SAID[0]}", "stopped")

    chat.ask("ごめん、続けて")
    assert "stop" in last_words(provider) and SAID[1] in last_words(provider)


def test_a_reply_that_is_stored_already_ends_where_the_person_broke_into_it(chat, provider):
    provider.scripts = [WHOLE, ANSWER]
    done = chat.ask("今日は何しよう")[-1]["turn_id"]
    cut_in(chat, "やっぱり映画がいい", done, said=1)

    assert lines(chat)[1] == ("assistant", f"[EMO:happy] {SAID[0]}", "cut_in")
    assert chat.reply("译文", at=1)["translation"] == "译文"
    assert provider.sent("assistant") == [f"[EMO:happy] {SAID[0]}"]
    assert SAID[1] in last_words(provider)


def test_a_reply_broken_into_still_says_that_she_had_borrowed_lines_at_hand(chat, provider, monkeypatch):
    async def render(*_args):
        return "〔記録〕", True

    monkeypatch.setattr(one_page, "render", render)
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("あの説明書、なくした")
    cut_in(chat, "やっぱり映画がいい", two_sentences(chat), said=1)

    async def marked():
        history = await get_db("steins_gate", "history")
        try:
            return await material_start(history, chat.conversation_id)
        finally:
            await history.close()

    assert chat.client.portal.call(marked) == chat.rows()[1]["id"]


@pytest.mark.parametrize("how", ["line", "stop"])
def test_words_only_her_voice_had_not_reached_stay_and_she_hears_how_far_it_was(app_client, provider, monkeypatch, how):
    async def speak(*_args, **_options):
        return wav()

    monkeypatch.setattr(type(tts_manager), "synthesize_async", speak)
    provider.scripts = [WHOLE, ANSWER]
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        chat = Chat(app_client, ws, session_id, voice=True)
        done = chat.ask("今日は何しよう")[-1]["turn_id"]
        if how == "stop":
            ws.send_json({"type": "turn.cancel", "cut": {"turn_id": done, "said": 2, "heard": 1}})
            chat.until("status")
            chat.ask("やっぱり映画がいい")
        else:
            cut_in(chat, "やっぱり映画がいい", done, said=2, heard=1)
        assert lines(chat)[1] == ("assistant", f"[EMO:happy] {''.join(SAID)}", None)
        assert f"「{SAID[0]}」" in last_words(provider)


def test_three_lines_in_a_row_are_all_kept_and_answered_together(chat, provider):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("今日は何しよう")
    running = two_sentences(chat)
    ids = [str(uuid4()) for _ in range(2)]
    for line, before, text in zip(ids, [running, ids[0]], ["やっぱり映画がいい", "あ、でも雨か"]):
        chat.ws.send_json({"type": "chat.send", "content": text, "conversation_id": chat.conversation_id,
                           "send_id": line, "cut": {"turn_id": before}})
    ended = []
    while not ended or ended[-1]["turn_id"] != ids[-1]:
        ended.append(chat.until(*ENDS)[-1])

    assert [frame["turn_id"] for frame in ended] == [running, *ids]
    assert [row["content"] for row in chat.rows() if row["role"] == "user"] == [
        "今日は何しよう", "やっぱり映画がいい", "あ、でも雨か",
    ]
    assert "やっぱり映画がいい" in "".join(provider.sent("user")) and last_words(provider).endswith("あ、でも雨か")


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_a_line_sent_the_instant_a_row_is_written_is_said_once(chat, provider, monkeypatch, role):
    """While her last word or the person's own line is being stored, the next line neither gets lost nor doubled."""
    from app import models

    gate = install(monkeypatch, models, "save_message", Gate(lambda _session, row, *_a, **_k: row == role, after=True))
    provider.scripts = [WHOLE, ANSWER] if role == "assistant" else [ANSWER]
    second = str(uuid4())
    chat.send("はじめまして")
    gate.wait()
    frames = []
    while not chat.conversation_id:
        frames.append(chat.ws.receive_json())
        chat.conversation_id = frames[-1].get("conversation_id")
    first = next(frame["task_id"] for frame in frames if frame["type"] == "turn.accepted")
    chat.ws.send_json({"type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
                       "send_id": second, "cut": {"turn_id": first}})
    time.sleep(0.1)
    gate.open()
    ended = {}
    while second not in ended:
        frame = chat.until(*ENDS)[-1]
        assert frame["turn_id"] not in ended
        ended[frame["turn_id"]] = frame["type"]

    assert set(ended) == {first, second}
    assert [row["content"] for row in chat.rows() if row["role"] == "user"] == ["はじめまして", "やっぱり映画がいい"]
    assert "やっぱり映画がいい" in last_words(provider)


@pytest.mark.parametrize("line", [
    {"content": ""}, {"content": "あ" * 8001}, {"content": "見て", "attachment_ids": ["gone"]},
    {"content": "ねえ", "cut": {"turn_id": 3}}, {"content": "ねえ", "cut": {"turn_id": "x", "said": -1}},
])
def test_a_line_that_is_refused_does_not_stop_her(chat, provider, line):
    provider.scripts = [spoken(HANG)]
    chat.send("今日は何しよう")
    running = two_sentences(chat)
    chat.ws.send_json({"type": "chat.send", "conversation_id": chat.conversation_id, "cut": {"turn_id": running}, **line})
    assert str(chat.until("error")[-1]["code"]).startswith("send_")
    chat.ws.send_json({"type": "turn.cancel"})
    assert chat.until(*ENDS)[-1]["ending"] == {"reason": "stopped"}


def test_a_cut_that_names_another_reply_leaves_the_running_one_alone(chat, provider):
    provider.scripts = [WHOLE, spoken(HANG), ANSWER]
    done = chat.ask("今日は何しよう")[-1]["turn_id"]
    chat.send("それで？")
    running = two_sentences(chat)
    chat.ws.send_json({"type": "turn.cancel", "cut": {"turn_id": done}})
    assert chat.until("status")[-1]["state"] == "cancelled"
    assert lines(chat)[-1] == ("user", "それで？", None)
    chat.ws.send_json({"type": "turn.cancel", "cut": {"turn_id": running}})
    assert chat.until(*ENDS)[-1]["turn_id"] == running


def test_what_she_had_looked_up_goes_on_with_the_next_line(chat, provider, monkeypatch):
    async def search(_self, query):
        return SearchResponse(query, "tavily", "東京は一日じゅう晴れ", items=[FOUND])

    async def fetch(_self, url):
        await asyncio.Event().wait()

    monkeypatch.setattr(type(search_service), "can_search", lambda _self: True)
    monkeypatch.setattr(type(search_service), "can_fetch", lambda _self: True)
    monkeypatch.setattr(type(search_service), "search", search)
    monkeypatch.setattr(type(search_service), "fetch", fetch)
    provider.scripts = [
        lookup("web_search", query="東京 天気"), lookup("web_fetch", url=FOUND["url"]), ANSWER, ANSWER,
    ]
    chat.send("明日の東京は？")
    opening = next(frame for frame in iter(chat.ws.receive_json, None) if frame.get("query") == FOUND["url"])
    assert opening["type"] == "status"
    chat.conversation_id = chat.client.get(
        "/api/conversations", params={"session_id": chat.session_id, "worldline": "steins_gate"},
    ).json()[0]["id"]
    running = chat.rows()
    assert [row["role"] for row in running] == ["user"]
    cut_in(chat, "やっぱり大阪", running[0]["turn_id"])

    heard = last_words(provider)
    assert "東京は一日じゅう晴れ" in heard and FOUND["url"] in heard and heard.endswith("やっぱり大阪")
    assert "東京は一日じゅう晴れ" not in "".join(provider.sent("system"))
    # Words that lean on it keep their sources, like those of the turn that looked it up.
    assert [sheet["query"] for sheet in chat.rows()[-1]["sheets"] if sheet["kind"] == "sources"] == ["東京 天気"]

    chat.ask("ありがとう")
    assert "東京は一日じゅう晴れ" not in "".join(provider.sent("user"))


@pytest.mark.parametrize("how", ["line", "stop"])
def test_a_line_whose_answer_was_broken_into_is_remembered_all_the_same(chat, provider, how):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("来週、引っ越すんだ")
    running = two_sentences(chat)
    if how == "stop":
        chat.ws.send_json({"type": "turn.cancel"})
        chat.until("turn.history_saved")
    else:
        cut_in(chat, "手伝って", running)
    said = next(row["id"] for row in chat.rows() if row["content"] == "来週、引っ越すんだ")
    for _ in range(100):
        if said in [call.kwargs["source_message_id"] for call in jobs.enqueue_memory_job.await_args_list]:
            return
        time.sleep(0.02)
    raise AssertionError("the line never reached memory")


def test_a_stop_right_after_the_line_takes_the_line_back_too(chat, provider):
    provider.scripts = [spoken(HANG), ANSWER]
    chat.send("今日は何しよう")
    running, line = two_sentences(chat), str(uuid4())
    chat.ws.send_json({"type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
                       "send_id": line, "cut": {"turn_id": running}})
    chat.ws.send_json({"type": "turn.cancel"})
    ended = {}
    while set(ended) != {running, line}:
        frame = chat.until(*ENDS)[-1]
        ended[frame["turn_id"]] = frame["type"]
    # Either it was not begun yet, or it was and has no answer; it is never answered after the stop.
    assert "うん、聞いてる。" not in "".join(row["content"] for row in chat.rows())
    chat.ask("ごめん、続けて")
    assert last_words(provider).endswith("ごめん、続けて")


def test_resent_cut_in_send_id_does_not_interrupt_active_reply(app_client, provider, monkeypatch):
    reply_b = ["了解、映画にしよう。", "何時の回がいい？"]
    whole_b = [words(f"[EMO:happy] {reply_b[0]}"), words(reply_b[1]), finish("stop"), "[DONE]"]
    b_speaking = threading.Event()
    release_b = threading.Event()

    async def speak(_self, text, *_args, **_options):
        if reply_b[0] in text:
            b_speaking.set()
            await asyncio.to_thread(release_b.wait, 10)
        return wav()

    monkeypatch.setattr(type(tts_manager), "synthesize_async", speak)
    provider.scripts = [spoken(HANG), whole_b]
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        chat = Chat(app_client, ws, session_id, voice=True)
        chat.send("今日は何しよう")
        running_a = two_sentences(chat)

        ws.send_json({
            "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
            "send_id": "u-cut-1", "cut": {"turn_id": running_a, "said": 1},
        })
        assert b_speaking.wait(10)

        for cut in ({"turn_id": running_a, "said": 1}, {"turn_id": "u-cut-1", "said": 1}):
            ws.send_json({
                "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
                "send_id": "u-cut-1", "cut": cut,
            })

        frames = []
        accepted = []
        while len(accepted) < 3:
            frame = ws.receive_json()
            frames.append(frame)
            if frame["type"] == "turn.accepted":
                accepted.append(frame)

        assert accepted[0]["task_id"] == "u-cut-1" and not accepted[0].get("repeated")
        for dup in accepted[1:]:
            assert dup["task_id"] == "u-cut-1"
            assert dup["queued"] is False
            assert dup["repeated"] is True

        release_b.set()
        while not any(f["type"] in ENDS and f.get("turn_id") == "u-cut-1" for f in frames):
            frames.append(ws.receive_json())

        b_ends = [f for f in frames if f["type"] in ENDS and f.get("turn_id") == "u-cut-1"]
        assert [f["type"] for f in b_ends] == ["turn.completed"]
        assert any(f["type"] == "segment.audio" and f.get("turn_id") == "u-cut-1" for f in frames)
        assert lines(chat) == [
            ("user", "今日は何しよう", None),
            ("assistant", f"[EMO:happy] {SAID[0]}", "cut_in"),
            ("user", "やっぱり映画がいい", None),
            ("assistant", f"[EMO:happy] {''.join(reply_b)}", None),
        ]


def test_resent_cut_in_send_id_does_not_truncate_stored_reply(chat, provider):
    provider.scripts = [spoken(HANG), WHOLE, WHOLE]
    chat.send("今日は何しよう")
    running_a = two_sentences(chat)

    chat.ws.send_json({
        "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
        "send_id": "u-cut-1", "cut": {"turn_id": running_a, "said": 1},
    })
    frames = []
    while not frames or not (frames[-1]["type"] in ENDS and frames[-1].get("turn_id") == "u-cut-1"):
        frames += chat.until(*ENDS, "error")
        assert frames[-1]["type"] != "error", frames[-1]

    later_turn = chat.ask("何時から？")[-1]["turn_id"]
    for cut in ({"turn_id": later_turn, "said": 1}, {"turn_id": "u-cut-1", "said": 1}, {"turn_id": running_a, "said": 0}):
        chat.ws.send_json({
            "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": chat.conversation_id,
            "send_id": "u-cut-1", "cut": cut,
        })
        dup = chat.until("turn.accepted")[-1]
        assert dup["task_id"] == "u-cut-1"
        assert dup["queued"] is False
        assert dup["repeated"] is True

    assert lines(chat) == [
        ("user", "今日は何しよう", None),
        ("assistant", f"[EMO:happy] {SAID[0]}", "cut_in"),
        ("user", "やっぱり映画がいい", None),
        ("assistant", f"[EMO:happy] {''.join(SAID)}", None),
        ("user", "何時から？", None),
        ("assistant", f"[EMO:happy] {''.join(SAID)}", None),
    ]


@pytest.mark.parametrize("replace_open", [False, True])
def test_reconnect_resent_cut_in_send_id_after_mid_turn_disconnect(app_client, provider, replace_open):
    reply_b = ["了解、映画にしよう。", "何時の回がいい？"]
    provider.scripts = [spoken(HANG), [words(f"[EMO:happy] {reply_b[0]}"), HANG], ANSWER]
    session_id = str(uuid4())

    def reconnect_and_verify(cid, running_a):
        with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws2:
            ws2.send_json({
                "type": "auth", "client": "desktop", "conversation_mode": "history", "conversation_id": cid,
            })
            assert ws2.receive_json()["type"] == "session.ready"
            for cut in ({"turn_id": running_a, "said": 0}, {"turn_id": "u-cut-1", "said": 0}):
                ws2.send_json({
                    "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": cid,
                    "send_id": "u-cut-1", "cut": cut,
                })
                dup = ws2.receive_json()
                assert dup["type"] == "turn.accepted"
                assert dup["task_id"] == "u-cut-1"
                assert dup["queued"] is False
                assert dup["repeated"] is True

            ws2.send_json({"type": "chat.send", "content": "戻ったよ", "conversation_id": cid})
            while True:
                frame = ws2.receive_json()
                if frame["type"] in ENDS:
                    assert frame["type"] == "turn.completed"
                    break

    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws1:
        chat1 = Chat(app_client, ws1, session_id)
        chat1.send("今日は何しよう")
        running_a = two_sentences(chat1)
        cid = chat1.conversation_id
        ws1.send_json({
            "type": "chat.send", "content": "やっぱり映画がいい", "conversation_id": cid,
            "send_id": "u-cut-1", "cut": {"turn_id": running_a, "said": 1},
        })
        while True:
            frame = ws1.receive_json()
            if frame["type"] == "segment.ready" and frame.get("turn_id") == "u-cut-1":
                break
        if replace_open:
            reconnect_and_verify(cid, running_a)

    if not replace_open:
        reconnect_and_verify(cid, running_a)

    rows = app_client.get(f"/api/conversations/{cid}/messages", params={"session_id": session_id}).json()
    assert [(row["role"], row["content"], (row.get("ending") or {}).get("reason")) for row in rows] == [
        ("user", "今日は何しよう", None),
        ("assistant", f"[EMO:happy] {SAID[0]}", "cut_in"),
        ("user", "やっぱり映画がいい", None),
        ("assistant", f"[EMO:happy] {reply_b[0]}", "interrupted"),
        ("user", "戻ったよ", None),
        ("assistant", "[EMO:neutral] うん、聞いてる。", None),
    ]
