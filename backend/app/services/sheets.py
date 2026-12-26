"""Sheets handed over with a reply: kept beside its message, numbered through the conversation, erased with it.

A lookup's sources are a footnote to the reply, so they are numbered apart from the sheets she draws.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from pydantic_core import from_json

from app.db import get_db, normalize_worldline
from app.services import estimates


DRAWN_HEADER = "【図面：机に出した】"
_SPEAK = (
    "相手の画面にもう見えているので、中身を読み上げない。画面を閉じて耳だけで聞いても通じるように、"
    "自然な日本語の話し言葉で二〜四文だけ話す。並べ立てず、一番引っかかった一点を自分で選んで切り込む。"
    "一文に数値を三つ以上並べない。コマンド名・記号・変数名は口に出さない。"
    "通貨の「元」を「円」に変えない。相手や図面の中国語の言葉をそのまま口にせず、日本で普通に言う言葉に直す"
    "（例：报价单は見積書、快递は宅配便、方案甲はA案）。人や会社の名前で直せないものは「一つ目の会社」のように言う。"
)
NOT_DRAWN_HEADER = "【図面：出せなかった】"
_NOT_DRAWN = {
    "bad_arguments": "引数を読み取れなかった。短くまとめて、もう一度出す。",
    "empty": "中身が空だった。content か copy のどちらかを入れて、もう一度出す。",
    "passage_not_found": "その書き出しと末尾の文章が、相手の発言の中に見つからなかった。原文どおりの文字で、もう一度指定する。",
}


SHOWN_AGAIN_HEADER = "[桌上已有的图纸，是你之前画的，不是用户的话]"
# A passage named without its last stop or bracket still ends with it.
_CLOSING = re.compile(r"[。！？!?.」』）)】”’\"]+")


# A sheet lies open before her for this many of the person's messages after she drew it. Later she knows its title and
# takes it up with read_sheet: small talk no longer carries every page along.
LIES_OPEN = 2
_READ_AGAIN = "【図面{no}「{title}」：手に取った】\n{text}"
_NO_SUCH_SHEET = "【図面：見つからない】その番号の図面はない。"

# Not a sheet to look at: it stays with a reply that was given with old lines about a file or a page at hand.
RECALLED = {"kind": "recalled"}
# These are numbered each by themselves; the pages she drew and the sheets both work on share one row of numbers.
APART = ("sources", RECALLED["kind"])


class SheetRefused(ValueError):
    pass


def new_id() -> str:
    return uuid.uuid4().hex


def written_so_far(arguments: str) -> dict[str, Any] | None:
    """The sheet a call is still writing, or None while there is nothing to show."""
    try:
        found = from_json(arguments, allow_partial="trailing-strings")
    except ValueError:
        return None
    text = found.get("content") if isinstance(found, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    return {"kind": "text", "title": str(found.get("title") or "").strip(), "text": text, "original": False,
            "drawing": True}


def copied_passage(first: str, last: str, said: list[str]) -> str:
    """The person's own words from ``first`` to ``last``, newest message first."""
    for text in reversed(said):
        start = text.find(first)
        end = text.find(last, start) if start >= 0 else -1
        if end >= 0:
            end += len(last)
            closing = _CLOSING.match(text, end)
            return text[start:closing.end() if closing else end]
    raise SheetRefused("passage_not_found")


def draw(arguments: dict[str, Any] | None, said: list[str]) -> dict[str, Any]:
    if arguments is None:
        raise SheetRefused("bad_arguments")
    title = str(arguments.get("title") or "").strip()
    passage = arguments.get("copy")
    if isinstance(passage, dict) and passage.get("first") and passage.get("last"):
        text = copied_passage(str(passage["first"]).strip(), str(passage["last"]).strip(), said)
        return {"kind": "text", "title": title, "text": text, "original": True}
    text = str(arguments.get("content") or "").strip()
    if not text:
        raise SheetRefused("empty")
    return {"kind": "text", "title": title, "text": text, "original": False}


def drawn_text(sheet: dict[str, Any]) -> str:
    return f"{DRAWN_HEADER}「{sheet['title']}」\n{_SPEAK}"


def not_drawn_text(code: str) -> str:
    return f"{NOT_DRAWN_HEADER}{_NOT_DRAWN[code]}"


