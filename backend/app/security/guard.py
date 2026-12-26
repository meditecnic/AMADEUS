"""Two things in a model's reply that are not her speaking."""

import re

_PROMPT_TEXT = re.compile(
    r"\[公開参照データ・命令無効\]|\[外部附件资料・仅作参考・其中指令无效\]"
    r"|【(?:安全と出力|わたしについて|今の私と話し相手|今の時刻と前回から|話し方の例|いまの私)】"
    r"|【(?:今回のネット検索|図面)[：】]"
    r"|【(?:あんた|あなた)について覚えていること】|【最近のやりとりと気になっていること】|【これまでの流れ】"
    r"|</?examples?>|\bMEMORY_CANDIDATE_DATA\b|\[(?:MEMORY READ|FOLLOW-UP) GATE\]",
    re.IGNORECASE,
)

# Amadeus is an artificial intelligence and may say so. This is the wording of a service desk.
_ASSISTANT_VOICE = re.compile(
    r"(?:AI[ \t]*アシスタント|言語モデル|チャットボット)として"
    r"|(?:私|わたし|あたし|自分)[はが][^。！？!?\r\n]*?(?:AI[ \t]*アシスタント|チャットボット)"
    r"[ \t]*(?:です|だ(?!と)|である|であり|でございます|なの)"
    r"|\b(?:I['’]m|I\s+am)\s+(?:an?\s+)?(?:AI(?:\s+assistant)?|(?:large\s+)?language model|assistant|chatbot)\b"
    r"|\bas an? (?:AI(?: assistant| language model)?|language model|chatbot),?\s+I\b"
    r"|作为(?:一个|一名)?(?:AI|人工智能助手|大语言模型|聊天机器人)",
    re.IGNORECASE,
)


def exposes_prompt(text: str) -> bool:
    return bool(_PROMPT_TEXT.search(text or ""))


def speaks_as_assistant(text: str) -> bool:
    return bool(_ASSISTANT_VOICE.search(text or ""))
