"""Make a data directory that looks like years of use: conversations, messages and what she remembers of them.

    python trial/world.py OUT --days 365            a year
    python trial/world.py OUT --days 1095           three years
    AMADEUS_DATA_DIR=OUT <start the backend>        and open it

The same arguments give the same library, but for ids. The person is made up and the lines are assembled from lists:
right for size, speed, faults and dates, not for how a relationship feels. She has no written lines here, only
fillers that say so. `add` below takes real written ones.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
WHO = ["我妈", "楼下的老周", "同事小林", "我表弟", "房东", "健身房的教练", "高中同学阿凯", "隔壁的小孩", "我爸", "新来的实习生"]
WHAT = ["把钥匙锁在屋里了", "养了一只乌龟", "学会了骑车", "把汤煮干了", "要搬去海边住", "输了一盘棋", "修好了旧收音机", "把伞忘在车上", "种的番茄结果了", "开始练毛笔字", "买错了尺码", "半夜在做蛋糕"]
WHERE = ["在菜市场", "在地铁上", "在天台", "在图书馆", "在医院门口", "在河边", "在公司楼下", "在老家", "在便利店", "在修车铺"]
THEN = ["笑了半天", "有点羡慕", "觉得挺可惜的", "一路没说话", "忽然想起小时候", "差点迟到", "决定也试一试", "到现在还没想明白"]
ASK = ["你觉得呢", "是不是挺怪的", "换你会怎么办", "算了不说这个", "对了，你那边几点", "你猜后来怎么着"]


def talk(rng: random.Random, turns: int) -> list[tuple[str, str]]:
    lines = [f"今天{rng.choice(WHERE)}碰到{rng.choice(WHO)}，说是{rng.choice(WHAT)}，我{rng.choice(THEN)}"]
    lines += [rng.choice((rng.choice(ASK), f"{rng.choice(WHO)}也{rng.choice(WHAT)}", f"反正我{rng.choice(THEN)}")) for _ in range(turns - 1)]
    return [(line, f"[EMO:neutral] {rng.randrange(10 ** 6)}番の埋め草の返事よ。中身はないわ。" * rng.randint(1, 3)) for line in lines]


async def add(when: datetime, lines: list[tuple[str, str]], *, notes: list[str] = (), title: str | None = None,
              owner: str = "trial", worldline: str = "steins_gate", identity: str = "self") -> str:
    """One conversation that began at `when`, two minutes a turn, and what was remembered of it."""
    from app.db import get_db
    from app.services.conversations import conversation_service
    from app.services.memory_v11.experiences import insert_experience

    stamp = lambda at: at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    talked = (await conversation_service.create(owner, worldline, identity_mode=identity, title=title or lines[0][0][:20]))["id"]
    rows = []
    for number, (said, reply) in enumerate(lines):
        turn, at = str(uuid.uuid4()), when + timedelta(minutes=2 * number)
        rows += [(owner, talked, "user", said, None, turn, stamp(at)),
                 (owner, talked, "assistant", reply, "（占位）", turn, stamp(at + timedelta(seconds=20)))]
    db = await get_db(worldline, "history")
    try:
        await db.executemany("INSERT INTO messages(session_id,conversation_id,role,content,translation,turn_id,created_at) VALUES(?,?,?,?,?,?,?)", rows)
        await db.execute("UPDATE conversations SET created_at=?,updated_at=?,last_active_at=? WHERE id=?", (stamp(when), rows[-1][-1], rows[-1][-1], talked))
        await db.commit()
    finally:
        await db.close()
    db = await get_db(worldline, "memory")
    try:
        for note in notes:
            seen, iso = str(uuid.uuid4()), when.astimezone(timezone.utc).isoformat()
            await db.execute("""INSERT INTO memory_observations(observation_id,session_id,identity_mode,display_text,evidence_kind,
                                memory_class,status,created_at,updated_at) VALUES(?,?,?,?,'direct_user','episodic','attached',?,?)""",
                             (seen, owner, identity, note, iso, iso))
            made = await insert_experience(db, session_id=owner, conversation_id=str(talked), identity_mode=identity, observation_id=seen,
                                           display_text=note, semantic={"subject": "user", "predicate": "event", "object": {"text": note}}, confidence=0.9)
            await db.execute("UPDATE experiences SET created_at=?,updated_at=? WHERE experience_id=?", (iso, iso, made["experience_id"]))
        await db.commit()
    finally:
        await db.close()
    return str(talked)


async def build(days: int, chats_a_week: float, turns: int, seed: int, end: datetime) -> dict:
    from app.db import init_db

    await init_db()
    rng, made = random.Random(seed), {"days": days, "conversations": 0, "messages": 0, "remembered": 0}
    for back in range(days, 0, -1):
        chats = int(chats_a_week // 7) + (rng.random() < chats_a_week % 7 / 7)
        for _ in range(chats):
            when = (end - timedelta(days=back)).replace(hour=rng.choice((8, 12, 19, 21, 23)), minute=rng.randrange(60), second=0, microsecond=0)
            lines = talk(rng, rng.randint(max(1, turns // 2), turns * 3 // 2))
            notes = ["用户" + lines[0][0]] if rng.random() < 0.6 else []
            await add(when, lines, notes=notes)
            made["conversations"] += 1
            made["messages"] += 2 * len(lines)
            made["remembered"] += len(notes)
    return made


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--chats-a-week", type=float, default=7)
    parser.add_argument("--turns", type=int, default=8, help="turns in a conversation, on average")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--end", type=lambda text: datetime.fromisoformat(text).astimezone(), default=datetime.now().astimezone(), help="the day after the last one")
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()):
        parser.error(f"{args.out} is not empty; nothing is written over")
    args.out.mkdir(parents=True, exist_ok=True)
    os.environ["AMADEUS_DATA_DIR"] = str(args.out.resolve())
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ.setdefault("AMADEUS_CREDENTIAL_BACKEND", "memory")
    sys.path.insert(0, str(ROOT / "backend"))
    made = asyncio.run(build(args.days, args.chats_a_week, args.turns, args.seed, args.end))
    print(json.dumps(made))


if __name__ == "__main__":
    main()
