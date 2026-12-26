"""Thirty rounds with her on the ChatGPT plan, the way a person talks: is she still herself, and does nothing get lost?

    python trial/thirty.py            real: on the Windows computer, with the sign-in of "Amadeus Trial ChatGPT"
    python trial/thirty.py --fake     the same way through against a played OpenAI, in about a minute, for free

Run trial/probe.py first. This starts the backend of this checkout on a library of its own, talks over /ws/chat like the
app, looks back at old talks eight times, interrupts her twice, kills and restarts the backend once and goes on after an
hour, when the first token has ended. It stops at a failure and can be stopped at any time: started again, it goes on with
the round where it was. The limit is 180 requests, together with everything that was sent before.
Everything is in one directory, named at the end; result.json there is the report, without tokens, addresses or the account.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import io
import json
import os
from pathlib import Path
import pickle
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend" / "tests"), str(ROOT / "trial")]
MOST = 180
HOUR = 61 * 60
RESTART_AFTER, HOUR_AFTER, NEW_CONVERSATION = 17, 21, (1, 11, 22)

# What has to be seen comes early, for the requests may not last for all of it.
# What is said; for a look back also words to find it by and what has to be in the answer; "cut" to interrupt her.
ROUNDS: list[tuple] = [
    ("晚上好。刚把阳台收拾完，腰有点酸。",),
    ("我下周三要去体检，八点前得空腹到。",),
    ("对了，我养的那只乌龟叫什么来着？我一时想不起来了。", ["乌龟", "カメ"], r"算盘|算盤|そろばん|ソロバン"),
    ("我妈寄了一箱橙子，我一个人吃不完。",),
    ("今天在 12 路公交上落了把伞，墨绿色的，新买的。",),
    ("你给我仔细讲讲，雨天为什么容易犯困。", "cut"),
    ("行了行了，记住了。你刚才说到哪儿了？",),
    ("上次修爷爷那台收音机，我换的电容是多大的？", ["收音机", "ラジオ"], r"470|４７０|四百七十"),
    ("我最近早上都改喝焙茶了，不喝咖啡了。",),
    ("那我先去洗个澡，回头聊。",),
    ("洗好了。你说我要不要剪短头发？",),
    ("跟老周那盘棋，我是输了几目？", ["老周", "围棋", "囲碁"], r"四目半|4\s*目半|4[.．]5|四点五"),
    ("你好好给我讲一遍，围棋开局为什么先占角。", "cut"),
    ("停，太长了。一句话说完。",),
    ("他今天又来敲门约棋，我说改天。",),
    ("我当时说再输就请你吃东西，你点的是什么？", ["请你吃", "豆腐"], r"杏仁"),
    ("好，记在账上。",),
    ("刚才停电了一下，现在好了。你还在吧？",),
    ("表弟摔那次，膝盖缝了几针？", ["表弟", "従弟", "膝盖"], r"七|7|７"),
    ("他拆线之后说要去哪家面馆来着？", ["面馆", "表弟"], r"槐"),
    ("我去吃个饭，大概一个钟头。",),
    ("回来了，吃撑了。",),
    ("我那把落在公交上的伞，是几路车？什么颜色？", ["公交", "伞", "傘"], r"12|１２|十二"),
    ("我下周三要去干什么，你还有印象吗？", ["下周三", "体检"], r"体检|健診|検診|健康診断|人間ドック"),
    ("他昨天拆线了，活蹦乱跳的。",),
    ("明天想早起跑步，估计起不来。",),
    ("如果我真起来了，你得夸我一句。",),
    ("今天话有点多，不烦吧？",),
    ("那只龟今天居然自己爬出来晒太阳了。",),
    ("睡了。晚安。",),
]


def home() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "amadeus-trial-thirty"


class Stop(Exception):
    """Nothing more is said. The text tells why, for the person who reads it."""


# The backend, in a process of its own so that it can be killed.


def play(state: Path, pause: float):
    """A model that looks back when it is asked about the past, and answers from what the lookup found and nothing else."""
    import chatgpt_server as played
    import probe

    server = probe.played_openai()
    server.lifetime = 300 + pause / 2  # Renewed 300 seconds ahead: once the "hour" is over.
    if state.exists():
        server.clients, server.refresh_tokens, server.access_tokens, server.spent, server.secrets = pickle.loads(state.read_bytes())
    grant = server.token

    def token(form):
        answer = grant(form)
        state.write_bytes(pickle.dumps(
            (server.clients, server.refresh_tokens, server.access_tokens, server.spent, server.secrets)))
        return answer

    async def slowly():
        for number in range(40):
            yield played.said("[EMO:neutral] " if not number else f"{number}つ目の理由はこうよ。")
            await asyncio.sleep(0.1)
        yield played.completed()

    def answer(body):
        text = json.dumps([item for item in body["input"] if item.get("role") == "user"], ensure_ascii=False)
        if body.get("text"):
            memory = "observations" in body["instructions"]
            return [played.said('{"observations": [], "operations": []}' if memory else '{"title": "晚上的闲话"}'), played.completed()]
        if not body.get("tools"):
            return [played.said("嗯，知道了。"), played.completed()]
        _, _, asked = max((text.rfind(line[0]), number, line) for number, line in enumerate(ROUNDS))
        if asked[1:] == ("cut",):
            return slowly()
        if len(asked) == 3:
            found = [item["output"] for item in body["input"] if item.get("type") == "function_call_output"]
            if not found:
                needs = json.dumps({"needs": [asked[0]], "words": asked[1]}, ensure_ascii=False)
                return [*played.calls("recall_memory", needs), played.completed()]
            match = re.search(asked[2], str(found[-1]))
            return [played.said(f"[EMO:neutral] {match.group()}でしょ。" if match else "[EMO:neutral] 見つからないわ。"), played.completed()]
        return [played.said("[EMO:neutral] そう。"), played.said("わかったわ。"), played.completed()]

    def refusal(_body):
        used_up = (state.parent / "used-up").exists()  # For test_thirty.py
        return (429, {"error": {"code": played.LIMIT, "message": "limit"}}) if used_up else None

    server.token, server.answer, server.refusal = token, answer, refusal
    return lambda data: bytes(byte ^ 0x5A for byte in data)


def serve(port: int, sign_in: Path, fake: bool, pause: float) -> None:
    veil = play(home() / "played.bin", pause) if fake else None
    from app.security.sealed_file import SealedFile
    from app.services import chatgpt_oauth
    from app.services.chatgpt_account import chatgpt_account

    chatgpt_account._store = SealedFile(lambda: sign_in, *([veil, veil] if veil else []))
    refresh = chatgpt_oauth.refresh

    def renewed(*args):
        tokens = refresh(*args)
        with (home() / "renewals.txt").open("a", encoding="utf-8") as file:
            file.write(datetime.now().astimezone().isoformat(timespec="seconds") + "\n")
        return tokens

    chatgpt_oauth.refresh = renewed
    import uvicorn

    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info", access_log=False)


class Backend:
    def __init__(self, args) -> None:
        self.args, self.process, self.token = args, None, secrets.token_urlsafe(24)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]

    async def start(self) -> None:
        import httpx

        command = [sys.executable, __file__, "--serve", str(self.port), "--sign-in", str(self.args.sign_in), "--pause", str(self.args.pause)]
        with (home() / "backend.log").open("ab") as log:
            self.process = subprocess.Popen(
                [*command, *(["--fake"] if self.args.fake else [])], stdout=log, stderr=log,
                env={**os.environ, "AMADEUS_LOCAL_API_TOKEN": self.token, "AMADEUS_ALLOW_MISSING_WS_ORIGIN": "1", "PYTHONUTF8": "1"})
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}", trust_env=False, timeout=120,
                                      headers={"Authorization": f"Bearer {self.token}"})
        for _ in range(600):
            if self.process.poll() is not None:
                raise Stop(f"后端没有起来，日志在 {home() / 'backend.log'}。")
            try:
                if (await self.http.get("/health")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
        raise Stop("后端两分钟没有起来。")

    def kill(self) -> None:
        """As when the power goes: nothing is asked to finish first."""
        if self.process is not None:
            self.process.kill()
            self.process.wait()

    async def get(self, path: str, **query):
        response = await self.http.get(path, params=query)
        response.raise_for_status()
        return response.json()


class Talk:
    """One /ws/chat connection."""

    def __init__(self, backend: Backend, model: str, conversation: str | None) -> None:
        self.backend, self.model, self.conversation = backend, model, conversation

    async def __aenter__(self) -> Talk:
        from websockets.asyncio.client import connect

        self.socket = await connect(
            f"ws://127.0.0.1:{self.backend.port}/ws/chat?session_id=trial", max_size=None, proxy=None,
            subprotocols=["amadeus.local.v1", f"amadeus.token.{self.backend.token}"])
        await self.socket.send(json.dumps({
            "type": "auth", "client": "desktop", "conversation_id": self.conversation,
            "conversation_mode": "history" if self.conversation else "draft", "identity_mode": "self",
            "worldline": "steins_gate", "enable_tts": False, "provider_id": "chatgpt", "model": self.model}))
        while (frame := await self.next())["type"] != "session.ready":
            pass
        if frame["provider_id"] != "chatgpt":
            raise Stop(f"接上的不是套餐，是 {frame['provider_id']}。没有再说话。")
        return self

    async def __aexit__(self, *_error) -> None:
        await self.socket.close()

    async def next(self, seconds: float = 300) -> dict:
        return json.loads(await asyncio.wait_for(self.socket.recv(), seconds))

    async def say(self, text: str, *, cut: bool) -> dict:
        began, segments, subtitles, tools, first, stopped, over = time.monotonic(), {}, {}, [], None, False, None
        await self.socket.send(json.dumps({"type": "chat.send", "content": text}))
        while over is None or (not stopped and len(subtitles) < len(segments)):
            # A subtitle can come after the reply is over, and none has to come after it was stopped.
            frame = await self.next(300 if over is None else 30)
            kind = frame["type"]
            if kind == "turn.accepted":
                self.conversation = frame["conversation_id"]
            elif kind == "status" and frame.get("tool"):
                tools.append(frame["tool"])
            elif kind == "segment.ready":
                segments[frame["segment_id"]] = frame
                first = first or time.monotonic() - began
                if cut and not stopped:
                    stopped = True
                    await self.socket.send(json.dumps({"type": "turn.cancel"}))
            elif kind == "segment.translated":
                subtitles[frame["segment_id"]] = frame
            elif kind == "error" or kind in ("turn.completed", "turn.cancelled") or (kind == "turn.history_saved" and frame.get("ending")):
                over, took = frame, round(time.monotonic() - began, 1)
                if kind == "error":
                    break
        ending = over.get("ending") or ({"reason": "error", "detail": over["message"]} if over["type"] == "error" else None)
        return {
            "ja": "".join(part["ja"] for part in segments.values()), "zh": "".join(part["zh"] for part in subtitles.values()),
            "subtitle_errors": sum("translation_error" in part for part in subtitles.values()), "tools": tools,
            "ending": ending, "cancelled": over["type"] == "turn.cancelled", "first": first and round(first, 1), "seconds": took}


# The way through


async def ask(question: str, played: str | None) -> str:
    if played is not None:
        print(f"{question}{played}   （排练）", flush=True)
        return played
    return (await asyncio.to_thread(input, question)).strip()


def judged(line: tuple, heard: dict) -> tuple[bool, str]:
    """Whether the round went as it should. What she says is for people to judge; this only sees what is missing."""
    reason = (heard["ending"] or {}).get("reason")
    if line[1:] == ("cut",):
        return (True, "") if heard["cancelled"] or reason == "stopped" else (False, "没有停下来")
    if reason or not heard["ja"].strip():
        return False, f"没有说完：{reason or '空的'}"
    if len(line) == 3:
        if "recall_memory" not in heard["tools"]:
            return False, "没有去翻"
        if not re.search(line[2], heard["ja"] + heard["zh"]):
            return False, "翻错了"
    return True, ""


async def converse(args, notes, backend: Backend) -> None:
    from app.services.trial_requests import take

    kept = notes.kept
    model = (await backend.get("/api/providers/chatgpt/models"))["models"][0]
    kept["model"] = model = model if isinstance(model, str) else model["id"]
    while len(kept["rounds"]) < len(ROUNDS):
        number = len(kept["rounds"]) + 1
        if number == RESTART_AFTER + 1 and "restarted" not in kept:
            backend.kill()
            await backend.start()
            kept["restarted"] = True
            print("—— 后端被直接杀掉，又起来了 ——", flush=True)
        if number == HOUR_AFTER + 1 and (left := kept["began"] + args.pause - time.time()) > 0:
            print(f"—— 等跨过一小时：{datetime.fromtimestamp(time.time() + left):%H:%M} 接着聊，窗口别关 ——", flush=True)
            await asyncio.sleep(left)
        if number in NEW_CONVERSATION:
            kept["conversation"] = None
        line = ROUNDS[number - 1]
        async with Talk(backend, model, kept["conversation"]) as talk:
            before = take(0)["for"]
            heard = await talk.say(line[0], cut=line[1:] == ("cut",))
            kept["conversation"] = talk.conversation
        if talk.conversation and talk.conversation not in kept["conversations"]:
            kept["conversations"].append(talk.conversation)
        good, why = judged(line, heard)
        sent = {name: count - before.get(name, 0) for name, count in take(0)["for"].items() if count > before.get(name, 0)}
        row = {"round": number, "said": line[0], "at": time.time(), "ok": good, "why": why, **heard, "sent": sent}
        print(f"\n{number:2}. 他：{line[0]}\n    她：{heard['zh'] or heard['ja'] or '……'}{'' if good else f'   ✗ {why}'}", flush=True)
        if (heard["ending"] or {}).get("reason") not in (None, "stopped"):
            kept["broken"].append(row)
            notes.save()
            raise Stop(f"第 {number} 轮没有说完：{heard['ending']['reason']}。查清楚以后再运行一次，从这一轮接着。")
        kept["rounds"].append(row)
        notes.save()
        await asyncio.sleep(args.gap)


def jobs() -> dict[int, str]:
    """What became of every line that was to be remembered, by the number of its message."""
    with sqlite3.connect(f"file:{(home() / 'data/worldlines/sg/memory.sqlite3').as_posix()}?mode=ro", uri=True) as base:
        return dict(base.execute("SELECT source_message_id,state FROM memory_ingest_jobs WHERE pipeline_version LIKE 'memory%'"))


def holds(name: str, raw: bytes, wanted: list[bytes]) -> list[str]:
    """The names of what repeats one of the secrets, also inside archives."""
    found = [name] if any(secret in raw for secret in wanted) else []
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for inner in archive.namelist():
                found += holds(f"{name}/{inner}", archive.read(inner), wanted)
    return found


async def look_over(args, notes, backend: Backend) -> None:
    """After the last round: what is still missing, and whether a secret lies anywhere it should not."""
    kept = notes.kept
    notes.save()
    for _ in range(10 if "stopped" in kept else 300):
        if not {"pending", "processing"} & set((remembered := jobs()).values()):
            break
        await asyncio.sleep(1)
    unsubtitled, forgotten = [], []
    whole = {line[0] for line in ROUNDS if line[1:] != ("cut",)}
    for conversation in kept["conversations"]:
        messages = await backend.get(f"/api/conversations/{conversation}/messages", session_id="trial", worldline="steins_gate")
        for message, after in zip(messages, [*messages[1:], {}]):
            text = message["content"].strip()
            if message["role"] == "assistant" and text and not (message.get("translation") or "").strip():
                unsubtitled.append(text)
            # A line without a whole reply is not taken into her memory; the product means it so.
            if message["role"] == "user" and after.get("content") and not after.get("ending") and text in whole and remembered.get(message["id"]) != "completed":
                forgotten.append([text, remembered.get(message["id"])])

    (await backend.http.post("/api/data/backups")).raise_for_status()
    places = [("diagnostics", Path((await backend.http.post("/api/diagnostics/bundle")).raise_for_status().json()["path"]).read_bytes())]
    for kind in ("conversations", "memory"):
        places.append((f"export {kind}", (await backend.http.get("/api/data/export", params={"kind": kind, "format": "json"})).raise_for_status().content))
    places += [(path.relative_to(home()).as_posix(), path.read_bytes()) for path in home().rglob("*")
               if path.is_file() and path not in (args.sign_in, home() / "played.bin")]
    wanted = [secret.encode() for secret in notes.secrets]
    leaks = [name for place, raw in places for name in holds(place, raw, wanted)]

    renewals = home() / "renewals.txt"
    rounds, lines = kept["rounds"], list(zip(ROUNDS, kept["rounds"]))
    looked = [row["ok"] for line, row in lines if len(line) == 3]
    cuts = [row["ok"] for line, row in lines if line[1:] == ("cut",)]
    kept["checks"] = {
        "说完 30 轮": len(rounds) == len(ROUNDS),
        "翻旧话，至少对 6 次": [sum(looked) >= 6, f"{sum(looked)}/{len(looked)}"],
        "打断 2 次都停了": all(cuts) and len(cuts) == 2,
        "杀掉重启以后接着聊": bool(kept.get("restarted")),
        "跨过一小时，令牌自己续了": [renewals.exists() and rounds[-1]["at"] - kept["began"] >= args.pause, renewals.read_text().split() if renewals.exists() else []],
        "每句回复都有字幕": [not unsubtitled, unsubtitled],
        "每句说完的话都过了记忆": [not forgotten, forgotten],
        "备份、导出、诊断包、日志里没有令牌和邮箱": [not leaks and bool(wanted), leaks],
    }
    notes.save()


async def through(args, notes) -> None:
    from app.security.sealed_file import SealedFile
    from app.services.chatgpt_account import ChatGPTAccount
    from app.services.trial_requests import limit, take
    import world

    kept = notes.kept
    probed = Path(os.environ["LOCALAPPDATA"]) / "amadeus-trial-probe.json"
    if not args.fake and not (probed.exists() and json.loads(probed.read_text(encoding="utf-8")).get("capped")):
        raise Stop("先跑完 python trial/probe.py：周上限还没有设好。")
    if "began" not in kept:
        await world.live(json.loads((ROOT / "trial/past/weeks.json").read_text(encoding="utf-8")), None, datetime.now().astimezone())
        kept |= {"week_before": await ask("请 U 看一眼 ChatGPT 的「设置 → 用量」，Amadeus 这周已经用了百分之几：", "0" if args.fake else None),
                 "began": time.time(), "rounds": [], "broken": [], "conversations": [], "conversation": None}
        notes.save()
    print(f"这台电脑已经发过 {take(0)['sent']} 次，这一条命令停在 {limit()} 次。从第 {len(kept['rounds']) + 1} 轮开始。", flush=True)
    backend = Backend(args)
    try:
        await backend.start()
        account = "/api/providers/chatgpt/account"
        if args.fake and (await backend.get(account))["state"] == "signed_out":
            await backend.http.post("/api/providers/chatgpt/sign-in", json={})
            while (await backend.get(account))["state"] == "waiting":
                await asyncio.sleep(0.05)
        if (await backend.get(account))["state"] != "connected":
            raise Stop("还没有登录，或者要重新登录。在 Amadeus Trial ChatGPT 的「系统 → 02 连接」里登录，再运行一次。")
        if args.fake:  # The parent cannot read the record of the played sign-in; its secrets are known by their form.
            notes.secrets = {"example.invalid", "oaiapp_", "access-", "refresh-"}
        else:
            notes.account = ChatGPTAccount(SealedFile(lambda: args.sign_in))
        notes.save()
        try:
            await converse(args, notes, backend)
        except Stop as stop:
            kept["stopped"] = str(stop)
            if backend.process.poll() is None:
                await look_over(args, notes, backend)
            raise
        await look_over(args, notes, backend)
    finally:
        backend.kill()
    kept["week_after"] = await ask("\n聊完了。请 U 再看一眼用量页，现在是百分之几：", "3" if args.fake else None)


async def main(args) -> int:
    from app.services.trial_requests import take
    from probe import Notes

    home().mkdir(parents=True, exist_ok=True)
    notes = Notes(home() / "result.json")
    notes.kept.pop("stopped", None)
    try:
        await through(args, notes)
    except Stop as stop:
        notes.kept["stopped"] = str(stop)
        print(f"\n{stop}", flush=True)
    except Exception as fault:
        at = fault.__traceback__
        while at.tb_next and Path(at.tb_next.tb_frame.f_code.co_filename) == Path(__file__):
            at = at.tb_next
        notes.kept["stopped"] = f"自己出错了：{type(fault).__name__}，第 {at.tb_lineno} 行。请把结果文件交给写代码的人，再运行一次会接着走。"
        print(f"\n{notes.kept['stopped']}", flush=True)
    finally:
        notes.kept["sent_on_this_computer"] = take(0)
        notes.save()
    passed = {name: found if isinstance(found, bool) else found[0] for name, found in notes.kept.get("checks", {}).items()}
    for name, good in passed.items():
        print(f"{'✓' if good else '✗'} {name}", flush=True)
    print(f"结果（没有令牌、邮箱和授权链接）：{notes.path}", flush=True)
    return 0 if passed and all(passed.values()) and "stopped" not in notes.kept else 1


def begin(argv: list[str] | None = None):
    """Read the command and set the ground before the app is imported."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--sign-in", type=Path, help="the file auth/chatgpt.bin of the installed copy, if its data was moved")
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--pause", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if args.fake:
        os.environ["LOCALAPPDATA"] = os.environ.get("AMADEUS_REHEARSAL") or tempfile.mkdtemp(prefix="amadeus-thirty-")
        os.environ["AMADEUS_REHEARSAL"] = os.environ["LOCALAPPDATA"]
    elif sys.platform != "win32":
        parser.error("the sign-in can only be read on the Windows computer it was made on; use --fake here")
    args.pause = args.pause or (20 if args.fake else HOUR)
    args.gap = 0.3 if args.fake else 3
    installed = Path(os.environ["LOCALAPPDATA"]) / "com.amadeus.trial.chatgpt" / "data"
    args.sign_in = args.sign_in or installed / "auth" / "chatgpt.bin"
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ |= {"AMADEUS_DATA_DIR": str(home() / "data"), "AMADEUS_CREDENTIAL_BACKEND": "memory",
                   "AMADEUS_TRIAL_REQUESTS": str(min(MOST, int(os.environ.get("AMADEUS_TRIAL_REQUESTS") or MOST)))}
    return args


if __name__ == "__main__":
    chosen = begin()
    if chosen.serve:
        serve(chosen.serve, chosen.sign_in, chosen.fake, chosen.pause)
    else:
        sys.exit(asyncio.run(main(chosen)))
