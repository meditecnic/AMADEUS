"""Black-box checks of the working sheets: HTTP for the person's hand, /ws/chat with a played model for hers."""

import json
from urllib.parse import quote

import pytest

from tests.contract_validator import validate_http_request, validate_http_response, validate_ws_frame
from tests.test_drawn_sheets import Talk, play  # noqa: F401

ROOT = "/api/conversations/{conversation_id}/estimates"
COFFEE = {
    "question": "一年喝掉多少咖啡豆", "unit": "公斤", "my_guess": 11,
    "lines": [{"name": "一天几杯", "unit": "杯/天"}, {"name": "一杯多少豆", "unit": "克/杯", "value": 10}, {"name": "天数", "unit": "天", "value": 300}],
    "answer": "一天几杯 * 一杯多少豆 * 天数",
}


def _calls(name: str, *calls: dict) -> list[dict]:
    return [{"tool_calls": [{"index": place, "id": f"{name}-{place}", "type": "function",
                             "function": {"name": name, "arguments": json.dumps(asked, ensure_ascii=False)}}]}
            for place, asked in enumerate(calls)]


class Table(Talk):
    def ask(self, method: str, tail: str = "", body: dict | None = None, status: int = 200) -> dict:
        path = ROOT + ("/{estimate_id}/moves" if tail else "")
        if body is not None:
            validate_http_request(method, path, body)
        answer = self.client.request(method, f"/api/conversations/{self.id}/estimates{tail}", json=body,
                                     params={"session_id": self.session, "worldline": "steins_gate"})
        assert answer.status_code == status, answer.text
        if status < 400:
            validate_http_response(method, path, status, answer.json(), content_type=answer.headers["content-type"])
        return answer.json()

    def desk(self) -> dict:
        return self.ask("GET")

    def sheet(self) -> dict:
        found, = self.desk()["estimates"]
        return found

    def move(self, act: str, name: str | None = None, value: float | None = None, status: int = 200) -> dict:
        body = {"act": act, **({"name": name} if name else {}), **({"value": value} if value is not None else {})}
        return self.ask("POST", f"/{quote(self.sheet()['id'])}/moves", body, status)

    def show(self, content: str = "") -> list[dict]:
        with self.client.websocket_connect(f"/ws/chat?session_id={self.session}") as ws:
            ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "history",
                          "conversation_id": self.id, "enable_tts": False})
            assert ws.receive_json()["type"] == "session.ready"
            frame = {"type": "chat.send", "conversation_id": self.id, "content": content, "show_sheets": True}
            validate_ws_frame("/ws/chat", "client_to_server", frame)
            ws.send_json(frame)
            frames = []
            while not frames or frames[-1]["type"] not in {"turn.completed", "error"}:
                frames.append(ws.receive_json())
            return frames

    def rows(self) -> list[dict]:
        answer = self.client.get(f"/api/conversations/{self.id}/messages", params={"session_id": self.session, "worldline": "steins_gate"})
        validate_http_response("GET", "/api/conversations/{conversation_id}/messages", 200, answer.json(),
                               content_type=answer.headers["content-type"])
        return answer.json()


@pytest.fixture
def table(app_client):
    return Table(app_client)


SPOKEN = [{"content": "[EMO:neutral] ふうん。"}]


def _heard(model, place: int = -1) -> str:
    """What she was sent of the person's newest message."""
    return next(row["content"] for row in reversed(model.asked[place]["messages"]) if row["role"] == "user")


def test_both_guesses_stay_face_down_until_both_are_laid(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE))
    frames = table.say("赌一把，我一年喝多少豆子")

    sheet = table.sheet()
    assert (sheet["her_guess_down"], sheet["guess"], sheet["lines"], sheet["formula"]) == (True, {"you": None, "her": None}, [], "")
    outside = json.dumps([frames, table.rows(), table.desk()], ensure_ascii=False)
    assert "my_guess" not in outside and '"value": 11' not in outside and '"to": 11' not in outside

    sheet = table.move("guess", value=9)
    assert sheet["guess"] == {"you": 9, "her": 11}
    assert [line["name"] for line in sheet["lines"]] == ["一天几杯", "一杯多少豆", "天数"]
    # She has only heard of it once a message takes it along.
    assert len(model.asked) == 2
    table.say("扣好了")
    assert "相手 9" in _heard(model)


def test_a_guess_is_locked_and_a_void_bet_no_longer_counts(table, play):  # noqa: F811
    play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    table.move("set", "一天几杯", 2)
    assert table.move("guess", value=6, status=422)["detail"]["why"] == "locked"
    assert table.sheet()["result"]["answer"] == {"you": 6, "her": 6}
    assert table.desk()["score"] == {"you": 1, "her": 0}

    sheet = table.move("void")
    assert (sheet["void"], sheet["result"]["nearer"], sheet["guess"]["you"]) == (True, {}, 9)
    assert table.desk()["score"] == {"you": 0, "her": 0}
    assert table.move("set", "天数", 200, status=422)["detail"]["why"] == "void"


