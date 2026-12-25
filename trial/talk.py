"""Say something to her without the app, on any library, and see what she was sent and what she answered.

    python trial/world.py /tmp/year --days 365
    python trial/talk.py /tmp/year "在干嘛" "我刚把头发剪短了"             a played model: free, always the same words
    python trial/talk.py /tmp/year "在干嘛" --real                          the real one, under the limit of spend.py
    python trial/talk.py /tmp/year --new --real                             sit down and talk; an empty line ends it
    python trial/talk.py /tmp/year "在干嘛" --real --beside page.txt         with a page of your own laid beside the line

It runs the product's own turn: persona, memory, tools, storage. The library is written to; copy it to try a line twice.
The key is read from DEEPSEEK_API_KEY. Import `open_library` and `say` to write an experiment; what was sent is in
the answer under "sent", with the system text first. `BESIDE` (or `--beside`) is put before the newest line of the
person in every request and is stored nowhere: a hand-written page of what they went through shows what perfect memory
would be worth before any of it is built. What she remembers of a talk is written by the running app's
background jobs, not here: give it to `world.add` as notes.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests"), str(ROOT / "trial")]
SENT: list[dict] = []
BESIDE = ""


def played(_request):
    import httpx

    parts = [{"choices": [{"delta": {"content": "[EMO:neutral] そう。わかったわ。"}}]},
             {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text="".join(f"data: {json.dumps(part)}\n\n" for part in parts) + "data: [DONE]\n\n")


def beside(request: dict, page: str) -> dict:
    messages = list(request["messages"])
    newest = max(index for index, message in enumerate(messages) if message["role"] == "user")
    messages[newest] = {**messages[newest], "content": f"{page}\n\n{messages[newest]['content']}"}
    return {**request, "messages": messages}


def connect(real: bool) -> None:
    """Before anything of the app is imported: write down every request, and play the model unless it is the real one."""
    import httpx
    import spend

    spend.install()
    plain = httpx.AsyncClient

    class Client(plain):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **(kwargs if real else {**kwargs, "transport": httpx.MockTransport(played)}))

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            if BESIDE and kwargs.get("json"):
                kwargs["json"] = beside(kwargs["json"], BESIDE)
            SENT.append(kwargs.get("json"))
            async with super().stream(method, url, **kwargs) as response:
                yield response

    httpx.AsyncClient = Client


async def open_library(data: Path, *, owner: str = "trial", worldline: str = "steins_gate", identity: str = "self",
                       model: str = "deepseek-flash", new: bool = False):
    os.environ["AMADEUS_DATA_DIR"] = str(Path(data).resolve())
    os.environ.setdefault("AMADEUS_CREDENTIAL_BACKEND", "memory")
    from app.db import init_db
    from app.services.conversations import conversation_service
    from app.services.provider_runtime import deepseek_service
    from app.services.turn_pipeline.session_state import SessionState
    from foreground_gates import create_selected, load_selected

    async def untranslated(*_args, **_kwargs):
        return "（略）"

    await init_db()
    # Subtitles and titles are requests of their own; an experiment on her words does not pay for them.
    type(deepseek_service).translate_to_zh = staticmethod(untranslated)
    type(conversation_service).schedule_auto_title = staticmethod(lambda *_a, **_k: asyncio.get_running_loop().create_task(asyncio.sleep(0)))
    if new or not (await conversation_service.get_selected(owner, worldline)).get("provider_id"):
        await create_selected(owner, worldline, provider_id="deepseek", model_id=model, identity_mode=identity)
    state = SessionState(owner)
    state.worldline, state.identity_mode, state.enable_tts = worldline, identity, False
    state.api_key = os.environ.get("DEEPSEEK_API_KEY") or "no-key"
    await load_selected(state)
    state.provider_id, state.model, state.reasoning_effort = "deepseek", model, "high"
    return state


async def say(state, text: str) -> dict:
    from app.services.turn_pipeline.processor import processor_loop

    import spend

    SENT.clear()
    state.append_message({"role": "user", "content": text, "id": None})
    frames: asyncio.Queue = asyncio.Queue()
    await asyncio.wait_for(processor_loop(state, text, frames, state.current_epoch), 180)
    events = []
    while not frames.empty():
        events.append(frames.get_nowait()[1])
    if spend.refused:
        raise spend.OverLimit(spend.refused[-1])
    last = state.history[-1]
    return {"said": text, "reply": last["content"] if last["role"] == "assistant" else "", "sent": list(SENT), "events": events,
            "error": next((str(event) for event in events if event.get("type") == "error"), None)}


async def lines(given: list[str]):
    for text in given:
        yield text
    while not given and (text := (await asyncio.to_thread(input, "> ")).strip()):
        yield text


async def main(args) -> None:
    global BESIDE
    BESIDE = args.beside.read_text(encoding="utf-8").strip() if args.beside else ""
    state = await open_library(args.data, model=args.model, new=args.new)
    async for text in lines(args.lines):
        answer = await say(state, text)
        print(f"他：{text}\n她：{answer['reply'] or answer['error']}   （{len(answer['sent'])} 次请求）\n", flush=True)
        if args.sent:
            print(json.dumps(answer["sent"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("data", type=Path)
    parser.add_argument("lines", nargs="*")
    parser.add_argument("--beside", type=Path, help="a text file laid beside every line")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--new", action="store_true", help="begin a new conversation")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--sent", action="store_true", help="print the requests")
    chosen = parser.parse_args()
    connect(chosen.real)
    asyncio.run(main(chosen))
