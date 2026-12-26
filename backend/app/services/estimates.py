"""Working sheets: a question both guess at, face down, and then take apart line by line.

A sheet is nothing but the moves made on it. Hers lie in `message_sheets` with the reply they came with, so they go when it
goes; the person's lie in `estimate_moves`. Everything else is read from the moves in order: the lines, where the two
disagree, what it comes to on either's figures, who is nearer. Nobody announces a result, she least of all.

She knows the person's moves only once they went out with a message (`told_in`). A guess is locked when it is laid down;
the number is shown to the other only when both are.
"""

from __future__ import annotations

from collections.abc import Collection
import json
import time
from typing import Any
import uuid

from app.db import get_db, normalize_worldline
from app.domain.working import MAX_LINES, Stopped, bare_number, hangs_on, nearer, unit, without_many, work_out


KIND = "estimate"
HERS = "her"
YOURS = "you"
_LONGEST_QUESTION = 60
_LONGEST_NAME = 16
_LONGEST_UNIT = 12


class MoveRefused(ValueError):
    pass


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1e18:
        raise MoveRefused("not_a_number")
    return float(value)


def _words(value: Any, longest: int, code: str) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > longest:
        raise MoveRefused(code)
    return text


# ---------- what the moves come to ----------


class Sheet:
    """One sheet as it lies after some of its moves."""

    def __init__(self):
        self.question = self.unit = self.formula = ""
        self.lines: dict[str, dict[str, Any]] = {}
        self.offer: dict[str, Any] | None = None
        self.guess: dict[str, float | None] = {YOURS: None, HERS: None}
        self.void = False

    def play(self, move: dict[str, Any]) -> None:
        by, act = move["by"], move["act"]
        if act == "open":
            self.question = move["question"]
        elif act == "guess":
            self.guess[by] = move["value"]
        elif act == "frame":
            self.unit, self.formula = move["unit"], move["answer"]
            self.lines = {line["name"]: self._line(line) for line in move["lines"]}
        elif act == "offer":
            self.offer = {"answer": move["answer"], "lines": move["lines"]}
        elif act in ("accept", "decline"):
            if act == "accept" and self.offer:
                self.formula = self.offer["answer"]
                for line in self.offer["lines"]:
                    self.lines.setdefault(line["name"], self._line(line))
                used = hangs_on(self.formula, list(self.lines))
                self.lines = {name: line for name, line in self.lines.items() if name in used}
            self.offer = None
        elif act == "void":
            self.void = True
        elif act == "bring":
            pass
        elif move["name"] in self.lines:
            self._on_line(self.lines[move["name"]], by, act, move.get("value"))

    @staticmethod
    def _line(line: dict[str, Any]) -> dict[str, Any]:
        return {"unit": line["unit"], "value": line["value"], "by": HERS if line["value"] is not None else None,
                "measured": False, "other": None}

    @staticmethod
    def _on_line(line: dict[str, Any], by: str, act: str, value: float | None) -> None:
        if act == "agree":
            if line["other"] is not None and line["by"] == by:
                line.update(value=line["other"], by=HERS if by == YOURS else YOURS, measured=False)
            line["other"] = None
        elif act == "measure":
            line.update(value=value, by=by, measured=True, other=None)
        elif line["value"] is None or line["by"] == by:
            line.update(value=value, by=by, measured=False)
        else:
            line["other"] = value
        if line["other"] == line["value"]:
            line["other"] = None

    def _figures(self, whose: str) -> tuple[str, dict[str, tuple[float | None, str]]]:
        lines = {
            name: (line["value"] if line["other"] is None or line["by"] == whose else line["other"], line["unit"])
            for name, line in self.lines.items()
        }
        if whose == HERS and self.offer:
            for line in self.offer["lines"]:
                lines.setdefault(line["name"], (line["value"], line["unit"]))
            return self.offer["answer"], lines
        return self.formula, lines

    def comes_to(self, whose: str) -> float:
        formula, lines = self._figures(whose)
        if not formula:
            raise Stopped("还没有拆开", waiting=True)
        return work_out(formula, lines, self.unit)

    def result(self) -> dict[str, Any]:
        """What it comes to on either's figures, and who is nearer there."""
        found: dict[str, Any] = {"answer": {}, "nearer": {}, "stopped": None, "waiting": False}
        for whose in (YOURS, HERS):
            try:
                answer = found["answer"][whose] = self.comes_to(whose)
            except Stopped as stopped:
                found.update(stopped=str(stopped), waiting=stopped.waiting)
                continue
            yours, hers = self.guess[YOURS], self.guess[HERS]
            if yours is not None and hers is not None and not self.void:
                found["nearer"][whose] = nearer(yours, hers, answer)
        if found["stopped"]:
            found["answer"], found["nearer"] = {}, {}
        return found

    @property
    def both_guessed(self) -> bool:
        return None not in self.guess.values()