def test_a_line_in_dispute_is_worked_out_on_both_figures(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE), SPOKEN, SPOKEN,
                 _calls("change_estimate", {"sheet": 1, "agree": ["一杯多少豆"]}))
    table.say("赌一把")
    table.move("guess", value=9)
    table.move("set", "一天几杯", 2)
    sheet = table.move("set", "一杯多少豆", 18)

    line = sheet["lines"][1]
    assert (line["value"], line["by"], line["other"]) == (10, "her", 18)
    assert sheet["result"]["answer"] == pytest.approx({"you": 10.8, "her": 6})
    assert sheet["result"]["nearer"] == {"you": "her", "her": "you"}
    assert table.desk()["score"] == {"you": 0, "her": 0}

    table.say("这样呢")
    assert "割れている" in _heard(model) and "あなたの予想が近い" in _heard(model)
    table.say("18 克才对")
    sheet = table.sheet()
    assert (sheet["lines"][1]["value"], sheet["lines"][1]["other"]) == (18, None)
    assert sheet["result"]["nearer"] == {"you": "her", "her": "her"}
    assert table.desk()["score"] == {"you": 0, "her": 1}


def test_what_was_measured_stands_against_her(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE), SPOKEN,
                 _calls("change_estimate", {"sheet": 1, "lines": [{"name": "一杯多少豆", "unit": "克/杯", "value": 12}]}))
    table.say("赌一把")
    table.move("guess", value=9)
    table.move("set", "一天几杯", 2)
    table.move("measure", "一杯多少豆", 16)
    table.say("我称了")

    line = table.sheet()["lines"][1]
    assert (line["value"], line["measured"], line["other"]) == (16, True, None)
    answer, = [row["content"] for row in model.asked[-1]["messages"] if row["role"] == "tool"]
    assert "動かせない" in answer


def test_a_sheet_whose_units_do_not_come_out_is_never_laid(table, play):  # noqa: F811
    wrong = {**COFFEE, "lines": [{"name": "一天几杯", "unit": "杯"}, *COFFEE["lines"][1:]]}
    model = play(_calls("open_estimate", wrong), _calls("open_estimate", COFFEE))
    table.say("赌一把")

    answers = [row["content"] for row in model.asked[-1]["messages"] if row["role"] == "tool"]
    assert "单位对不上" in answers[0] and "机に出した" in answers[1]
    assert table.sheet()["no"] == 1


@pytest.mark.parametrize("line, answer", [
    ({"name": "没倒掉的", "unit": "%", "value": 90}, "一天几杯 * 一杯多少豆 * 天数 * 没倒掉的 / 100"),
    ({"name": "几年", "unit": "年", "value": 1}, "一天几杯 * 一杯多少豆 * 几年 * 365"),
])
def test_a_conversion_she_writes_into_the_formula_is_sent_back(table, play, line, answer):  # noqa: F811
    """The units fit and the number looks right, a hundred times too small."""
    twice = {**COFFEE, "lines": [*COFFEE["lines"], line], "answer": answer}
    model = play(_calls("open_estimate", twice), _calls("open_estimate", COFFEE))
    table.say("赌一把")

    assert [row["content"].startswith("【見積もりの図面：書けなかった】") for row in model.asked[-1]["messages"] if row["role"] == "tool"] == [True, False]
    assert table.sheet()["unit"] == "公斤"


def test_a_number_is_whole_and_in_the_unit_that_stands_beside_it(table, play):  # noqa: F811
    metro = {"question": "这条线一天拉多少人", "unit": "万人", "my_guess": 100, "answer": "列数 * 每列坐多少",
             "lines": [{"name": "列数", "unit": "列"}, {"name": "每列坐多少", "unit": "千人/列", "value": 1.4}]}
    play(_calls("open_estimate", metro), SPOKEN, _calls("change_estimate", {"sheet": 1, "lines": [{"name": "每列坐多少", "unit": "万人/列", "value": 0.1}]}))
    table.say("赌一把")
    sheet = table.move("guess", value=300000)
    assert (sheet["unit"], sheet["guess"]["her"], sheet["lines"][1]["value"], sheet["lines"][1]["unit"]) == ("人", 1000000, 1400, "人/列")
    table.move("set", "列数", 300)
    table.say("有那么多吗")
    assert table.sheet()["lines"][1]["value"] == 1000


def test_every_line_bears_on_the_answer(table, play):  # noqa: F811
    idle = {**COFFEE, "lines": [*COFFEE["lines"], {"name": "你猜几公斤", "unit": "公斤"}]}
    by_weight = {"sheet": 1, "lines": [{"name": "一袋多重", "unit": "克/袋", "value": 250}, {"name": "一年几袋", "unit": "袋", "value": 20}], "answer": "一袋多重 * 一年几袋"}
    model = play(_calls("open_estimate", idle), _calls("open_estimate", COFFEE), SPOKEN, _calls("change_estimate", by_weight))
    table.say("赌一把")
    assert "你猜几公斤" in next(row["content"] for row in model.asked[-1]["messages"] if row["role"] == "tool")
    table.move("guess", value=9)
    table.say("换个算法呢")
    assert [line["name"] for line in table.move("accept")["lines"]] == ["一袋多重", "一年几袋"]


