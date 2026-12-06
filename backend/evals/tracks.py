"""Stream the two candidate output formats and prepare blinded review rows."""

import json
import re
import time
from dataclasses import dataclass

SPEECH = "<<<SPEECH>>>"
BOARD = "<<<BOARD>>>"
END = "<<<END>>>"
KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
SPOKEN_MARKUP = re.compile(r"(?m)^(?:\s*[-*#|]\s|\s*\d+[.)]\s)|\x60\x60\x60")
SHARED = (
    "日本語で相手に直接話しかける。依頼の要点に先に触れ、口に出して自然な短い返答にする。"
    "返答だけで主張と理由が伝わるようにする。見出しや箇条書き、接客調の定型句は話さない。"
    "以下の出力形式を優先し、感情タグは付けない。"
)
ARTIFACT = (
    "資料は中国語の Markdown で作る。コード・表・長い引用は資料に置く。"
    "引用は提示された原文と改行を保つ。不明な出典や内容を補わない。"
)
OFFLINE_SPEECH = "まず条件を確かめましょう。今の情報だけで決めるには早いです。"


@dataclass(frozen=True)
class Completion:
    text: str
    ttft_ms: float | None
    cost_cny: float = 0


def speech_prefix(text):
    if not text.startswith(SPEECH):
        return ""
    tail = text[len(SPEECH):]
    # Wait when a delimiter may still be split across chunks.
    return tail.split("<", 1)[0].lstrip()


def split_single(text):
    match = re.fullmatch(
        r"\s*" + SPEECH + r"\n(.*?)\n" + BOARD + r"\n(.*?)\n" + END + r"\s*",
        text,
        flags=re.DOTALL,
    )
    if match is None or any(mark in part for part in match.groups() for mark in (SPEECH, BOARD, END)):
        return "", "", False
    return match[1].strip(), match[2].strip(), True


async def evaluate(case, track, persona, complete):
    chat = case["kind"] == "chat"
    user = case["user"]
    if case["material"]:
        user += "\n\n資料\n" + case["material"]
    prompts = [{"role": "system", "content": persona}, {"role": "user", "content": user}]
    started = time.perf_counter()

    def with_instruction(instruction):
        return [*prompts[:1], {"role": "system", "content": instruction}, prompts[1]]

    if track == "single" and not chat:
        output = await complete(
            with_instruction(SHARED + ARTIFACT + "\n次の区切りをそれぞれ単独行で一度ずつ出す。\n"
                             + SPEECH + "\n日本語の発話\n" + BOARD + "\n資料\n" + END),
            1400, speech_prefix,
        )
        speech, board, valid = split_single(output.text)
        raw = [output.text]
        ttft = output.ttft_ms
        cost = output.cost_cny
    else:
        output = await complete(with_instruction(SHARED + "発話の本文だけを返す。"), 1024, str.lstrip)
        speech, board, valid = output.text.strip(), "", True
        raw = [output.text]
        ttft = output.ttft_ms
        cost = output.cost_cny
        if not chat:
            artifact = await complete(
                with_instruction(ARTIFACT + "感情タグ、発話、前置きを付けず、資料の本文だけを返す。"),
                1200, str.lstrip,
            )
            board = artifact.text.strip()
            cost += artifact.cost_cny
            raw.append(artifact.text)

    issues = []
    if not valid:
        issues.append("bad_delimiters")
    if not KANA.search(speech):
        issues.append("no_spoken_japanese")
    if SPOKEN_MARKUP.search(speech) or any(marker in speech for marker in (SPEECH, BOARD, END)):
        issues.append("artifact_markup_in_speech")
    if board and board in speech:
        issues.append("artifact_in_speech")
    if bool(board) == chat:
        issues.append("unexpected_board" if chat else "missing_board")
    return {
        "speech": speech, "board": board, "tts_input": speech, "issues": issues,
        "ttft_ms": ttft, "total_ms": (time.perf_counter() - started) * 1000,
        "cost_cny": cost, "raw": raw,
    }


async def scripted(messages, _, visible):
    instruction = messages[1]["content"]
    user = messages[-1]["content"]
    material = user.partition("\n\n資料\n")[2]
    if SPEECH in instruction:
        text = f"{SPEECH}\n{OFFLINE_SPEECH}\n{BOARD}\n{material}\n{END}"
    elif "資料の本文だけ" in instruction:
        text = material
    else:
        text = OFFLINE_SPEECH
    return Completion(text, 0 if visible(text) else None)


def contract_self_check():
    body = "条件を確かめましょう。"
    valid = f"{SPEECH}\n{body}\n{BOARD}\n| 列 |\n{END}"
    if split_single(valid) != (body, "| 列 |", True):
        raise RuntimeError("single format happy path failed")
    for invalid in (body, valid + "\nextra", valid.replace("| 列 |", BOARD), valid[:-2]):
        if split_single(invalid)[2]:
            raise RuntimeError("single format accepted malformed text")
    if speech_prefix(SPEECH + "\n" + body + "\n<<").strip() != body:
        raise RuntimeError("split delimiter escaped into the speech stream")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
