"""Black-box checks of the sheets she draws: a real turn over /ws/chat, the real DeepSeek client, a played model."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from pipeline_patch import patch_pipeline
from app.services.conversations import conversation_service
from app.services.memory_v11 import jobs
from app.services.provider_runtime import deepseek_service
from tests.contract_validator import validate_http_response, validate_ws_frame

SPOKEN = "[EMO:neutral] 表は机に置いておいたわ。一番安いのは二つ目よ。"
TABLE = "| 店 | 价格 |\n|---|---|\n| 甲 | 12元 |\n| 乙 | 9元 |"
NOTE = "入住当天14:00后凭密码进门。\n\n退房时间为次日12:00前，  超时每小时30元。"


def _call(call_id: str = "call_1", **arguments) -> list[dict]:
    text = json.dumps(arguments, ensure_ascii=False)
    cuts = [0, len(text) // 3, 2 * len(text) // 3, len(text)]
    head = {"index": 0, "id": call_id, "type": "function", "function": {"name": "draw_sheet", "arguments": ""}}
    return [{"tool_calls": [head]}, *(
        {"tool_calls": [{"index": 0, "function": {"arguments": text[start:end]}}]}
        for start, end in zip(cuts, cuts[1:])
    )]


def _table(title: str = "两家店的价格", text: str = TABLE) -> list[dict]:
    return _call(title=title, content=text)


class Model:
    """Plays one scripted answer per request, a piece at a time; None in a script waits until the turn is stopped."""

    def __init__(self, answers: list[list[dict | None]]):
        self.answers = list(answers)
        self.asked: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        self.asked.append(body)
        pieces = self.answers.pop(0) if self.answers else [{"content": SPOKEN}]

        async def stream():
            for piece in pieces:
                if piece is None:
                    await asyncio.sleep(30)
                yield f"data: {json.dumps({'choices': [{'delta': piece}]}, ensure_ascii=False)}\n\n".encode()
                await asyncio.sleep(0.11)
            yield b"data: [DONE]\n\n"

        return httpx.Response(200, content=stream(), headers={"content-type": "text/event-stream"})


@pytest.fixture
def play(monkeypatch):
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", AsyncMock(return_value="放在桌上了。"))
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="PERSONA TEST"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", Mock())
    monkeypatch.setattr(jobs, "list_due_job_ids", AsyncMock(return_value=[]))
    original = httpx.AsyncClient

    def start(*answers) -> Model:
        model = Model(list(answers))
        monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs: original(
            *args, **{**kwargs, "transport": httpx.MockTransport(model.handle)}))
        return model

    return start


class Talk:
    def __init__(self, client):
        self.client = client
        self.session = str(uuid4())
        self.id = client.post("/api/conversations", json={"session_id": self.session}).json()["id"]

    def say(self, *lines: str, stop_when=None) -> list[dict]:
        with self.client.websocket_connect(f"/ws/chat?session_id={self.session}") as ws:
            ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "history",
                          "conversation_id": self.id, "enable_tts": False})
            assert ws.receive_json()["type"] == "session.ready"
            frames = []
            for line in lines:
                ws.send_json({"type": "chat.send", "conversation_id": self.id, "content": line})
                while True:
                    frame = ws.receive_json()
                    validate_ws_frame("/ws/chat", "server_to_client", frame)
                    frames.append(frame)
                    if stop_when is not None and stop_when(frame):
                        ws.send_json({"type": "turn.cancel", "turn_id": frame["turn_id"],
                                      "conversation_id": self.id})
                        stop_when = None
                    assert frame["type"] != "error", frame
                    if frame["type"] in {"turn.completed", "turn.history_saved"}:
                        break
            return frames

    def saved(self) -> list[dict]:
        answer = self.client.get(f"/api/conversations/{self.id}/messages",
                                 params={"session_id": self.session, "worldline": "steins_gate"})
        validate_http_response("GET", "/api/conversations/{conversation_id}/messages", 200, answer.json(),
                               content_type=answer.headers["content-type"])
        return [sheet for row in answer.json() for sheet in row.get("sheets", ())]


def _of(frames: list[dict], kind: str) -> list[dict]:
    return [frame for frame in frames if frame["type"] == kind]


def test_a_sheet_grows_on_the_desk_before_she_speaks_and_is_kept(app_client, play):
    play(_table())
    talk = Talk(app_client)

    frames = talk.say("这两家店帮我列个表")

    shown = [frame["sheets"][0] for frame in _of(frames, "turn.sheets")]
    assert [sheet.get("drawing", False) for sheet in shown] == [True] * (len(shown) - 1) + [False]
    assert len(shown) >= 3
    assert all(TABLE.startswith(sheet["text"]) for sheet in shown)
    assert len({(sheet["id"], sheet["no"]) for sheet in shown}) == 1
    kinds = [frame["type"] for frame in frames]
    assert kinds.index("turn.sheets") < kinds.index("segment.ready")
    final = {"kind": "text", "title": "两家店的价格", "text": TABLE, "original": False, "no": 1, "id": shown[0]["id"]}
    assert shown[-1] == final
    assert frames[-1]["sheets"] == [final]
    assert talk.saved() == [final]


def test_the_users_own_words_are_copied_to_the_letter(app_client, play):
    play(_call(title="入住须知", copy={"first": "入住当天", "last": "超时每小时30元"}))
    talk = Talk(app_client)

    frames = talk.say(f"原样留一份：\n{NOTE}\n别改字")

    sheet, = frames[-1]["sheets"]
    assert (sheet["text"], sheet["original"]) == (NOTE, True)


def test_a_sheet_that_cannot_be_drawn_is_answered_and_leaves_nothing(app_client, play):
    model = play(_call(title="入住须知", copy={"first": "没有这句", "last": "也没有这句"}))
    talk = Talk(app_client)

    frames = talk.say(f"原样留一份：\n{NOTE}")

    assert "sheets" not in frames[-1]
    assert talk.saved() == []
    answer, = [row["content"] for row in model.asked[1]["messages"] if row["role"] == "tool"]
    assert answer.startswith("【図面：出せなかった】")


def test_a_call_written_as_words_is_asked_for_again_and_never_shown(app_client, play):
    play([{"content": '<draw_sheet">\n'}], _table())
    talk = Talk(app_client)

    frames = talk.say("这两家店帮我列个表")

    assert "draw_sheet" not in "".join(frame["ja"] for frame in _of(frames, "segment.ready"))
    assert [sheet["text"] for sheet in frames[-1]["sheets"]] == [TABLE]


def test_a_stopped_reply_keeps_the_sheet_it_had_finished(app_client, play):
    play(_table(), [None])
    talk = Talk(app_client)

    frames = talk.say("这两家店帮我列个表", stop_when=lambda frame: (
        frame["type"] == "turn.sheets" and not frame["sheets"][0].get("drawing")))

    assert not _of(frames, "turn.completed")
    assert [sheet["text"] for sheet in talk.saved()] == [TABLE]


def test_a_sheet_stopped_halfway_is_dropped(app_client, play):
    play([*_table()[:3], None])
    talk = Talk(app_client)

    talk.say("这两家店帮我列个表", stop_when=lambda frame: frame["type"] == "turn.sheets")

    assert talk.saved() == []


def test_the_model_reads_earlier_sheets_again_with_the_users_next_words(app_client, play):
    drawn = [answer for number in range(1, 6) for answer in (_table(f"第{number}张", f"内容{number}"), [{"content": SPOKEN}])]
    model = play(*drawn, [{"tool_calls": [{"index": 0, "id": "again", "type": "function",
                                           "function": {"name": "read_sheet", "arguments": '{"no": 2}'}}]}])
    talk = Talk(app_client)

    frames = talk.say(*(f"画第{number}张" for number in range(1, 6)), "改一下第2张")

    assert [frame["sheets"][0]["no"] for frame in _of(frames, "turn.completed") if "sheets" in frame] == [1, 2, 3, 4, 5]
    rows = model.asked[-1]["messages"]
    sent = "\n".join(row["content"] for row in rows if row["role"] == "user")
    assert [f"内容{number}" in sent for number in range(1, 6)] == [False, False, False, True, True]
    assert "第1张" in sent
    # One she no longer has open she takes up again.
    assert "内容2" in next(row["content"] for row in rows if row["role"] == "tool")
    assert not any("内容5" in str(row["content"]) for row in rows if row["role"] != "user")
    assert [row["content"] for row in rows if row["role"] == "user"][-1].endswith("改一下第2张")


def test_a_regenerated_reply_brings_its_own_sheet_in_place_of_the_old_one(app_client, play):
    play(_table(), [{"content": SPOKEN}], _table("新表", "- 新"))
    talk = Talk(app_client)
    talk.say("这两家店帮我列个表")
    scope = {"session_id": talk.session, "worldline": "steins_gate"}
    reply = app_client.get(f"/api/conversations/{talk.id}/messages", params=scope).json()[-1]

    with app_client.websocket_connect(f"/ws/chat?session_id={talk.session}") as ws:
        ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "history",
                      "conversation_id": talk.id, "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        assert app_client.post(f"/api/conversations/{talk.id}/regenerate", params=scope,
                               json={"message_id": reply["id"]}).status_code == 202
        while (frame := ws.receive_json())["type"] != "turn.history_saved":
            assert frame["type"] not in {"error", "turn.sheets"}, frame

    assert [(sheet["no"], sheet["title"]) for sheet in talk.saved()] == [(1, "新表")]
