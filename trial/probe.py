"""What the ChatGPT plan of this person's account really accepts: at most 15 requests, one careful step at a time.

    python trial/probe.py            with the sign-in of the installed copy "Amadeus Trial ChatGPT"
    python trial/probe.py --fake     the same way through, against a played OpenAI: free, nothing leaves this computer

Sign in once in the installed copy first. The script then asks the person to set the weekly cap and to look at the
credits in ChatGPT; it cannot do that and does not go on before they say so. Until then it sends at most one request,
and only while ChatGPT does not list the app yet. It can be stopped at any time: started again, it goes on where it was.
What it found lies in the file it names at the end, without tokens, addresses or the account.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import aclosing, asynccontextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import types

ROOT = Path(__file__).resolve().parents[1]
MOST = 15
USAGE_PAGE = "https://chatgpt.com/settings/usage"
SET = "设好了"
SECRET = re.compile(r"eyJ[\w.-]+|[\w.+-]+@[\w-]+(\.[\w-]+)+|https?://auth\.openai\.com\S*|oaiapp_[\w.-]+")
TOOL = {"type": "function", "function": {
    "name": "recall_memory", "description": "Look up what was said on another day.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
}}
TEA = [{"role": "system", "content": "Always look things up with recall_memory before you answer. Answer in one short sentence."},
       {"role": "user", "content": "上次我说我最爱喝哪种茶？"}]
SUBTITLES = ("覚えてるわよ。焙じ茶でしょ。", "べ、別に心配してたわけじゃないんだから。")


class Watched:
    """An httpx client that remembers its last answer, whose words are the evidence when it is a refusal."""

    def __init__(self, client) -> None:
        self.client, self.build_request, self.answer = client, client.build_request, None

    async def send(self, request, **options):
        self.answer = await self.client.send(request, **options)
        return self.answer


class Stop(Exception):
    """Nothing more is sent. The text says why, for the person who reads it."""


def played_openai():
    """Before anything of the app is imported, so that the counter of the trial counts these requests like real ones."""
    import httpx  # noqa: F401
    import chatgpt_server as played

    def answer(body):
        looked = any(item.get("type") == "function_call_output" for item in body["input"])
        if body.get("tools") and not looked:
            return [*played.calls("recall_memory", '{"query": "tea"}'), played.completed()]
        words = '{"tea": "焙茶", "times": 2}' if body.get("text") else "是焙茶。"
        return [played.said(words[:3]), played.said(words[3:]), played.completed()]

    server = played.OpenAI().install(types.SimpleNamespace(setattr=setattr))
    server.answer = answer
    return server


class Notes:
    """What was found, on the disk after every request, so that a second start knows it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
            "started": datetime.now().astimezone().isoformat(timespec="seconds"), "steps": {}, "requests": []}
        self.secrets: set[str] = set()
        self.account = None

    def clean(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "<removed>")
        return SECRET.sub("<removed>", text)

    def save(self) -> None:
        if self.account is not None:  # A token is renewed on the way; the old ones are still secrets.
            self.secrets.update(self.account.secrets())
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(self.clean(json.dumps(self.kept, ensure_ascii=False, indent=1)), encoding="utf-8")
        temporary.replace(self.path)

    def step(self, name: str, result: dict) -> dict:
        self.kept["steps"][name] = result
        self.save()
        print(f"  {name}: {self.clean(json.dumps(result, ensure_ascii=False))}", flush=True)
        return result