def _standing(moves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The moves that hold: without those taken back."""
    back = {move["of"] for move in moves if move["act"] == "undo"}
    return [move for move in moves if move["act"] != "undo" and move["at"] not in back]


def lay(moves: list[dict[str, Any]]) -> Sheet:
    sheet = Sheet()
    for move in _standing(moves):
        sheet.play(move)
    return sheet


_FINAL = {"open", "bring", "guess", "frame", "void"}


def _last_undoable(moves: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((move for move in reversed(_standing(moves)) if move["by"] == YOURS and move["act"] not in _FINAL), None)


def _shown(value: float) -> str:
    return f"{value:.4g}" if value < 1e4 else f"{value / 1e4:.4g}万" if value < 1e8 else f"{value / 1e8:.4g}亿"


def view(estimate: dict[str, Any]) -> dict[str, Any]:
    """The sheet for the person's screen: her number stays face down until theirs is locked."""
    moves = estimate["moves"]
    sheet = lay(moves)
    hidden = sheet.guess[YOURS] is None and not sheet.void
    trail, before = [], Sheet()
    for move in _standing(moves):
        was = {name: line["value"] if line["other"] is None else line["other"] for name, line in before.lines.items()}
        before.play(move)
        step = {"at": move["at"], "by": move["by"], "act": move["act"], "name": move.get("name"), "from": was.get(move.get("name") or ""),
                "to": None if move["act"] == "guess" else move.get("value"), "answer": {}}
        if not hidden:
            step["answer"] = before.result()["answer"]
        trail.append(step)
    last = _last_undoable(moves)
    return {
        "id": estimate["id"], "no": estimate["no"], "question": sheet.question, "unit": sheet.unit,
        "formula": "" if hidden else sheet.formula,
        "lines": [] if hidden else [{"name": name, **line} for name, line in sheet.lines.items()],
        "offer": None if hidden else sheet.offer,
        "guess": {YOURS: sheet.guess[YOURS], HERS: None if hidden else sheet.guess[HERS]},
        "her_guess_down": sheet.guess[HERS] is not None,
        "void": sheet.void,
        "result": {"answer": {}, "nearer": {}, "stopped": None, "waiting": True} if hidden else sheet.result(),
        "trail": trail,
        "undo": last["at"] if last else None,
        "untold": [move["at"] for move in untold(moves)],
        "held": bool(untold(moves)) and not _goes_along(moves),
    }


# ---------- keeping them ----------


# What a running reply has done to a sheet and not stored yet: worldline, conversation → moves by sheet.
_running: dict[tuple[str, str], list[dict[str, Any]]] = {}


def running(worldline: str, conversation_id: str, items: list[dict[str, Any]] | None) -> None:
    """Lay the moves of the reply being written over the stored ones, or with None take them off again."""
    key = (normalize_worldline(worldline), conversation_id)
    if items:
        _running[key] = items
    else:
        _running.pop(key, None)


async def on_desk(worldline: str, conversation_id: str, *, without_reply: int | None = None) -> list[dict[str, Any]]:
    """The conversation's sheets by number, each with its moves in order. `without_reply` leaves out what a reply about
    to be replaced did to them."""
    worldline = normalize_worldline(worldline)
    db = await get_db(worldline, "history")
    try:
        hers = await (await db.execute(
            "SELECT payload FROM message_sheets WHERE conversation_id=? AND kind=? AND message_id IS NOT ?",
            (conversation_id, KIND, without_reply),
        )).fetchall()
        yours = await (await db.execute(
            "SELECT estimate_id, no, payload, held, told_in FROM estimate_moves WHERE conversation_id=?", (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    found: dict[str, dict[str, Any]] = {}
    items = {item["id"]: item for item in [*(json.loads(row["payload"]) for row in hers), *_running.get((worldline, conversation_id), [])]}
    for item in items.values():
        found.setdefault(item["estimate_id"], {"id": item["estimate_id"], "no": item["no"], "moves": []})["moves"] += item["moves"]
    for row in yours:
        found.setdefault(row["estimate_id"], {"id": row["estimate_id"], "no": row["no"], "moves": []})["moves"].append(
            {**json.loads(row["payload"]), "told": row["told_in"] is not None or bool(json.loads(row["payload"]).get("told")), "held": bool(row["held"])})
    for estimate in found.values():
        estimate["moves"].sort(key=lambda move: move["at"])
    # A sheet whose opening went with an erased reply is gone.
    return sorted((one for one in found.values() if any(move["act"] == "open" for move in one["moves"])), key=lambda one: one["no"])


async def last_number(db, conversation_id: str) -> int:
    row = await (await db.execute("SELECT COALESCE(MAX(no), 0) FROM estimate_moves WHERE conversation_id=?", (conversation_id,))).fetchone()
    return int(row[0])


def next_time(moves: list[dict[str, Any]]) -> int:
    """Milliseconds, and always after what lies there already, whatever the clock does."""
    return max(int(time.time() * 1000), *(move["at"] + 1 for move in moves), 1)


async def store(worldline: str, session_id: str, conversation_id: str, estimate_id: str, no: int, moves: list[dict[str, Any]]) -> None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        await db.executemany(
            "INSERT INTO estimate_moves(estimate_id,session_id,conversation_id,no,payload) VALUES(?,?,?,?,?)",
            [(estimate_id, session_id, conversation_id, no, json.dumps(move, ensure_ascii=False)) for move in moves],
        )
        await db.commit()
    finally:
        await db.close()


async def showed(worldline: str, conversation_id: str) -> dict[int, list[dict[str, Any]]]:
    """By message of the person: the sheets it took along, and which of their moves she learned of by it."""
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute(
            "SELECT told_in, estimate_id, payload FROM estimate_moves WHERE conversation_id=? AND told_in IS NOT NULL ORDER BY id",
            (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    found: dict[int, dict[str, list[int]]] = {}
    for row in rows:
        move = json.loads(row["payload"])
        if move["by"] == YOURS and not move.get("told"):
            found.setdefault(row["told_in"], {}).setdefault(row["estimate_id"], []).append(move["at"])
    return {message: [{"estimate_id": one, "moves": moves} for one, moves in sheets.items()] for message, sheets in found.items()}


async def desk_view(session_id: str, worldline: str, identity_mode: str, conversation_id: str) -> dict[str, Any]:
    """What `estimate_desk` in the contract describes."""
    worldline = normalize_worldline(worldline)
    here = await on_desk(worldline, conversation_id)
    db = await get_db(worldline, "history")
    try:
        others = [row["id"] for row in await (await db.execute(
            """SELECT id FROM conversations WHERE session_id=? AND identity_mode=? AND id<>? AND id IN (
                 SELECT conversation_id FROM estimate_moves UNION SELECT conversation_id FROM message_sheets WHERE kind=?)""",
            (session_id, identity_mode, conversation_id, KIND),
        )).fetchall()]
    finally:
        await db.close()
    elsewhere = [(other, estimate) for other in others for estimate in await on_desk(worldline, other)]
    # Of a sheet and the copies taken along, only the one touched last counts.
    latest: dict[str, dict[str, Any]] = {}
    for estimate in [*here, *(estimate for _, estimate in elsewhere)]:
        first = _origin(estimate)
        if first not in latest or estimate["moves"][-1]["at"] > latest[first]["moves"][-1]["at"]:
            latest[first] = estimate
    won = [settled(estimate) for estimate in latest.values()]
    taken = {_origin(estimate) for estimate in here}
    shelf = [
        {"conversation_id": other, "estimate_id": estimate["id"], "question": lay(estimate["moves"]).question,
         "at": estimate["moves"][-1]["at"]}
        for other, estimate in elsewhere if _origin(estimate) not in taken and latest[_origin(estimate)] is estimate
    ]
    return {"estimates": [view(estimate) for estimate in here],
            "shelf": sorted(shelf, key=lambda one: -one["at"]),
            "score": {who: won.count(who) for who in (YOURS, HERS)}}


def _origin(estimate: dict[str, Any]) -> str:
    return next((move["root"] for move in estimate["moves"] if move["act"] == "bring"), estimate["id"])


def settled(estimate: dict[str, Any]) -> str | None:
    """Who has won, when it no longer hangs on whose figures are taken."""
    near = lay(estimate["moves"]).result()["nearer"]
    return near[YOURS] if near and near[YOURS] == near[HERS] else None


def taken_along(estimate: dict[str, Any]) -> list[dict[str, Any]]:
    """The moves of a copy for another conversation. She knows of what she was told before, and of being shown it again."""
    kept = [{key: value for key, value in move.items() if key != "held"} for move in estimate["moves"] if move["act"] != "bring"]
    return [*kept, {"by": YOURS, "act": "bring", "at": next_time(kept), "root": _origin(estimate)}]


async def drop_orphans(db, conversation_id: str, *, everything: bool = False) -> None:
    """After messages were erased: the person's moves on a sheet that went with them go too."""
    await db.execute(
        """DELETE FROM estimate_moves WHERE conversation_id=? AND (? OR estimate_id NOT IN (
             SELECT estimate_id FROM estimate_moves WHERE conversation_id=? AND json_extract(payload,'$.act')='open'
             UNION SELECT json_extract(payload,'$.estimate_id') FROM message_sheets
               WHERE conversation_id=? AND kind=? AND EXISTS(
                 SELECT 1 FROM json_each(payload,'$.moves') WHERE json_extract(value,'$.act')='open')))""",
        (conversation_id, everything, conversation_id, conversation_id, KIND),
    )


# ---------- the person's hand ----------


def your_move(estimate: dict[str, Any], asked: dict[str, Any]) -> dict[str, Any]:
    """The move the person asks for, or a refusal."""
    moves, act = estimate["moves"], asked.get("act")
    sheet = lay(moves)
    move: dict[str, Any] = {"by": YOURS, "act": act, "at": next_time(moves)}
    if act == "undo":
        last = _last_undoable(moves)
        if last is None:
            raise MoveRefused("nothing_to_undo")
        return {**move, "of": last["at"]}
    if sheet.void:
        raise MoveRefused("void")
    if act == "void":
        if not sheet.both_guessed:
            raise MoveRefused("not_yet")
        return move
    if act == "guess":
        if not sheet.unit:
            raise MoveRefused("not_laid_out")
        if sheet.guess[YOURS] is not None:
            raise MoveRefused("locked")
        return {**move, "value": _number(asked.get("value"))}
    if sheet.guess[YOURS] is None:
        raise MoveRefused("guess_first")
    if act in ("accept", "decline"):
        if sheet.offer is None:
            raise MoveRefused("no_offer")
        return move
    line = sheet.lines.get(str(asked.get("name")))
    if act not in ("set", "measure", "agree") or line is None:
        raise MoveRefused("no_such_line")
    move["name"] = asked["name"]
    if act == "agree":
        if line["other"] is None:
            raise MoveRefused("nothing_to_agree")
        return move
    return {**move, "value": _number(asked.get("value"))}


def opening(question: Any) -> dict[str, Any]:
    return {"by": YOURS, "act": "open", "at": next_time([]), "question": _words(question, _LONGEST_QUESTION, "question")}


# ---------- her hand ----------


def _her_lines(rows: Any, *, known: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            raise MoveRefused("bad_line")
        name = _words(row.get("name"), _LONGEST_NAME, "bad_line")
        there = (known or {}).get(name, {}).get("unit")
        times, of = without_many(str(row.get("unit") or there or ""))
        if len(of) > _LONGEST_UNIT or any(name == line["name"] for line in lines):
            raise MoveRefused("bad_line")
        if there is not None:
            if unit(of).of != unit(there).of:
                raise MoveRefused(f"other_unit: {name}")
            times, of = times * unit(of).size / unit(there).size, there
        value = row.get("value")
        lines.append({"name": name, "unit": of, "value": None if value is None else _number(value) * times})
    return lines


def _checked(answer: str, wanted: str, lines: dict[str, tuple[float | None, str]], new: set[str]) -> None:
    """Empty lines count as one here: a unit that does not cancel is found now, not when the person fills them in."""
    try:
        work_out(answer, {name: (1.0 if value is None else value, of) for name, (value, of) in lines.items()}, wanted)
    except Stopped as stopped:
        if str(stopped) != "算出来不是一个正数":
            raise MoveRefused(f"answer: {stopped}") from None
    if (bare := bare_number(answer, list(lines))) is not None:
        raise MoveRefused(f"bare_number: {bare}")
    if idle := new - hangs_on(answer, list(lines)):
        raise MoveRefused(f"unused: {idle.pop()}")


def her_frame(asked: dict[str, Any], at: int, opened: Sheet | None = None) -> list[dict[str, Any]]:
    """Her laying out a new sheet, or the one the person opened with only a question on it."""
    moves: list[dict[str, Any]] = []
    if opened is None:
        moves.append({"act": "open", "question": _words(asked.get("question"), _LONGEST_QUESTION, "question")})
    lines = _her_lines(asked.get("lines"))
    if not 2 <= len(lines) <= MAX_LINES:
        raise MoveRefused("lines")
    if all(line["value"] is not None for line in lines):
        raise MoveRefused("no_empty_line")
    if all(line["value"] is None for line in lines):
        raise MoveRefused("nothing_of_hers")
    times, wanted = without_many(_words(asked.get("unit"), _LONGEST_UNIT, "unit"))
    answer = str(asked.get("answer") or "").strip()
    _checked(answer, wanted, {line["name"]: (line["value"], line["unit"]) for line in lines}, {line["name"] for line in lines})
    moves.append({"act": "guess", "value": _number(asked.get("my_guess")) * times})
    moves.append({"act": "frame", "unit": wanted, "answer": answer, "lines": lines})
    return [{"by": HERS, "at": at + place, **move} for place, move in enumerate(moves)]


def her_changes(sheet: Sheet, asked: dict[str, Any], at: int) -> list[dict[str, Any]]:
    """Her figure for a line, a way of working it out she would rather have, or giving in on a line."""
    if sheet.void:
        raise MoveRefused("void")
    moves: list[dict[str, Any]] = []
    for name in asked.get("agree") or []:
        line = sheet.lines.get(str(name))
        if line is None:
            raise MoveRefused(f"no_line: {name}")
        if line["other"] is not None:
            moves.append({"act": "agree", "name": str(name)})
    given = _her_lines(asked.get("lines"), known=sheet.lines)
    fresh = [line for line in given if line["name"] not in sheet.lines]
    for line in given:
        there = sheet.lines.get(line["name"])
        if there is None or line["value"] is None or line["value"] in (there["value"], there["other"]):
            continue
        if there["measured"]:
            raise MoveRefused(f"measured: {line['name']}")
        if there["value"] is None:
            raise MoveRefused(f"theirs_to_fill: {line['name']}")
        moves.append({"act": "set", "name": line["name"], "value": line["value"]})
    answer = str(asked.get("answer") or "").strip()
    if fresh or (answer and answer != sheet.formula):
        if len(sheet.lines) + len(fresh) > MAX_LINES:
            raise MoveRefused("lines")
        if not answer:
            raise MoveRefused("answer_missing")
        figures = {name: (line["value"], line["unit"]) for name, line in sheet.lines.items()}
        _checked(answer, sheet.unit, figures | {line["name"]: (line["value"], line["unit"]) for line in fresh}, {line["name"] for line in fresh})
        moves.append({"act": "offer", "answer": answer, "lines": fresh})
    if not moves:
        raise MoveRefused("nothing_changed")
    return [{"by": HERS, "at": at + place, **move} for place, move in enumerate(moves)]


def new_id() -> str:
    return uuid.uuid4().hex


# ---------- what she reads ----------


def told(moves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What she knows of: her own moves, and the person's once they went out with a message."""
    known = [move for move in moves if move["by"] == HERS or move.get("told")]
    # The question is on the sheet she is shown, whoever wrote it.
    return known if any(move["act"] == "open" for move in known) else [move for move in moves if move["act"] == "open" or move in known]


def untold(moves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [move for move in moves if move["by"] == YOURS and not move.get("told")]


def _goes_along(moves: list[dict[str, Any]]) -> bool:
    """Whether the person's next message takes their moves with it: not when they said to leave them out."""
    return any(not move.get("held") for move in untold(moves))


async def take_along(worldline: str, conversation_id: str, message_id: int) -> None:
    """Write down, for the message going out, how the sheets lie that changed since she last read them."""
    desk = await on_desk(worldline, conversation_id)
    if not desk:
        return
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        seen: dict[str, int] = {}
        for row in await (await db.execute("SELECT seen FROM estimate_notes WHERE conversation_id=?", (conversation_id,))).fetchall():
            for estimate_id, at in json.loads(row["seen"]).items():
                seen[estimate_id] = max(at, seen.get(estimate_id, 0))
        blocks, now_seen = [], {}
        for estimate in desk:
            fresh = {move["at"] for move in untold(estimate["moves"])} if _goes_along(estimate["moves"]) else set()
            moves = [{**move, "told": True} if move["at"] in fresh else move for move in estimate["moves"]]
            newest = max((move["at"] for move in moves if move["by"] == HERS or move.get("told")), default=0)
            if newest <= seen.get(estimate["id"], 0):
                continue
            blocks.append(describe({**estimate, "moves": moves}, fresh))
            now_seen[estimate["id"]] = newest
            if fresh:
                await db.execute("UPDATE estimate_moves SET told_in=? WHERE conversation_id=? AND estimate_id=? AND told_in IS NULL",
                                 (message_id, conversation_id, estimate["id"]))
        if blocks:
            await db.execute("INSERT OR REPLACE INTO estimate_notes(message_id,conversation_id,text,seen) VALUES(?,?,?,?)",
                             (message_id, conversation_id, "\n\n".join(blocks), json.dumps(now_seen)))
        await db.commit()
    finally:
        await db.close()


async def with_notes(history: list[dict[str, Any]], worldline: str, conversation_id: str) -> list[dict[str, Any]]:
    """The history to send, each message of the person after the sheets as they lay when it went out."""
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute("SELECT message_id, text FROM estimate_notes WHERE conversation_id=?", (conversation_id,))).fetchall()
    finally:
        await db.close()
    notes = {row["message_id"]: row["text"] for row in rows}
    return [
        {**row, "content": f"{NOTE_HEADER}\n{notes[row['id']]}\n{_BRIEFLY}\n\n{str(row.get('content') or '') or _NOTHING_SAID}"}
        if row.get("role") == "user" and row.get("id") in notes else row
        for row in history
    ]


async def hold(worldline: str, conversation_id: str, estimate_id: str, held: bool) -> None:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        await db.execute("UPDATE estimate_moves SET held=? WHERE conversation_id=? AND estimate_id=? AND told_in IS NULL",
                         (held, conversation_id, estimate_id))
        await db.commit()
    finally:
        await db.close()


_WHO = {YOURS: "相手", HERS: "あなた"}


def _said(move: dict[str, Any], sheet: Sheet, before: Sheet) -> str:
    """One of the person's moves, for her."""
    name, act = move.get("name"), move["act"]
    was = before.lines.get(name or "", {})
    if act == "guess":
        return "予想を伏せて出した"
    if act == "agree":
        return f"「{name}」はあなたの数を採った" if was.get("by") == YOURS else f"「{name}」の自分の数を引っこめた"
    if act == "measure":
        return f"「{name}」を実際に量った：{_shown(move['value'])}{was.get('unit', '')}"
    if act == "set":
        return f"「{name}」に {_shown(move['value'])}{was.get('unit', '')} と書いた"
    return {"accept": "あなたの組み立てを採った", "decline": "あなたの組み立ては採らなかった", "void": "この勝負を無効にした",
            "undo": "ひとつ前の手を戻した", "bring": "前に二人でやったこの図面を、また机に出した", "open": f"問いを書いた：{sheet.question}"}[act]


def describe(estimate: dict[str, Any], fresh: Collection[int] = frozenset()) -> str:
    """The sheet as she knows it, with what the person has just done to it."""
    moves = told(estimate["moves"])
    sheet = lay(moves)
    rows = [f"図面{estimate['no']}「{sheet.question}」"]
    before, news = Sheet(), []
    for move in moves:
        if move["at"] in fresh:
            news.append(_said(move, sheet, before))
        if move["act"] != "undo":
            before.play(move)
    if news:
        rows.append("相手がいま動かしたところ：" + "、".join(news))
    if not sheet.formula:
        rows.append("まだ問いだけ。open_estimate の sheet にこの番号を入れて組み立てると、二人で予想を伏せられる。")
        return "\n".join(rows)
    for name, line in sheet.lines.items():
        of = line["unit"]
        if line["value"] is None:
            rows.append(f"・{name}：空欄（相手が書く）")
        elif line["other"] is not None:
            rows.append(f"・{name}：{_WHO[line['by']]} {_shown(line['value'])}{of}／"
                        f"{_WHO[HERS if line['by'] == YOURS else YOURS]} {_shown(line['other'])}{of}（割れている）")
        else:
            rows.append(f"・{name}：{_shown(line['value'])}{of}（{'相手が量った' if line['measured'] else _WHO[line['by']] + 'の数'}）")
    rows.append(f"答え（{sheet.unit}）＝{sheet.formula}")
    if sheet.offer:
        rows.append(f"あなたの案（相手はまだ採っていない）＝{sheet.offer['answer']}")
    hers, yours = sheet.guess[HERS], sheet.guess[YOURS]
    if yours is not None and hers is not None:
        rows.append(f"予想：相手 {_shown(yours)}、あなた {_shown(hers)}（{sheet.unit}、もう変えられない）")
        rows.append(_standing_words(sheet))
    elif hers is not None:
        rows.append(f"あなたの予想は {_shown(hers)}{sheet.unit} で伏せてある。相手の予想はまだ。")
    if sheet.void:
        rows.append("この勝負は無効になった。")
    return "\n".join(rows)


def _standing_words(sheet: Sheet) -> str:
    result = sheet.result()
    if result["stopped"]:
        return f"まだ答えは出ない（{result['stopped']}）。"
    who = {YOURS: "相手の予想が近い", HERS: "あなたの予想が近い", "even": "引き分け"}
    answer, near = result["answer"], result["nearer"]
    if answer[YOURS] == answer[HERS]:
        return f"いまの答え：{_shown(answer[YOURS])}{sheet.unit}。" + (who[near[YOURS]] + "。" if near else "")
    said = f"いまの答え：相手の数なら {_shown(answer[YOURS])}{sheet.unit}、あなたの数なら {_shown(answer[HERS])}{sheet.unit}。"
    if not near:
        return said
    if near[YOURS] == near[HERS]:
        return said + "どちらの数でも" + who[near[YOURS]] + "。"
    return said + f"相手の数なら{who[near[YOURS]]}、あなたの数なら{who[near[HERS]]}。"


LAID_HEADER = "【見積もりの図面：机に出した】"
CHANGED_HEADER = "【見積もりの図面：書きこんだ】"
REFUSED_HEADER = "【見積もりの図面：書けなかった】"
NOTE_HEADER = "[桌上的图纸现在是这样，不是用户的话]"
_BRIEFLY = (
    "（相手が図面と関係のない話をしている時は、その話だけをして、図面のことも、予想や空欄がまだなことも言わない。"
    "図面の話は一〜二文、六十字くらいまで。どちらが近いかは上に書いてある通り。）"
)
_NOTHING_SAID = "（何も言わずに図面を見せた）"
_BEFORE_THEIRS = (
    "相手には問いだけが見えていて、あなたの予想は伏せてある。相手が予想を伏せるまで、あなたの予想の数も、"
    "中の行も、答えの見当も、口に出さない。一〜二文で、相手に先に予想を伏せるよう誘う。"
)
_AFTER = (
    "図面は相手の画面に見えているので読み上げない。どちらが近いかは図面が決めるので、上に書いてある通りに受け取る。"
    "引っかかる行を一つだけ選んで、自然な日本語の話し言葉で話す。一〜二文、六十字くらいまで。数値は一文に一つか二つ。"
)
_REFUSALS = {
    "question": "question は六十字以内で書く。",
    "unit": "unit に答えの単位を書く。",
    "lines": "行は二つから九つまで。",
    "no_empty_line": "答えの式に使う行のうち、相手が一番よく知っているか、見て確かめられるものを一つ選んで、その value を外す。行は足さない。",
    "nothing_of_hers": "全部が空欄では張り合いがない。自分の見立てを少なくとも一行には書く。",
    "bad_line": "行の名前は十六字以内で重ならないように、単位は短く書く。",
    "not_a_number": "数は正の数で書く。",
    "answer_missing": "行を足す時は、それを使った answer も書く。",
    "nothing_changed": "何も変わっていない。変えたい行の数か、譲る行の名前を書く。",
    "void": "この勝負は無効になっている。新しい図面を出す。",
    "no_sheet": "その番号の見積もりの図面はない。",
    "already_laid": "その図面にはもう行がある。change_estimate を使う。",
    "still_blank": "その図面にはまだ問いしかない。open_estimate の sheet に番号を入れて組み立てる。",
}


def refused_text(code: str) -> str:
    kind, _, rest = code.partition(": ")
    if kind == "answer":
        why = f"答えの式が成り立たない：{rest}。行の単位（例：杯/天、克/杯）か式を直して、もう一度出す。換算（365、1000 など）は書かなくてよい。"
    elif kind == "bare_number":
        why = (f"式の中に {rest} を直接書かない。単位の換算（%、365、7、1000 など）はもう済んでいるので、二重にかかって答えが狂う。"
               "消すか、本当に要る数なら単位のある行にする（例：一周工作 5 天/周）。")
    elif kind == "measured":
        why = f"「{rest}」は相手が実際に量った数なので、動かせない。"
    elif kind == "theirs_to_fill":
        why = f"「{rest}」は相手が書く空欄。先に書かない。"
    elif kind == "unused":
        why = f"「{rest}」が答えの式に入っていない。式に使うか、その行を消す。"
    elif kind == "other_unit":
        why = f"「{rest}」の単位が図面のものと違う。図面の単位で書く。"
    elif kind == "no_line":
        why = f"「{rest}」という行はない。"
    else:
        why = _REFUSALS.get(code, _REFUSALS["bad_line"])
    return f"{REFUSED_HEADER}{why}"


def laid_text(estimate: dict[str, Any], *, changed: bool) -> str:
    sheet = lay(told(estimate["moves"]))
    return "\n".join([CHANGED_HEADER if changed else LAID_HEADER, describe(estimate),
                      _AFTER if sheet.guess[YOURS] is not None and sheet.both_guessed else _BEFORE_THEIRS])