async def last_number(worldline: str, conversation_id: str) -> int:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        return await _last_number(db, conversation_id)
    finally:
        await db.close()


async def _last_number(db, conversation_id: str, series: str = "text") -> int:
    if series in APART:
        row = await (await db.execute(
            "SELECT COALESCE(MAX(no), 0) FROM message_sheets WHERE conversation_id=? AND kind=?", (conversation_id, series),
        )).fetchone()
        return int(row[0])
    row = await (await db.execute(
        "SELECT COALESCE(MAX(no), 0) FROM message_sheets WHERE conversation_id=? AND kind NOT IN (?,?)",
        (conversation_id, *APART),
    )).fetchone()
    return max(int(row[0]), await estimates.last_number(db, conversation_id))


async def insert_sheets(db, session_id, conversation_id, message_id, sheets):
    """Store them with their message; returns those that are shown."""
    numbers: dict[str, int] = {}
    stored = []
    for sheet in sheets:
        series = sheet["kind"] if sheet["kind"] in APART else "text"
        if series not in numbers:
            numbers[series] = await _last_number(db, conversation_id, series)
        # A working sheet keeps the number it was laid down with, however often she writes on it.
        number = sheet["no"] if sheet["kind"] == estimates.KIND else numbers[series] + 1
        numbers[series] = max(numbers[series], number)
        item = {"id": new_id(), **sheet, "no": number}
        await db.execute(
            "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
            "VALUES(?,?,?,?,?,?,?)",
            (item["id"], session_id, conversation_id, int(message_id), number, item["kind"],
             json.dumps(item, ensure_ascii=False)),
        )
        if item["kind"] != RECALLED["kind"]:
            stored.append(item)
    return stored


async def for_conversation(worldline: str, conversation_id: str) -> dict[int, list[dict[str, Any]]]:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute(
            "SELECT message_id, payload FROM message_sheets WHERE conversation_id=? AND kind!=? ORDER BY no",
            (conversation_id, RECALLED["kind"]),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["message_id"]), []).append(outward(json.loads(row["payload"])))
    return grouped


def outward(sheet: dict[str, Any]) -> dict[str, Any]:
    """A sheet as it leaves the backend: of a working sheet only which moves are hers, for her number may lie face down."""
    if sheet.get("kind") != estimates.KIND:
        return sheet
    return {**{key: sheet[key] for key in ("id", "kind", "no", "title", "estimate_id")}, "moves": [move["at"] for move in sheet["moves"]]}


async def with_drawn_sheets(history: list[dict[str, Any]], worldline: str, conversation_id: str) -> list[dict[str, Any]]:
    """The history to send, with each sheet she drew put in front of the user's next words.

    Her reply only speaks of it, and what the user says next is often about what it shows.
    """
    rows = await for_conversation(worldline, conversation_id)
    drawn = {message_id: [sheet for sheet in sheets if sheet.get("kind") == "text"] for message_id, sheets in rows.items()}
    still_to_come = sum(row.get("role") == "user" for row in history)
    sent, waiting = [], []
    for row in history:
        if row.get("role") == "assistant":
            waiting += drawn.get(row.get("id") or 0, [])
        elif row.get("role") == "user":
            if waiting:
                blocks = [_shown_again(sheet, still_to_come <= LIES_OPEN) for sheet in waiting]
                row = {**row, "content": "\n\n".join([SHOWN_AGAIN_HEADER, *blocks, str(row.get("content") or "")])}
                waiting = []
            still_to_come -= 1
        sent.append(row)
    return sent


async def any_drawn(worldline: str, conversation_id: str) -> bool:
    return any(sheet.get("kind") == "text" for sheets in (await for_conversation(worldline, conversation_id)).values() for sheet in sheets)


async def read_again(worldline: str, conversation_id: str, number: Any) -> str:
    for drawn in (await for_conversation(worldline, conversation_id)).values():
        for sheet in drawn:
            if sheet.get("kind") == "text" and sheet["no"] == number:
                return _READ_AGAIN.format(**sheet)
    return _NO_SUCH_SHEET


def _shown_again(sheet: dict[str, Any], full: bool) -> str:
    title = sheet["title"].replace('"', "'")
    opening = f'<sheet no="{sheet["no"]}" title="{title}"'
    return f"{opening}>\n{sheet['text']}\n</sheet>" if full else f"{opening} />"
