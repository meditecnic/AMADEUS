"""Trial branch only, never for main: the installed trial copy opens with three working sheets left half way.

They were played with the real model and are stored as they came (trial_table.json: rows of the history database). A library
that already exists is left alone.
"""

import json
import os
from pathlib import Path

from app.db import get_db

_TABLES = ("conversations", "messages", "message_sheets", "estimate_moves", "estimate_notes")


async def lay() -> None:
    if os.environ.get("AMADEUS_TRIAL") != "table":
        return
    rows = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
    db = await get_db("steins_gate", "history")
    try:
        for table in _TABLES:
            for row in rows[table]:
                await db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
        await db.commit()
    finally:
        await db.close()
