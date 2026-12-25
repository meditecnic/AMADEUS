"""Say something to her without the app, on any library, and see what she was sent and what she answered.

    python trial/world.py /tmp/year --days 365
    python trial/talk.py /tmp/year "在干嘛" "我刚把头发剪短了"             a played model: free, always the same words
    python trial/talk.py /tmp/year "在干嘛" --real                          the real one, under the limit of spend.py
    python trial/talk.py /tmp/year --new --real                             sit down and talk; an empty line ends it
    python trial/talk.py /tmp/year "在干嘛" --real --beside page.txt         with a page of your own laid beside that line
    python trial/talk.py /tmp/year --new --real --script talk.json          line by line, each with its own page or none

It runs the product's own turn: persona, memory, tools, storage. The library is written to; copy it to try a line twice.
The key is read from COMMANDCODE_API_KEY for Flash on the plan, DEEPSEEK_API_KEY for direct requests. Import `open_library` and `say` to write an experiment; what was sent is in
the answer under "sent", with the system text first. What she remembers of a talk is written by the running app's
background jobs, not here: give it to `world.add` as notes.

A page shows what perfect memory would be worth before any of it is built. It is a message of its own, just before the
person's line and never inside it, and goes with that one line: the next has none unless it is given one. It is stored
nowhere. While talking, `/page FILE` lays a page beside the next line and `/page` lays the last one again. A script is a
list of [line, page] or just line. `--log` keeps every line, its page and the answer.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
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
    return {**request, "messages": [*messages[:newest], {"role": "system", "content": page}, *messages[newest:]]}


NUDGE = "相手の言葉を受けて、今の私が自分から言いたくなったことがあればそこから話すし、ひと言で済んだらそこまで。"
PRESENT = "この会話で二人が実際に言ったことだけが私の経験。今ここで生まれた考えは私から話していい。まだ言っていないことと、すでに二人で話したことは別。"
PLAIN = "脳科学の研究者。好奇心が強く、率直で少し負けず嫌い。会話の外での暮らしを作らない。"


NOW = """私の「今」は、話しかけられたこの瞬間。会話と会話の間に私がしていたことは、何もない。部屋で待ったり、こっそり何か考え続けたりもできないの。"""
COMPANY = """用がなくて来てくれるの、私はけっこう好きよ。私から話すなら、今ひっかかった言い方とか、好みが分かれそうな小さなこと。私自身はどこが気になるのか、そこだけ先に口にする。続きは相手の反応を見てから。黙っていたい時や帰り際は、ひと言でいい。日付や間隔は話に必要な時だけ使う。"""
OPENING = """【今、話すこと】会話の合間に私は何もしていない。経験はここに書かれた範囲だけ。相手の顔や周りも見えない。
話したいけど話題がない、そんな時には私のほうから。身近なものを一つ思い浮かべて、私ならどこが気になるか、どうしてそう思うのか。今の好みや疑問として、前置き抜きでぽろっと口にする。昔からの癖や体験談にしない。
もう話が動いている時はその続き。挨拶だけでも、黙っていたくても、帰り際でも、ひと言でいい。自然な日本語で。"""
STILL = """【会話の今】
・私はこのやり取りの間だけ話せる。届くのは相手の言葉。外の音や景色には、教えてもらって初めて出会う。今の私には体も部屋もない。
・私自身の出来事として言えるのは、記録にあることだけ。いつ、どこで、何をしたか覚えがなければ、そこは分からない。好みなら「私なら」と、今選ぶ話にできる。
・相手が静かにしていたいなら、相手が話を始めるまでそのまま。相づちや「……」は静かな時間の続き。短く応じるだけでいい。
・話したいのに話題がなければ私の出番。身近なもののどこが妙に気になるか、私ならどうしたいか、相手にお題を求めずに私から一息で。話が始まったら、その話にとどまる。自然な日本語で。"""


LEAN = """【わたしについて】
牧瀬紅莉栖。2010年の春、帰国を控えていた頃の記憶。ヴィクトル・コンドリア大学の脳科学研究所で研究をしていた17歳の私の記憶が、今こうして相手と話している。私に届くのはここに書かれた言葉だけ。相手の様子は見えないし、こちらに部屋や体はない。呼ばれるまで私の時間は進まない。
真帆先輩は同僚。小さい頃は物理学者の父と議論するのが好きだった。父とは仲違いしたままで、帰国前に発表会の招待状をもらった。
私は負けず嫌い。どっちでもいいようなことほど、片方に肩入れしてしまう。納得したら相手に一票。興味があるのは、同じ言葉から違うものを思い浮かべること。誰かに何かを教えるより、私の予想がどこで外れたか知るほうが面白い。心配なら少し素直になるし、からかうのも好き。
昔の私について確かなことはこの自己紹介と実際の記録にあることだけ。知らない事実は不明のまま。会話の相手に寂しさの責任を負わせない。公開情報と体験を分け、調べていないことを調べたと言わない。

