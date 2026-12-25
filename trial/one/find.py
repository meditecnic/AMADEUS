"""Does she find the one right thing from before, and nothing when there is nothing?

    python trial/spend.py run trial/one/find.py LIBRARY first            two months of small talk around twelve pasts
    python trial/spend.py run trial/one/find.py LIBRARY first --year     a year of it
    ... --times 3     ask every line three times        ... --quiet FILE     other lines that should bring nothing

Asks the product's own `one_page.find`; nothing is answered. LIBRARY is made at the first run and used again. Every past has
a line that goes on with it and one that only shares a word. right: the page is from that past and nothing else. mixed: some
of it is from elsewhere. wrong: all of it is. missed: no page. For lines that go on with nothing: empty or false.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
PAST = HERE.parent / "past"
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / "backend")]


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pasts(name: str) -> list[dict]:
    """The stories of a set, each with its talks. One of trial/past has its days pulled apart, to lie among the others."""
    rows = read(HERE / f"{name}.json" if not name.endswith(".json") else Path(name))["stories"]
    for row in rows:
        if "past" in row:
            talks = read(PAST / f"{row['past']}.json")["talks"]
            days = sorted({talk["day"] for talk in talks})
            row["talks"] = [{**talk, "day": row["day"] + 9 * days.index(talk["day"])} for talk in talks]
    return rows


async def build(name: str, year: bool, recent: bool) -> None:
    import world

    around = [talk for filler in (("everyday", "year") if year else ("everyday",)) for talk in read(PAST / f"{filler}.json")["talks"]]
    talks = [talk for row in pasts(name) for talk in row["talks"]]
    later = max(talk["day"] for talk in around) - max(talk["day"] for talk in talks) if recent else 0
    talks = around + [{**talk, "day": talk["day"] * (6 if year and not recent else 1) + later} for talk in talks]
    talks.sort(key=lambda talk: (talk["day"], talk["at"]))
    now, today = datetime.now().astimezone(), talks[-1]["day"] + 1
    for talk in talks:
        hour, minute = map(int, talk["at"].split(":"))
        when = (now - timedelta(days=today - talk["day"])).replace(hour=hour, minute=minute, second=0, microsecond=0)
        await world.add(when, talk["lines"], photo=talk.get("photo"))


def asked(name: str, quiet: Path) -> list[tuple[str, str, dict]]:
    # A past with an empty `page` was told for what should not come back: its line is one that goes on with nothing.
    rows = [(kind if row.get("page", True) else "trap", row["id"], {"today": row[key]})
            for row in pasts(name) for kind, key in (("hit", "today"), ("trap", "trap"))]
    return rows + [("quiet", str(number), line) for number, line in enumerate(read(quiet)["lines"])]


async def main(args: argparse.Namespace) -> None:
    from app.db import get_db, init_db
    from app.services import one_page
    from app.services.memory_v11.recall import MemoryScope
    from app.services.provider_runtime import provider_registry

    await init_db()
    history = await get_db("steins_gate", "history")
    empty = await (await history.execute("SELECT 1 FROM messages LIMIT 1")).fetchone() is None
    await history.close()
    if empty:
        await build(args.set, args.year, args.recent)
    index = one_page.Indexer()
    while await index.step():
        pass
    if args.build:
        return
    scope = MemoryScope("trial", "steins_gate", "self")
    provider = provider_registry.snapshot("deepseek", args.model)
    if args.patience:
        one_page.PATIENCE_SECONDS = args.patience
    told = {row["id"]: {line[0] for talk in row["talks"] for line in talk["lines"]} for row in pasts(args.set)}
    gate, counts, waits, details = asyncio.Semaphore(args.at_once), Counter(), [], defaultdict(list)

    async def one(kind: str, name: str, line: dict) -> None:
        before = [{"role": role, "content": text} for said in line.get("before", []) for role, text in zip(("user", "assistant"), said, strict=True)]
        async with gate:
            started = time.monotonic()
            page = await one_page.find(scope, line["today"], conversation_id="", in_view_from=None, just_before=before,
                                       provider=provider, api_key=os.environ.get("DEEPSEEK_API_KEY") or "no-key")
            waits.append(time.monotonic() - started)
        said = [next(text.text for text in texts if text.role == "user") for texts in (await one_page._read(scope, page.exchanges)).values()] if page else []
        own = [text in told.get(name, ()) for text in said] if kind == "hit" else []
        verdict = (("right" if all(own) else "mixed" if any(own) else "wrong") if said else "missed") if kind == "hit" else "false" if said else "empty"
        counts[verdict] += 1
        details[kind, name, line["today"]].append((verdict, said))

    questions = asked(args.set, args.quiet)
    await asyncio.gather(*(one(*question) for _ in range(args.times) for question in questions))
    for (_, name, line), answers in sorted(details.items()):
        odd = [(verdict, said) for verdict, said in answers if verdict not in ("right", "empty")]
        if odd:
            print(f"  {name:8} {line[:28]}  " + "; ".join(verdict + ("：" + " / ".join(text[:18] for text in said) if said else "") for verdict, said in odd))
    waits.sort()
    print(args.set, "a year, pasts of its last two months" if args.recent else "a year" if args.year else "two months", dict(counts),
          f"wait p50 {waits[len(waits) // 2]:.2f} s, p90 {waits[int(len(waits) * .9)]:.2f} s")
    if args.out:
        args.out.write_text(json.dumps([{"kind": key[0], "id": key[1], "line": key[2], "answers": answers} for key, answers in details.items()],
                                       ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("library", type=Path)
    parser.add_argument("set", help="dev, first or second, or a file of your own")
    parser.add_argument("--build", action="store_true", help="only make the library, for talk.py")
    parser.add_argument("--year", action="store_true")
    parser.add_argument("--recent", action="store_true", help="with --year: the pasts lie in its last two months")
    parser.add_argument("--times", type=int, default=1)
    parser.add_argument("--quiet", type=Path, default=HERE / "quiet.json")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--at-once", type=int, default=8)
    parser.add_argument("--patience", type=float, help="wait this long instead of the product's own limit")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    args.library.mkdir(parents=True, exist_ok=True)
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ["AMADEUS_DATA_DIR"] = str(args.library.resolve())
    os.environ.setdefault("AMADEUS_CREDENTIAL_BACKEND", "memory")
    asyncio.run(main(args))
