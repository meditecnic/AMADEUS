"""One small thing two people went through, followed through the product: which parts of it does she still have?

    python trial/story.py

A picture is shown, she says what she would cut, they talk of dinner; a month later she hears whose hand it is and
changes her mind (`past/photo.json`), or does not (`past/photo-held.json`). Looking back is asked with words from the
first talk, which is all a person usually offers. No model is asked and nothing is spent.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "trial")]
FIRST, CHANGED, HELD, DINNER = "左下は切るわね", "それ、切っちゃだめ", "そこは切るわね", "カレーでしょ"


async def look(words: list[str], *, worldline: str = "steins_gate", identity: str = "self") -> str:
    from app.services.turn_tool_orchestrator import TurnExecutionRecord, execute_recall, recheck_recall, snapshot_from_session

    provider = SimpleNamespace(provider_id="deepseek", model_id="m")
    session = SimpleNamespace(session_id="trial", worldline=worldline, conversation_id="now", identity_mode=identity, revision=1,
                              content_epoch=1, provider_id="deepseek", model="m", erasure_pending=False)
    record = TurnExecutionRecord(snapshot=snapshot_from_session(session, provider), facts_complete=True, in_view_from=None)
    found = await execute_recall(record, session, provider, {"needs": ["那张照片最后怎么说的"], "words": words})
    return (await recheck_recall(record, session, provider, found)).text


async def told(name: str, *, photo: bool, subtitle: str | None = None):
    import world

    past = json.loads((ROOT / f"trial/past/{name}.json").read_text(encoding="utf-8"))
    for talked in past["talks"]:
        if not photo:
            talked.pop("photo", None)
        if subtitle and talked["day"]:
            talked["lines"][0][2] = subtitle
    os.environ["AMADEUS_DATA_DIR"] = tempfile.mkdtemp(prefix="story-")
    await world.live(past, 60, datetime.now().astimezone())


async def main() -> None:
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ.setdefault("AMADEUS_CREDENTIAL_BACKEND", "memory")
    rows = []

    await told("photo", photo=True)
    text = await look(["照片", "左下角"])
    rows += [("what she first said about the picture", FIRST in text), ("that she changed her mind later", CHANGED in text),
             ("what she said of dinner, after the picture", DINNER in await look(["咖喱", "晚饭"]))]
    await told("photo-held", photo=True)
    rows.append(("that she did not, in the past where she did not", HELD in await look(["照片", "左下角"])))
    await told("photo", photo=False)
    text = await look(["照片", "左下角"])
    rows += [("without a picture: what she first said", FIRST in text), ("without a picture: that she changed her mind", CHANGED in text)]
    await told("photo", photo=False, subtitle="等等，这里得保留。")
    rows.append(("the same, when the subtitle was worded differently", CHANGED in await look(["照片", "左下角", "裁"])))
    rows += [("nothing of it as someone else", FIRST not in await look(["左下角", "裁"], identity="okabe")),
             ("nothing of it on the other worldline", FIRST not in await look(["左下角", "裁"], worldline="beta"))]
    for what, kept in rows:
        print("yes" if kept else "NO ", what)


if __name__ == "__main__":
    asyncio.run(main())