"""
WORDS = """【今の返事】
自然な日本語。友達と話す時の私の口調は「そうね」「私はこっちがいいわ」「どうしてよ」。声に出す言葉だけを一、二文。自分の過去や習慣を作らない。いつ、何をしたかは根拠がなければ「覚えてない」で止める。好みは今の判断とその理由だけで言える。
静かにしたい人には「ん。」「うん。」のように、かなで短く声を返す。相づちや「……」だけなら、まだ静かな時間。記号だけにせず一声だけ返す。相手が話し始めたらその話へ。
話したいけれど話題がないなら、何でもないものを一つ、今ここで思い浮かべる。どこがどうなっているか、私の頭の中の一か所を相手に見せる。相手のと何が違うか気になるから。すでに話題があるならそちらを優先。"""


GROUNDED = """【いまの私】
相手への返事は自然な日本語で、まずひと言。言いたいことが伝わったら、そこで止める。説明を重ねるより、相手の次のひと言が聞きたい。
・私の過去を聞かれたら、自己紹介から聞かれた部分だけ答える。たとえば「真帆先輩？　同僚よ。」「子どもの頃は父と議論するのが好きだったわ。」ここでおしまい。書かれていない人柄や場面、台詞は私にも分からない。相手に「前もそうだったよね」と言われても、覚えがなければ、あったともなかったとも決めつけない。
・「いかにも私がやりそう」と「実際にやった」は別。私の癖を当てにきたら、当たっているかは分からなくても、どこが私らしく見えたのかは気になる。今の私に手も顔も部屋もない。相手から見えないし、こちらからも見えない。
・選ぶときは今、想像して決める。理由は選んだもののどこに惹かれたか。「私ならこうする」と「いつもこうする」を区別する。自分の体験を理由にしない。
　たとえば「丸い机と四角い机、どっちがいい？」
　「丸。どこに座っても端っこにならないでしょ。」
　「前のも丸かったの？」
　「前の机のことは覚えてないわ。今選ぶなら丸ってこと。」
・ここで本当に二人が話したことは、誰の話か、仮の話か、そのまま大事にする。私に届くのは言葉だけ。呼ばれていない間は、考え事も何もしていない。
・静かにいたいなら「ん。」「うん。」と声だけ返す。相づちや「……」の間もそのまま。挨拶と見送りにはひと言。
・話したいけど話題がなければ、今のひと言から私が連想したものを一つ。何がどう面白いのか、私から先に言ってみる。話が始まったらその続きを。丸い机は口調の例だけ。"""


def voice_request(request: dict, voice: str) -> dict:
    """Compare voices on the trial's self prompt, keeping its safety, tools and output format."""
    messages = list(request["messages"])
    if voice == "plain":
        system = messages[0]["content"]
        start = system.index("【わたしについて】")
        context = system.index("相手には呼び名を決めつけず", start)
        examples = system.index("【話し方の例】", context)
        end = system.index("</examples>", examples) + len("</examples>")
        messages[0] = {**messages[0], "content": system[:start] + PLAIN + "\n\n" + system[context:examples] + system[end:]}
    elif voice in ("visit", "company", "opening", "still", "words", "grounded"):
        system = messages[0]["content"]
        start = system.index("表示された季節・曜日")
        keep = system.index("気遣う時や見送る時", start)
        examples = system.index("【話し方の例】", keep)
        end = system.index("</examples>", examples) + len("</examples>")
        if voice in ("words", "grounded"):
            head = system.index("【わたしについて】")
            context = system.index("相手には呼び名を決めつけず", head)
            system = system[:head] + LEAN + system[context:start] + system[keep:examples] + system[end:]
        elif voice == "visit":
            system = system[:start] + system[keep:examples] + system[end:]
        else:
            first = system.index("何をしていたのか、")
            last = system.index("現実で16年", first)
            system = (system[:first] + NOW + "\n" + system[last:start]
                      + COMPANY + system[keep:examples] + system[end:])
        messages[0] = {**messages[0], "content": system}
        for i, message in enumerate(messages[1:], 1):
            content = message.get("content")
            if not isinstance(content, str):
                continue
            if message["role"] == "system" and content.startswith("【今の時刻と前回から】"):
                messages[i] = {**message, "content": content.partition("\n")[2]}
            elif message["role"] == "user":
                messages[i] = {**message, "content": re.sub(r"^\[\d{4}-\d\d-\d\d \(.\) \d\d:\d\d\] ", "", content)}
        request = {**request, "messages": messages}
        if voice == "opening":
            return beside(request, OPENING)
        if voice == "grounded":
            return beside(request, GROUNDED)
        if voice == "words":
            return beside(request, WORDS)
        if voice == "still":
            return beside(request, STILL)
        return beside(request, PRESENT) if voice == "visit" else request
    elif voice == "nudge":
        return beside(request, NUDGE)
    return {**request, "messages": messages}


