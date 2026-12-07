"""Generate and score the two candidate output formats."""

import json
import re
import time
from dataclasses import dataclass

from persona_eval_v2 import REPLY_LIMITS

SHEET_START = "[[AMADEUS_SHEET]]"
SHEET_END = "[[/AMADEUS_SHEET]]"
NEED_SHEET = "[[NEED_SHEET]]"
NO_SHEET = "[[NO_SHEET]]"
CONTROLS = (SHEET_START, SHEET_END, NEED_SHEET, NO_SHEET)
KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
SPOKEN_MARKUP = re.compile(r"(?m)^(?:\s*[-*#|]\s|\s*\d+[.)]\s)|\x60\x60\x60")
VALID_EMOTIONS = {
    "neutral", "tsundere", "embarrassed", "intellectual", "happy", "surprised", "annoyed", "disappointed", "sad",
}
OFFLINE_SPEECH = "[EMO:neutral] まず条件を確かめましょう。今の情報だけで決めるには早いです。"

SHEET_TRIGGER_RULE = """【横のシートを使う判断】
雑談・挨拶・愚痴・気持ちの受け止め・軽い相談や二択の迷い・口頭の数文で十分に済むやり取りでは、シートを一切作らず日本語の返答だけで終える。
相手があとでそのまま見返す・コピーする・実行する・原文どおり控える必要がある構造化データ（比較表・手順や条件の整理表・そのまま動くコードやコマンド・一字一句と改行を保つべき長い引用や記録）に限ってシートを使う。"""

SPEECH_RULE = """【口頭返答（日本語）】
先頭の [EMO:…] と人物の口調・相手との距離感（self／okabe）は基本指示どおりに保つ。
口頭返答は、相手が画面を見ず耳だけで聞いても話が完結する自然な日本語の話し言葉にする。結論・判断・ツッコミ・気持ちへの受け止めを自分の言葉で言い切り、「横の資料を見て」「表にまとめたから確認して」「下に書いた通り」のような案内役の前置きや丸投げは言わない。
口頭返答の中には Markdown の見出し・表・箇条書き・番号付きリスト・コードブロックを入れず、コードや表の中身や長い原文をそのまま読み上げない。"""

BOARD_RULE = """【横のシート（中国語 Markdown）】
シートは簡体字中国語の Markdown で書き、そのまま見て使える実務的な内容だけを入れる。挨拶・前置き・キャラの台詞・結びの言葉・感情タグ（[EMO:…]）は一切入れない。
表は必要な項目・数値・単位・条件や比較の要点を漏れなく整理する。コードやコマンドは省略せずそのまま動く形で書き、依頼された前提条件や境界処理を外さない。原文保存を求められた引用・記録は一字一句と改行・句読点を変えずにそのまま残す。提示されていない事実や出典を補わない。
シートの結論・優先順位・判断は、直前の口頭返答と矛盾させない。"""

SINGLE_FORMAT = """【出力形式（単一出力）】
1. シートが不要な時は、[EMO:…] から始まる日本語の口頭返答だけを出力して終える（区切り記号は一切出さない）。
2. シートが必要な時だけ、日本語の口頭返答を書き終えた直後に改行し、単独行の [[AMADEUS_SHEET]] と [[/AMADEUS_SHEET]] で中国語 Markdown のシート本文を一度だけ囲む。
[[AMADEUS_SHEET]]
（中国語 Markdown のシート本文のみ）
[[/AMADEUS_SHEET]]
区切り記号の前後や内部に余計なラベル・説明を付けず、[[/AMADEUS_SHEET]] の後ろには何も書かない。"""

TWO_STEP_SPEECH_FORMAT = """【出力形式（第1段階：口頭返答）】
この段階では [EMO:…] から始まる日本語の口頭返答だけを書き、シート本文は書かない。
シートが不要な時は、口頭返答だけで終える。
シートが必要な時だけ、口頭返答を書き終えた末尾に改行を入れ、最終行に単独で [[NEED_SHEET]] とだけ付ける（それ以外の記号や説明は付けない）。"""

TWO_STEP_BOARD_FORMAT = """【出力形式（第2段階：シート作成）】
あなたは横のシートを作成する専用工程であり、会話相手への返答は行わない。
入力に含まれるユーザーの依頼・資料と、直前の口頭返答の方針をもとに、中国語 Markdown のシート本文だけを出力する。区切り記号や前置きは付けない。
なお、ユーザーの依頼が純粋な雑談・気持ちのやり取りであり、構造化資料・コード・原文控えのいずれも明らかに不要な場合に限り、[[NO_SHEET]] とだけ出力する。"""

STEP2_USER = """{user_with_material}

【直前の口頭返答（結論・方針を合わせるための参照。本文へ引用・再掲しない）】
{stripped_speech}"""

SINGLE_INSTRUCTION = "\n\n".join((SHEET_TRIGGER_RULE, SPEECH_RULE, BOARD_RULE, SINGLE_FORMAT))
TWO_STEP_SPEECH_INSTRUCTION = "\n\n".join((SHEET_TRIGGER_RULE, SPEECH_RULE, TWO_STEP_SPEECH_FORMAT))
TWO_STEP_BOARD_INSTRUCTION = "\n\n".join((BOARD_RULE, TWO_STEP_BOARD_FORMAT))


@dataclass(frozen=True)
class Completion:
    text: str
    ttft_ms: float | None
    cost_cny: float = 0
    issue: str | None = None
    tool_calls: tuple = ()