def observed(notes: Notes, account):
    """The product's own connection, which also writes down how each request went."""
    from app.services import chatgpt_plan
    from app.services.provider_runtime import deepseek_service

    class Plan(chatgpt_plan.ChatGPTPlanAdapter):
        bare = False  # function tools as they are, not in a namespace
        more: dict = {}
        row: dict = {}

        @asynccontextmanager
        async def _open(self, payload, api_key):
            from app.services.provider_adapters import _adapter_client

            body = {**chatgpt_plan._for_the_plan(payload), **self.more}
            if self.bare and body.get("tools"):
                body["tools"] = body["tools"][0]["tools"]
            self.row = {"kind": self.kind, "events": Counter(), "began": time.monotonic()}
            notes.kept["requests"].append(self.row)
            watched = None
            try:
                async with _adapter_client(self) as (client, options):
                    watched = Watched(client)
                    response = await self._send(watched, api_key, "POST", "/responses", json=body, **options)
                    self.row |= {"status": 200, "request": response.headers.get("x-request-id")}
                    try:
                        yield response
                    finally:
                        await response.aclose()
            except chatgpt_plan.PlanRequestError as failure:
                self.row |= {"status": failure.status_code, "code": failure.code, "reason": failure.ending.reason}
                raise
            finally:
                if watched and watched.answer is not None and watched.answer.status_code != 200:
                    self.row |= {"words": watched.answer.text[:400], "request": watched.answer.headers.get("x-request-id")}
                self.row["seconds"] = round(time.monotonic() - self.row.pop("began"), 2)
                notes.save()

        async def _lines(self, response, api_key):
            async for line in super()._lines(response, api_key):
                if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                    self._look(json.loads(line[5:]))
                yield line

        def _look(self, event: dict) -> None:
            kind, row = event.get("type"), self.row
            row["events"][kind] += 1
            if kind == "response.output_text.delta":
                row.setdefault("first_word", round(time.monotonic() - row["began"], 2))
            elif kind == "response.output_item.done":
                item = event.get("item") or {}
                row.setdefault("items", []).append(
                    [item.get("type"), "namespace" in item, bool(item.get("encrypted_content"))])
            elif kind in ("response.failed", "response.incomplete", "error"):
                about = event.get("response") or event
                row["words"] = json.dumps(about.get("error") or about.get("incomplete_details"), ensure_ascii=False)[:400]
            elif kind == "response.completed":
                usage = (event.get("response") or {}).get("usage") or {}
                row["usage"] = {
                    "input": usage.get("input_tokens"), "output": usage.get("output_tokens"),
                    "cached": (usage.get("input_tokens_details") or {}).get("cached_tokens"),
                    "thought": (usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
                }

    plan = Plan(account=account, message_builder=deepseek_service.build_persona_messages)
    plan.kind = "?"
    return plan


async def spoken(plan, model: str, history: list[dict], **options) -> tuple[str, list[dict], list[dict]]:
    """What she said, the tools she asked for, and the items that go back with their results."""
    said, items = [], []
    async with aclosing(plan.get_chat_stream(history, api_key=plan._account.current, model=model, **options)) as chunks:
        async for chunk in chunks:
            said.append(chunk["content"] or "")
            items += (chunk.get("replay") or {}).get("response_items", [])
    return "".join(said), [item for item in items if item.get("type") == "function_call"], items


async def attempt(notes: Notes, plan, name: str, work) -> dict:
    """One step, once. A refusal is an answer; a used-up limit ends the script."""
    from app.services.model_usage import usage_scope

    if name in notes.kept["steps"]:
        return notes.kept["steps"][name]
    plan.kind = name
    try:
        with usage_scope(source=f"probe {name}"):
            result = await work()
    except Exception as failure:
        ending = getattr(failure, "ending", None)
        if ending is None:  # Not an answer of the service: a fault here.
            notes.kept["fault"] = f"{name}: {type(failure).__name__}, line {failure.__traceback__.tb_next.tb_lineno}"
            raise Stop(f"「{name}」自己出错了（{type(failure).__name__}），不是服务拒绝。请把结果文件交给写代码的人。") from None
        result = {"ok": False, "why": ending.reason, "code": getattr(failure, "code", "")}
        if result["code"] == "trial_request_limit":
            raise Stop("计数到顶了，没有再发。") from None
        notes.step(name, result)
        if result["why"] in ("plan_limit", "sign_in_again", "unreachable", "timeout"):
            del notes.kept["steps"][name]  # Not an answer to the question. It is asked again the next time.
            notes.save()
            raise Stop(f"停在「{name}」：{result['why']}。") from None
        return result
    return notes.step(name, result)


async def ask(question: str, played: str | None) -> str:
    if played is not None:
        print(f"{question}{played}   （排练）", flush=True)
        return played
    return (await asyncio.to_thread(input, question)).strip()


async def first_things(notes: Notes, plan, model: str, fake: bool) -> None:
    """The weekly cap is set by the person, before anything but the shortest request is sent."""
    from app.services.trial_requests import take

    if notes.kept.get("capped"):
        return
    print(f"\n请 U 亲手打开 ChatGPT 的「设置 → 用量」：{USAGE_PAGE}", flush=True)
    listed = await ask("应用列表里已经有 Amadeus 了吗？有就输入 y，没有输入 n：", "n" if fake else None)
    if listed.lower() not in ("y", "n"):
        raise Stop("没有听懂，什么也没发。再运行一次就好。")
    if listed.lower() == "n":
        if notes.kept.get("first_sent"):
            raise Stop("最短的那一次已经发过，列表里还是没有。不再发，请把结果文件交给写代码的人。")
        before = take(0)["sent"]
        notes.kept["first_sent"] = True
        notes.save()

        async def shortest():
            said, _, _ = await spoken(plan, model, [{"role": "user", "content": "Reply OK."}], isolated=True)
            return {"ok": bool(said.strip())}

        result = await attempt(notes, plan, "最短的一次", shortest)
        if take(0)["sent"] != before + 1:
            raise Stop("发了一次，计数却没有加一。先查清楚，不再发。")
        if not result["ok"]:
            raise Stop(f"这个账号用不了套餐：{result['why']}（{result['code'] or '没有代码'}）。证据在结果文件里。")
        print("\n发了一次最短的。请 U 刷新那一页，现在应该能看到 Amadeus。", flush=True)
    print("请 U 亲手做两件事：\n  1. 把 Amadeus 的每周上限设成 10%。\n  2. 确认「允许应用使用 credits」是关的。", flush=True)
    if await ask(f"U 亲口说两件都好了，再输入「{SET}」：", SET if fake else None) != SET:
        raise Stop("还没有设好，不再发。设好以后再运行一次，会从这里接着走。")
    notes.kept["capped"] = datetime.now().astimezone().isoformat(timespec="seconds")
    notes.save()


async def tools(plan, model: str, *, bare: bool) -> dict:
    """She asks for a tool, gets its answer and goes on: two requests."""
    plan.bare = bare
    try:
        _, asked, items = await spoken(plan, model, TEA, isolated=True, tools=[TOOL])
        if not asked:
            return {"ok": False, "why": "收下了工具，但她没有用", "code": ""}
        history = [*TEA, {"role": "assistant", "content": None, "response_items": items},
                   *({"role": "tool", "tool_call_id": call["call_id"], "content": "2026-12-20：他说最爱喝焙茶。"} for call in asked)]
        said, again, _ = await spoken(plan, model, history, isolated=True, tools=[TOOL])
        return {"ok": bool(said.strip()) and "焙" in said, "asked": len(asked), "namespace": "namespace" in asked[0], "asked_again": len(again)}
    finally:
        plan.bare = False


async def whole_answers(plan, model: str) -> dict:
    options = {"api_key": plan._account.current, "model": model}
    good = 0
    for line in SUBTITLES:
        wanted = f'Return only this JSON object, filled in: {{"tea": string or null, "times": number}}. Text: {line}'
        try:
            good += set(await plan.complete_json([{"role": "user", "content": wanted}], **options)) == {"tea", "times"}
        except ValueError:
            pass  # Whole, but no JSON.
        good += re.search(r"[\u4e00-\u9fff]", await plan.translate_to_zh(line, **options)) is not None
    return {"ok": good == 4, "whole": good, "of": 4}


async def same_beginning(plan, model: str, times: int, key: str | None) -> dict:
    """Her whole persona goes in front each time, as it does when she talks."""
    plan.more = {"prompt_cache_key": key} if key else {}
    cached = []
    try:
        for number in range(times):
            await spoken(plan, model, [{"role": "user", "content": f"说一个数字：{number}"}])
            cached.append([plan.row["usage"]["cached"], plan.row["usage"]["input"]])
    finally:
        plan.more = {}
    return {"ok": True, "cached_of_input": cached}


async def probe(account, notes: Notes, fake: bool) -> None:
    from app.services.soul_engine import soul_engine
    from app.services.trial_requests import limit, take

    await asyncio.to_thread(account.restore)
    if (await account.status())["state"] != "connected":
        raise Stop("还没有登录。先在 Amadeus Trial ChatGPT 的「系统 → 02 连接」里登录，再运行一次。")
    notes.account = account
    soul_engine.load_profiles()
    plan = observed(notes, account)
    print(f"这台电脑已经发过 {take(0)['sent']} 次，这一条命令停在 {limit()} 次。", flush=True)
    await plan.list_models(account.current)
    if not plan.listed:
        raise Stop("这个账号一个模型也没有列出来。")
    model = plan.listed[0]
    notes.step("模型", {"ok": True, "listed": list(plan.listed), "used": model})
    await first_things(notes, plan, model, fake)

    print("\n开始探路。", flush=True)
    grouped = await attempt(notes, plan, "工具：namespace", lambda: tools(plan, model, bare=False))
    alone = await attempt(notes, plan, "工具：裸 function", lambda: tools(plan, model, bare=True))
    if not grouped["ok"] and not alone["ok"]:
        raise Stop("两种工具写法都不成。照规矩停在这里，证据在结果文件里。")
    await attempt(notes, plan, "JSON 和字幕：收完整条再读", lambda: whole_answers(plan, model))
    await attempt(notes, plan, "缓存：同一段开头", lambda: same_beginning(plan, model, 3, None))
    await attempt(notes, plan, "缓存：带 prompt_cache_key", lambda: same_beginning(plan, model, 2, "amadeus-probe"))
    print("\n探完了。", flush=True)


async def main(args) -> int:
    from app.db import init_db
    from app.security.sealed_file import RecordInMemory, SealedFile
    from app.services.chatgpt_account import ChatGPTAccount
    from app.services.trial_requests import take

    await init_db()
    notes = Notes(args.notes)
    notes.kept.pop("stopped", None)
    if args.fake:
        account = ChatGPTAccount(RecordInMemory())

        async def nothing():
            pass

        await account.sign_in(another=False, then=nothing)
        while (await account.status())["state"] == "waiting":
            await asyncio.sleep(0.02)
    else:
        account = ChatGPTAccount(SealedFile(lambda: args.data / "auth" / "chatgpt.bin"))
    try:
        await probe(account, notes, args.fake)
        return 0
    except Stop as stop:
        notes.kept["stopped"] = str(stop)
        print(f"\n{stop}", flush=True)
        return 1
    finally:
        notes.kept["sent_on_this_computer"] = take(0)
        notes.save()
        print(f"结果（没有令牌、邮箱和授权链接）：{notes.path}", flush=True)


def begin(argv: list[str] | None = None):
    """Read the command and set the ground before the app is imported."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--data", type=Path, help="the data directory of the installed copy, if it was moved")
    parser.add_argument("--notes", type=Path, help="where to write what was found")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend" / "tests")]
    mine = Path(tempfile.mkdtemp(prefix="amadeus-probe-"))
    if args.fake:
        os.environ["LOCALAPPDATA"] = str(mine)  # The count and the notes of a rehearsal are not the real ones.
        played_openai()
    elif sys.platform != "win32":
        parser.error("the sign-in can only be read on the Windows computer it was made on; use --fake here")
    local = Path(os.environ["LOCALAPPDATA"])
    args.data = args.data or local / "com.amadeus.trial.chatgpt" / "data"
    args.notes = args.notes or local / "amadeus-trial-probe.json"
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ |= {"AMADEUS_DATA_DIR": str(mine / "data"), "AMADEUS_CREDENTIAL_BACKEND": "memory",
                   "AMADEUS_TRIAL_REQUESTS": str(min(MOST, int(os.environ.get("AMADEUS_TRIAL_REQUESTS") or MOST)))}
    return args


if __name__ == "__main__":
    chosen = begin()
    sys.exit(asyncio.run(main(chosen)))
