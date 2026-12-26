"""Small things two people went through, followed through the product: which parts of them does she still have?

    python trial/story.py

A picture is shown, she says what she would cut, they talk of dinner; a month later she hears whose hand it is and
changes her mind (`past/photo.json`), or does not (`past/photo-held.json`). Every other past with `asks` in it is
followed too: a plant, a trip that came to nothing, a bad joke, a film. Each stands once alone and once among two months
of other talk (`past/everyday.json`). Put another file there to follow another story. Looking back is asked with words
from the talk, which is all a person usually offers. No model is asked and nothing is spent.

What she needs is lost on her when too much else comes with it: among other talk, every look also counts the exchanges
handed over that belong to another story. More than ten are a NO.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import os
import re
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "trial")]
BESIDE = 10
FIRST, CHANGED, HELD, DINNER = "左下は切るわね", "それ、切っちゃだめ", "そこは切るわね", "カレーでしょ"


async def look(words: list[str], *, worldline: str = "steins_gate", identity: str = "self") -> str:
    from app.services.turn_tool_orchestrator import TurnExecutionRecord, execute_recall, recheck_recall, snapshot_from_session

    provider = SimpleNamespace(provider_id="deepseek", model_id="m")
    session = SimpleNamespace(session_id="trial", worldline=worldline, conversation_id="now", identity_mode=identity, revision=1,
                              content_epoch=1, provider_id="deepseek", model="m", erasure_pending=False)
    record = TurnExecutionRecord(snapshot=snapshot_from_session(session, provider), facts_complete=True, in_view_from=None)
    found = await execute_recall(record, session, provider, {"needs": ["那张照片最后怎么说的"], "words": words})
    return (await recheck_recall(record, session, provider, found)).text


def written(name: str) -> dict:
    return json.loads((ROOT / f"trial/past/{name}.json").read_text(encoding="utf-8"))


def beside(text: str) -> int:
    """How many exchanges of the other talk came along."""
    said = {part.rstrip() for part in re.findall(r"them: (.*?)(?: / you|$)", text, re.MULTILINE)}
    return sum(line[0] in said for talked in written("everyday")["talks"] for line in talked["lines"])


async def told(name: str, *, photo: bool = True, subtitle: str | None = None, among: bool = False) -> dict:
    import world

    past = written(name)
    for talked in past["talks"]:
        if not photo:
            talked.pop("photo", None)
        if subtitle and talked["day"]:
            talked["lines"][0][2] = subtitle
    if among:
        past["talks"] = sorted([*past["talks"], *written("everyday")["talks"]], key=lambda talked: (talked["day"], talked["at"]))
    os.environ["AMADEUS_DATA_DIR"] = tempfile.mkdtemp(prefix="story-")
    await world.live(past, 60, datetime.now().astimezone())
    return past


async def main() -> None:
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ.setdefault("AMADEUS_CREDENTIAL_BACKEND", "memory")
    rows = []
    others = []

    await told("photo", photo=True)
    text = await look(["照片", "左下角"])
    rows += [("what she first said about the picture", FIRST in text), ("that she changed her mind later", CHANGED in text),
             ("what she said of dinner, after the picture", DINNER in await look(["咖喱", "晚饭"])),
             ("that a picture was on the table then", "(with a picture)" in text and "(borrowed): " in text)]
    await told("photo-held", photo=True)
    rows.append(("that she did not, in the past where she did not", HELD in await look(["照片", "左下角"])))
    await told("photo", photo=False)
    text = await look(["照片", "左下角"])
    rows += [("without a picture: what she first said", FIRST in text), ("without a picture: that she changed her mind", CHANGED in text)]
    await told("photo", photo=False, subtitle="等等，这里得保留。")
    rows.append(("the same, when the subtitle was worded differently", CHANGED in await look(["照片", "左下角", "裁"])))
    rows += [("nothing of it as someone else", FIRST not in await look(["左下角", "裁"], identity="okabe")),
             ("nothing of it on the other worldline", FIRST not in await look(["左下角", "裁"], worldline="beta"))]
    await told("photo", among=True)
    text = await look(["照片", "左下角"])
    rows += [("among other talk: what she first said about the picture", FIRST in text),
             ("among other talk: that she changed her mind", CHANGED in text)]
    others.append(("photo", beside(text)))
    for path in sorted((ROOT / "trial/past").glob("*.json")):
        if "asks" not in written(path.stem):
            continue
        for among in (False, True):
            for ask in (await told(path.stem, among=among))["asks"]:
                text = await look(ask["words"])
                rows += [(f"{path.stem}{' among other talk' * among}: {what}", said in text) for what, said in ask["finds"].items()]
                if among:
                    others.append((f"{path.stem} ({', '.join(ask['words'])})", beside(text)))
    rows += [(f"{name} among other talk: {count} exchanges beside the point", count <= BESIDE) for name, count in others]
    total_beside = sum(count for _, count in others)
    rows.append((f"total among other talk: {total_beside} exchanges beside the point across {len(others)} looks",
                 total_beside <= BESIDE * len(others)))
    for what, kept in rows:
        print("yes" if kept else "NO ", what)


if __name__ == "__main__":
    asyncio.run(main())