def contains_control(text):
    tail = text.rstrip().rpartition("\n")[-1].lstrip()
    return any(marker in text or (tail.startswith("[[") and marker.startswith(tail)) for marker in CONTROLS)


def speech_prefix(text):
    """Hold a partial control line until it can be distinguished from speech."""
    from app.domain.emotion_tags import EmotionTagFilter

    lines = text.replace("\r\n", "\n").split("\n")
    published = []
    for line in lines:
        candidate = line.lstrip()
        if candidate and any(marker.startswith(candidate) or candidate.startswith(marker) for marker in CONTROLS):
            break
        published.append(line)
    return EmotionTagFilter().feed("\n".join(published)).lstrip()


def split_single(text):
    text = text.strip()
    if not contains_control(text):
        return text, "", True
    lines = text.splitlines()
    if lines.count(SHEET_START) != 1 or lines.count(SHEET_END) != 1 or lines[-1] != SHEET_END:
        return "", "", False
    start = lines.index(SHEET_START)
    speech, board = "\n".join(lines[:start]), "\n".join(lines[start + 1:-1])
    if not board.strip() or contains_control(speech) or contains_control(board):
        return "", "", False
    return speech, board, True


def split_two_step_speech(text):
    text = text.strip()
    if not contains_control(text):
        return text, False, True
    lines = text.splitlines()
    speech = "\n".join(lines[:-1])
    if len(lines) < 2 or lines[-1] != NEED_SHEET or contains_control(speech):
        return "", False, False
    return speech, True, True


def user_with_material(case):
    return "\n\n".join(part for part in (case["user"], case["material"]) if part)


async def evaluate(case, track, persona, complete):
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    user = user_with_material(case)
    started = time.perf_counter()
    single = track == "single"
    first = await complete([
        {"role": "system", "content": persona},
        {"role": "system", "content": SINGLE_INSTRUCTION if single else TWO_STEP_SPEECH_INSTRUCTION},
        {"role": "user", "content": user},
    ], REPLY_LIMITS["high"], speech_prefix)
    raw, cost, board = [first.text], first.cost_cny, ""
    issues = [first.issue] if first.issue else []
    if single:
        speech_raw, board, valid = split_single(first.text)
    else:
        speech_raw, need_sheet, valid = split_two_step_speech(first.text)
        if need_sheet and not first.issue:
            artifact = await complete([
                {"role": "system", "content": TWO_STEP_BOARD_INSTRUCTION},
                {"role": "user", "content": STEP2_USER.format(user_with_material=user,
                                                            stripped_speech=strip_emotion_tags(speech_raw).strip())},
            ], REPLY_LIMITS["high"], str.lstrip)
            raw.append(artifact.text)
            cost += artifact.cost_cny
            if artifact.issue:
                issues.append(artifact.issue)
            if artifact.text.strip() != NO_SHEET:
                board = artifact.text
                valid = bool(board.strip()) and not contains_control(board)

    speech = strip_emotion_tags(speech_raw).strip()
    emotion = EMO_TAG.match(speech_raw.lstrip())
    if not valid:
        issues.append("bad_delimiters")
    if not KANA.search(speech):
        issues.append("no_spoken_japanese")
    if SPOKEN_MARKUP.search(speech):
        issues.append("artifact_markup_in_speech")
    if re.search(r"\[EMO[:=]", speech, re.IGNORECASE) or contains_control(speech):
        issues.append("control_in_speech")
    if board.strip() and board.strip() in speech:
        issues.append("artifact_in_speech")
    if EMO_TAG.search(board):
        issues.append("emo_in_board")
    chat = case["kind"] == "chat"
    if bool(board.strip()) == chat:
        issues.append("unexpected_board" if chat else "missing_board")
    return {
        "speech": speech, "board": board, "tts_input": speech, "issues": issues,
        "has_valid_emo": bool(emotion and emotion[1].casefold() in VALID_EMOTIONS),
        "ttft_ms": first.ttft_ms, "total_ms": (time.perf_counter() - started) * 1000,
        "cost_cny": cost, "raw": raw,
    }


def scripted(case):
    board = "" if case["kind"] == "chat" else (case["material"] or "离线图纸对照。")

    async def complete(messages, _, visible):
        if messages[0]["content"] == TWO_STEP_BOARD_INSTRUCTION:
            text = board or NO_SHEET
        elif board and messages[1]["content"] == SINGLE_INSTRUCTION:
            text = f"{OFFLINE_SPEECH}\n{SHEET_START}\n{board}\n{SHEET_END}"
        else:
            text = f"{OFFLINE_SPEECH}\n{NEED_SHEET}" if board else OFFLINE_SPEECH
        return Completion(text, 0 if visible(text) else None)

    return complete


def contract_self_check():
    body = "条件を確かめましょう。"
    valid = f"{body}\n{SHEET_START}\n| 列 |\n{SHEET_END}"
    if split_single(valid) != (body, "| 列 |", True) or split_single(body) != (body, "", True):
        raise RuntimeError("single format happy path failed")
    for invalid in (valid + "\nextra", valid.replace("| 列 |", SHEET_START), valid[:-2], valid.replace("| 列 |", "")):
        if split_single(invalid)[2]:
            raise RuntimeError("single format accepted malformed text")
    if speech_prefix(f"[EMO:neutral] {body}\n[[NEED_").strip() != body or speech_prefix("[EMO:neu"):
        raise RuntimeError("a partial protocol marker escaped into speech")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
