import asyncio
import json
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from pipeline_patch import patch_pipeline
from test_memory_v11_api import _facts_scope, _seed_fact_via_reconciler
from app import db
from app.services.conversations import conversation_service
from app.services.board.model.facts import read_call
from app.services.memory_v11 import jobs
from app.services.provider_runtime import deepseek_service
from tests.contract_validator import validate_http_response, validate_ws_frame

SPOKEN = "[EMO:neutral] 間に合うわ。"


def _call(**arguments) -> list[dict]:
    text = json.dumps(arguments, ensure_ascii=False)
    cuts = [0, len(text) // 3, 2 * len(text) // 3, len(text)]
    head = {"index": 0, "id": "call_1", "type": "function", "function": {"name": "try_conditions", "arguments": ""}}
    return [{"tool_calls": [head]}, *(
        {"tool_calls": [{"index": 0, "function": {"arguments": text[start:end]}}]}
        for start, end in zip(cuts, cuts[1:])
    )]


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
    monkeypatch.setattr(type(deepseek_service), "translate_to_zh", AsyncMock(return_value="来得及。"))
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

    def say(self, *lines: str, stop_when=None, attachments=()) -> list[dict]:
        with self.client.websocket_connect(f"/ws/chat?session_id={self.session}") as ws:
            ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "history",
                          "conversation_id": self.id, "enable_tts": False})
            assert ws.receive_json()["type"] == "session.ready"
            frames = []
            for line in lines:
                ws.send_json({"type": "chat.send", "conversation_id": self.id, "content": line,
                              "attachment_ids": list(attachments)})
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

    def history(self) -> list[dict]:
        answer = self.client.get(f"/api/conversations/{self.id}/messages",
                                 params={"session_id": self.session, "worldline": "steins_gate"})
        validate_http_response("GET", "/api/conversations/{conversation_id}/messages", 200, answer.json(),
                               content_type=answer.headers["content-type"])
        return answer.json()


def test_board_and_plain_chat_use_only_current_tools(app_client, play):
    model = play(_call(travel={
        "event": "末班", "deadline": "21:50", "start": "21:33",
        "steps": [{"id": "q", "name": "排队", "duration": "10分钟"}],
    }))
    talk = Talk(app_client)
    frames = talk.say("21:33出发，末班21:50，排队10分钟")
    [published] = [frame["sheets"] for frame in frames if frame["type"] == "turn.sheets"]
    assert published == frames[-1]["sheets"] == talk.history()[-1]["sheets"]
    assert published[0]["kind"] == "board"
    assert published[0]["plan"]["steps"][0]["minutes"] == 10
    assert "sheets" not in talk.say("早上好。")[-1]
    assert "try_conditions" in {tool["function"]["name"] for tool in model.asked[-1]["tools"]}
    for request in model.asked:
        body = json.dumps(request, ensure_ascii=False)
        assert "draw_sheet" not in body and "【図面" not in body


def test_old_payloads_stay_on_disk_and_out_of_history_and_prompts(app_client, play):
    model = play()
    talk = Talk(app_client)
    scope = _facts_scope(talk.session)
    upload = app_client.post(
        f"/api/conversations/{talk.id}/attachments",
        params={**scope, "name": "log.txt"}, content=b"sample", headers={"content-type": "text/plain"},
    )
    upload.raise_for_status()
    talk.say("我喜欢观测星空。", attachments=[upload.json()["id"]])
    before = talk.history()
    assert before[0]["attachments"][0]["name"] == "log.txt"
    fact, _ = _seed_fact_via_reconciler(
        session_id=talk.session, conversation_id=talk.id,
        source_message_id=before[0]["id"], display_text=before[0]["content"],
    )
    path = db.get_data_root() / "worldlines" / "sg" / "history.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for kind, payload in (("text", '{"id":"text","no":1,"title":"old","kind":"text","text":"hidden-marker","original":false}'), ("unknown", "{")):
            conn.execute(
                "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
                "VALUES(?,?,?,?,1,?,?)", (kind, talk.session, talk.id, before[-1]["id"], kind, payload),
            )
    assert talk.history() == before
    talk.say("还在吗？")
    assert "hidden-marker" not in json.dumps(model.asked[-1])
    assert talk.history()[:2] == before
    details = app_client.get(f"/api/memory/facts/{fact}/details", params=scope)
    assert details.json()["fact"]["display_text"] == before[0]["content"]
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM message_sheets WHERE message_id=?",
                            (before[-1]["id"],)).fetchone()[0] == 2