def test_undo_takes_back_the_last_figure_but_never_a_guess(table, play):  # noqa: F811
    play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    table.move("set", "一天几杯", 2)
    table.move("set", "一杯多少豆", 18)

    assert table.move("undo")["lines"][1]["other"] is None
    sheet = table.move("undo")
    assert (sheet["lines"][0]["value"], sheet["result"]["waiting"], sheet["undo"]) == (None, True, None)
    assert table.move("undo", status=422)["detail"]["why"] == "nothing_to_undo"


def test_a_question_of_the_persons_own_begins_on_an_empty_sheet(table, play):  # noqa: F811
    opened = table.ask("POST", body={"question": "这辈子走过的路能绕地球几圈"}, status=201)
    assert (opened["question"], opened["lines"], opened["her_guess_down"]) == ("这辈子走过的路能绕地球几圈", [], False)
    assert table.move("guess", value=2, status=422)["detail"]["why"] == "not_laid_out"
    model = play(_calls("open_estimate", {**COFFEE, "sheet": 1, "question": "换掉的问题"}))
    table.show()

    assert opened["question"] in _heard(model, 0)
    sheet = table.move("guess", value=2)
    assert (sheet["question"], sheet["no"], sheet["guess"]) == (opened["question"], 1, {"you": 2, "her": 11})


def test_moves_left_out_of_a_message_reach_her_with_a_later_one(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    assert table.move("hold")["held"] is True
    table.say("晚饭吃什么")
    assert "相手 9" not in json.dumps(model.asked[-1]["messages"], ensure_ascii=False)
    assert table.sheet()["untold"]

    table.move("set", "一天几杯", 2)
    assert table.sheet()["held"] is False
    table.say("好了")
    assert "相手 9" in _heard(model) and table.sheet()["untold"] == []


def test_small_talk_carries_nothing_and_old_notes_stay_word_for_word(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    table.say("扣好了")
    noted = _heard(model)
    table.say("今天好冷")

    assert "図面" not in _heard(model)
    assert noted in [row["content"] for row in model.asked[-1]["messages"]]


def test_showing_the_sheet_needs_no_words(table, play):  # noqa: F811
    model = play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    frames = table.show()

    assert frames[-1]["type"] == "turn.completed"
    assert "予想を伏せて出した" in _heard(model)
    shown = [row for row in table.rows() if row["role"] == "user"][-1]
    assert shown["content"] == "" and len(shown["showed"][0]["moves"]) == 1


def test_going_back_takes_her_hand_off_the_sheet_and_the_persons_becomes_unsaid(table, play):  # noqa: F811
    play(_calls("open_estimate", COFFEE), SPOKEN, SPOKEN,
         _calls("change_estimate", {"sheet": 1, "lines": [{"name": "一天几杯", "unit": "杯/天", "value": 3}]}))
    table.say("赌一把")
    table.move("guess", value=9)
    table.say("扣好了")
    table.move("set", "一天几杯", 2)
    table.say("两杯")
    assert table.sheet()["lines"][0]["other"] == 3
    rows = table.rows()

    def back_to(row: dict) -> None:
        answer = table.client.post(f"/api/conversations/{table.id}/truncate", params={"session_id": table.session, "worldline": "steins_gate"},
                                   json={"from_message_id": row["id"], "expected_last_message_id": table.rows()[-1]["id"]})
        assert answer.status_code == 200, answer.text

    back_to(rows[4])
    sheet = table.sheet()
    assert (sheet["lines"][0]["value"], sheet["lines"][0]["other"], len(sheet["untold"])) == (2, None, 1)
    back_to(rows[0])
    assert table.desk()["estimates"] == []


def test_a_sheet_comes_along_into_another_conversation(app_client, table, play):  # noqa: F811
    play(_calls("open_estimate", COFFEE))
    table.say("赌一把")
    table.move("guess", value=9)
    table.move("set", "一天几杯", 2)
    table.say("好了")

    other = Table(app_client)
    other.session = table.session
    other.id = app_client.post("/api/conversations", json={"session_id": table.session}).json()["id"]
    on_shelf, = other.desk()["shelf"]
    assert (on_shelf["question"], other.desk()["score"]) == (COFFEE["question"], {"you": 1, "her": 0})
    other.ask("POST", body={"from": {key: on_shelf[key] for key in ("conversation_id", "estimate_id")}}, status=201)
    assert other.sheet()["result"]["answer"] == {"you": 6, "her": 6}
    assert (other.desk()["shelf"], other.desk()["score"]) == ([], {"you": 1, "her": 0})

    model = play()
    other.say("昨天这张还在")
    assert "また机に出した" in _heard(model) and "予想を伏せて出した" not in _heard(model)


def test_forgetting_a_conversation_leaves_nothing_of_its_sheets(table, play):  # noqa: F811
    table.ask("POST", body={"question": "只有我知道的问题"}, status=201)
    play()
    table.say("看这个")
    answer = table.client.post(f"/api/conversations/{table.id}/forget", json={"forget_long_term": False},
                               params={"session_id": table.session, "worldline": "steins_gate"})
    assert answer.status_code == 200, answer.text
    assert table.desk()["estimates"] == []
