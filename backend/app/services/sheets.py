"""Sheets handed over with a reply: kept beside its message, numbered through the conversation, erased with it."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.db import get_db, normalize_worldline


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


# A passage named without its last stop or bracket still ends with it.
_CLOSING = re.compile(r"[。！？!?.」』）)】”’\"]+")


class SheetRefused(ValueError):
    pass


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


async def store(worldline: str, session_id: str, conversation_id: str, message_id: int,
                sheets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not sheets:
        return []
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        stored = await insert_sheets(db, session_id, conversation_id, message_id, sheets)
        await db.commit()
        return stored
    finally:
        await db.close()


async def insert_sheets(db, session_id, conversation_id, message_id, sheets):
    row = await (await db.execute(
        "SELECT COALESCE(MAX(no), 0) FROM message_sheets WHERE conversation_id=?", (conversation_id,),
    )).fetchone()
    number = int(row[0])
    stored = []
    for sheet in sheets:
        number += 1
        item = {"id": uuid.uuid4().hex, "no": number, **sheet}
        await db.execute(
            "INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
            "VALUES(?,?,?,?,?,?,?)",
            (item["id"], session_id, conversation_id, int(message_id), number, item["kind"],
             json.dumps(item, ensure_ascii=False)),
        )
        stored.append(item)
    return stored


async def for_conversation(worldline: str, conversation_id: str) -> dict[int, list[dict[str, Any]]]:
    db = await get_db(normalize_worldline(worldline), "history")
    try:
        rows = await (await db.execute(
            "SELECT message_id, payload FROM message_sheets WHERE conversation_id=? ORDER BY no",
            (conversation_id,),
        )).fetchall()
    finally:
        await db.close()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["message_id"]), []).append(json.loads(row["payload"]))
    return grouped