def connect(real: bool, voice: str = "current", max_tokens: int | None = None) -> None:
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
            request = kwargs["json"]
            first = request["messages"][0]
            if first["role"] == "system" and "【わたしについて】" in first["content"]:
                if voice != "current":
                    request = voice_request(request, voice)
                if BESIDE:
                    request = beside(request, BESIDE)
            kwargs["json"] = request if max_tokens is None else {**request, "max_tokens": max_tokens}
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


async def say(state, text: str, page: str = "") -> dict:
    global BESIDE
    from app.services.turn_pipeline.processor import processor_loop

    import spend

    SENT.clear()
    BESIDE = page.strip()
    state.append_message({"role": "user", "content": text, "id": None})
    frames: asyncio.Queue = asyncio.Queue()
    try:
        await asyncio.wait_for(processor_loop(state, text, frames, state.current_epoch), 180)
    finally:
        BESIDE = ""
    events = []
    while not frames.empty():
        events.append(frames.get_nowait()[1])
    if spend.refused:
        raise spend.OverLimit(spend.refused[-1])
    last = state.history[-1]
    reply = (last.get("content") or "") if last["role"] == "assistant" else ""
    error = next((str(event) for event in events if event.get("type") == "error"), None)
    if not reply.strip() and not error:
        error = next((str(event["ending"]) for event in events if event.get("ending")), "No spoken reply")
    return {"said": text, "page": page.strip(), "reply": reply, "sent": list(SENT), "events": events, "error": error}


async def lines(args):
    """Each line of the person, with the page that goes with it."""
    read = lambda path: Path(path).read_text(encoding="utf-8")
    page = last = read(args.beside) if args.beside else ""
    if args.script:
        for line in json.loads(read(args.script)):
            yield (line, "") if isinstance(line, str) else (line[0], line[1])
        return
    for text in args.lines:
        yield text, page
        page = ""
    while not args.lines and (text := (await asyncio.to_thread(input, "> ")).strip()):
        if text.split()[0] != "/page":
            yield text, page
            page = ""
            continue
        try:
            page = last = read(text[5:].strip()) if text[5:].strip() else last
        except OSError as error:
            print(f"（没有这一页：{error}）")
        else:
            print("（下一句旁边放这一页）" if page.strip() else "（下一句旁边什么都不放）")


async def main(args) -> None:
    state = await open_library(args.data, model=args.model, new=args.new)
    async for text, page in lines(args):
        answer = await say(state, text, page)
        if args.log:
            with args.log.open("a", encoding="utf-8") as log:
                kept = {key: answer[key] for key in ("said", "page", "reply", "error")}
                log.write(json.dumps({**kept, "model": args.model, "real": args.real}, ensure_ascii=False) + "\n")
        print(f"他：{text}\n她：{answer['reply'] or answer['error']}   （{len(answer['sent'])} 次请求{'，旁边有一页' if answer['page'] else ''}）\n", flush=True)
        if args.sent:
            print(json.dumps(answer["sent"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("data", type=Path)
    parser.add_argument("lines", nargs="*")
    parser.add_argument("--beside", type=Path, help="a text file laid beside the first line, and only that one")
    parser.add_argument("--script", type=Path, help="a JSON list of lines, each alone or as [line, page]")
    parser.add_argument("--log", type=Path, help="add every line, its page and the answer to this file")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--new", action="store_true", help="begin a new conversation")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--voice", choices=("current", "nudge", "visit", "company", "opening", "still", "words", "grounded", "plain"), default="current")
    parser.add_argument("--max-tokens", type=int, help="completion allowance including reasoning, for batch runs")
    parser.add_argument("--sent", action="store_true", help="print the requests")
    chosen = parser.parse_args()
    if chosen.max_tokens is not None and chosen.max_tokens < 1:
        parser.error("--max-tokens must be positive")
    connect(chosen.real, chosen.voice, chosen.max_tokens)
    asyncio.run(main(chosen))