def test_stopping_after_publication_keeps_the_validated_board(app_client, play):
    play(_call(travel={
        "event": "末班", "deadline": "21:50",
        "steps": [{"id": "q", "name": "排队", "duration": "10分钟"}],
    }), [None])
    talk = Talk(app_client)
    frames = talk.say("末班21:50，排队10分钟", stop_when=lambda frame: frame["type"] == "turn.sheets")
    [published] = [frame["sheets"] for frame in frames if frame["type"] == "turn.sheets"]
    assert talk.history()[-1]["sheets"] == published


def test_unquoted_duration_is_never_published(app_client, play):
    model = play(_call(travel={
        "event": "末班", "deadline": "21:50",
        "steps": [{"id": "q", "name": "排队", "duration": "30分钟"}],
    }))
    talk = Talk(app_client)
    frames = talk.say("末班21:50，排队10分钟")
    assert len(model.asked) == 2
    assert not any("sheets" in frame for frame in frames)
    assert not talk.history()[-1].get("sheets")


def test_leaked_call_is_retried_before_speech(app_client, play):
    model = play([{"content": '<try_conditions">\n'}])
    talk = Talk(app_client)
    frames = talk.say("还来得及吗？")
    assert len(model.asked) == 2
    assert "try_conditions" not in "".join(frame["ja"] for frame in frames if frame["type"] == "segment.ready")
    assert "間に合うわ" in talk.history()[-1]["content"]


def test_bad_board_and_source_rows_are_skipped_without_hiding_the_reply(app_client, play):
    play()
    talk = Talk(app_client)
    talk.say("普通の返事")
    row = talk.history()[-1]
    path = db.get_data_root() / "worldlines" / "sg" / "history.sqlite3"
    good_board = {
        "id": "board-good", "no": 1, "title": "条件", "kind": "board",
        "plan": {"kind": "time", "event": "末班", "deadline": 1310,
                 "steps": [{"id": "queue", "name": "排队", "minutes": 10}]},
    }
    good_sources = {
        "id": "sources-good", "no": 1, "title": "来源", "kind": "sources",
        "query": "天气", "untrusted": True,
        "items": [{"title": "天气", "site": "example", "url": "https://example.test/weather",
                   "excerpt": "晴。"}],
    }
    payloads = [
        ("good-board", "board", good_board),
        ("good-sources", "sources", good_sources),
        ("bad-board-json", "board", "{"),
        ("bad-source-shape", "sources", {"id": "bad", "no": 2, "title": "坏", "kind": "sources",
                                         "query": "坏", "untrusted": True, "items": [{}]}),
        ("bad-board-plan", "board", {"id": "bad-plan", "no": 3, "title": "坏", "kind": "board",
                                     "plan": {"kind": "load", "unit": "g", "limit": 8000}}),
    ]
    with closing(sqlite3.connect(path)) as conn, conn:
        for ident, kind, payload in payloads:
            raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            conn.execute(
                "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
                "VALUES(?,?,?,?,?,?,?)", (ident, talk.session, talk.id, row["id"], 1, kind, raw),
            )
    restored = talk.history()
    assert restored[-1]["content"] == row["content"]
    assert [sheet["id"] for sheet in restored[-1]["sheets"]] == ["board-good", "sources-good"]


def test_board_dependencies_reject_duplicate_missing_and_cyclic_steps():
    def call(steps):
        return json.dumps({"travel": {
            "event": "末班", "deadline": "21:50", "steps": steps,
        }}, ensure_ascii=False)

    for steps in (
        [{"id": "a", "name": "甲", "duration": "10分钟"},
         {"id": "a", "name": "乙", "duration": "5分钟"}],
        [{"id": "a", "name": "甲", "duration": "10分钟", "after": ["missing"]}],
        [{"id": "a", "name": "甲", "duration": "10分钟", "after": ["b"]},
         {"id": "b", "name": "乙", "duration": "5分钟", "after": ["a"]}],
    ):
        assert read_call(call(steps), "末班21:50，甲10分钟，乙5分钟", final=True) is None


def test_board_tool_keeps_a_complete_shape_under_the_request_budget():
    from app.agent_tools import TRY_CONDITIONS_TOOL
    from app.services.turn_tool_orchestrator import tool_definition_tokens

    schema = TRY_CONDITIONS_TOOL["function"]["parameters"]
    assert set(schema["properties"]) == {"travel", "packing"}
    assert tool_definition_tokens([TRY_CONDITIONS_TOOL]) <= 360
