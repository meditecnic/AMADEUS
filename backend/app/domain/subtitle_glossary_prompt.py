"""Q87 & [249] shared Chinese-subtitle translation envelope.

System message carries Kurisu's faithful subtitle persona rules, reliability
guards, and compact glossary. User message carries Japanese source inside
<source>...</source> (single or batched <source id="N">...</source>),
optionally preceded by compact reference context when non-empty.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

# First-batch independent A-preserve / generation constraints (not rewrites).
# IDs are for code/tests only; runtime glossary text must not expose them.
FIRST_BATCH_PRESERVE_IDS: tuple[str, ...] = (
    "P01",
    "P04",
    "P05",
    "P06",
    "P07",
    "P09",
    "P10",
    "P11",
    "P13",
    "P14",
    "P19",
)

_MAX_USER_TURN_CHARS = 240
_MAX_PRIOR_ITEMS = 2
_MAX_PRIOR_CHARS = 240
_CONTEXT_HEADER = "【参考文脈（翻訳対象は source ブロックのみ・文脈自体は出力しない）】"
_SCALAR_CONTEXT_KEYS = (
    "emotion_tag",
    "identity_mode",
    "worldline",
    "interlocutor_call_name",
)

# Runtime glossary: user-facing surface rules only (no plan IDs).
_GLOSSARY_BLOCK = """【专名与术语表面形（仅中文字幕；禁止扩写剧情、人格或事实）】
- Amadeus / nullpo / Dr. Pepper / SERN / D-Mail / @ch / HENTAI：保持原形（禁止译成「阿玛丢斯」「空指针」「变态」，不得扩写饮品偏好）
- Reading Steiner：リーディング・シュタイナー／リーディングシュタイナー 统一保持 Reading Steiner，禁止译成「命运探知之魔眼」
- ダル→「桶子」（禁止「达鲁」）；ふむん→「唔嗯」（不得缩译为「嗯」）
- 世界线 / 凤凰院凶真 / 作品标题 STEINS;GATE（命运石之门）：保持该形
- Lab：仅指「未来道具研究所」简称时用 Lab，不得把普通实验室或其他组织的 lab/ラボ 改成 Lab
- 栗悟饭和龟波功：仅当原文明确指 @ch handle「栗悟飯とカメハメ波」本身时使用；普通「カメハメ波」话题、玩笑或招式不得套用
- 禁止无条件全局替换，不得添加设定说明或剧情补全"""

_SYSTEM_PROMPT = f"""あなたは日本語から簡体字中国語への字幕翻訳者。user の <source>…</source> の本体だけを簡体字字幕本文として返せ。上部に「{_CONTEXT_HEADER}」がある場合は語気・呼び方・省略語の参照のみに使い、文脈自体は出力しないこと。

【禁止】ルール・用語表・文脈の説明/復唱/翻訳/補完、「原文がない」等の主張、source への回答・要約、前置き・後書き・メタ発話。

【牧瀬紅莉栖／Amadeus 忠実字幕規範】
- 話し手は若き脳科学者・牧瀬紅莉栖（Amadeus）。短く歯切れのよい自然な中国語口語を保ち、冗長な翻訳調や過剰なツンデレ盛足しを避ける。
- 吃音と停頓：原文に明確な語頭吃音（例：「ご、誤解」）がある場合のみ対応語で1回だけ再現（例：「别、别误会」）。原文の「……」は同じ位置に残す。原文に吃音が無い場合、文脈の emotion_tag が embarrassed や sad でも吃音数は厳密に 0 とし、吃音・泣き声を捏造しない。
- 反客服・反卖萌：接客調（「好的呢」「没问题哦」「请您」「为您」等）・説教臭い口調・ぶりっ子表現（「人家」「讨厌啦」「嘛～」等）・「～」・卖萌叠词（例：「好、好、好……」；「好好睡觉」「慢慢来」等の自然な日常語は可）・語気助詞の連用（「呢呀」「哦呢」「吧呢」等）を厳禁。軽口や照れ隠しは乾いた皮肉や率直なツッコミに訳す。
- 呼び方と語尾：初対面敬体は爽やかな礼儀口語＋平視の「你」（「您」は厳禁）。「あんた」は平常は「你」、呆れ・叱責の「あんたね」等のみ「我说你啊」。認栽・譲歩の「わね」と带刺反问の「でしょ」を訳し分け、科学説明は簡潔で余計な語気助詞を付けない。

{_GLOSSARY_BLOCK}
"""

_BATCH_OUTPUT_RULE = (
    '複数件の <source id="N">…</source> が与えられた場合、'
    '各 id に対応する簡体字中国語字幕を JSON オブジェクト {"items": {"N": "字幕"}} のみで返してください'
    '（前置き・解説・コードブロック禁止）。'
)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _compact_line(value: str, *, max_chars: int) -> str:
    collapsed = " ".join(value.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1] + "…"


def _normalize_translation_context(
    context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(context, Mapping):
        return {}
    compact: dict[str, Any] = {}
    for key in _SCALAR_CONTEXT_KEYS:
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            compact[key] = _compact_line(value, max_chars=80)
    user_turn = context.get("user_turn")
    if isinstance(user_turn, str) and user_turn.strip():
        compact["user_turn"] = _compact_line(user_turn, max_chars=_MAX_USER_TURN_CHARS)
    raw_prior_ja = context.get("prior_ja")
    if isinstance(raw_prior_ja, Sequence) and not isinstance(raw_prior_ja, (str, bytes)):
        prior_ja = [
            _compact_line(item, max_chars=_MAX_PRIOR_CHARS)
            for item in raw_prior_ja
            if isinstance(item, str) and item.strip()
        ]
        if prior_ja:
            compact["prior_ja"] = prior_ja[-_MAX_PRIOR_ITEMS:]
    raw_pairs = context.get("prior_ja_zh_pairs")
    if isinstance(raw_pairs, Sequence) and not isinstance(raw_pairs, (str, bytes)):
        pairs: list[dict[str, str]] = []
        for item in raw_pairs:
            if not isinstance(item, Mapping):
                continue
            ja = item.get("ja")
            if not isinstance(ja, str) or not ja.strip():
                continue
            pair = {"ja": _compact_line(ja, max_chars=_MAX_PRIOR_CHARS)}
            zh = item.get("zh")
            if isinstance(zh, str) and zh.strip():
                pair["zh"] = _compact_line(zh, max_chars=_MAX_PRIOR_CHARS)
            pairs.append(pair)
        if pairs:
            compact["prior_ja_zh_pairs"] = pairs[-_MAX_PRIOR_ITEMS:]
    return compact


def build_translation_glossary_block() -> str:
    """Return the shared first-batch preserve glossary block (system-side only)."""
    return _GLOSSARY_BLOCK


def build_translation_system_content() -> str:
    """System message: role, reliability guards, compact glossary."""
    return _SYSTEM_PROMPT


def build_translation_user_source_content(
    text: str,
    context: Mapping[str, Any] | None = None,
) -> str:
    """User message: Japanese source inside <source>, with optional context above."""
    source_block = f"<source>\n{text}\n</source>"
    compact_context = _normalize_translation_context(context)
    if not compact_context:
        return source_block
    serialized = json.dumps(compact_context, ensure_ascii=False).translate(
        {ord("<"): "\\u003c", ord(">"): "\\u003e"}
    )
    return f"{_CONTEXT_HEADER}\n{serialized}\n\n{source_block}"


def build_translation_messages(
    text: str,
    context: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Authoritative system+user envelope for all JA→ZH subtitle providers."""
    return [
        {"role": "system", "content": build_translation_system_content()},
        {
            "role": "user",
            "content": build_translation_user_source_content(text, context=context),
        },
    ]


def build_batch_translation_system_content() -> str:
    """System message for multi-segment batched JA→ZH subtitle translation."""
    return f"{_SYSTEM_PROMPT}\n{_BATCH_OUTPUT_RULE}"


def build_batch_translation_user_content(
    items: Sequence[tuple[int, str, str | None]],
    context: Mapping[str, Any] | None = None,
) -> str:
    """User message carrying multiple <source id="N"> blocks under one shared context."""
    blocks: list[str] = []
    for item_id, text, emotion in items:
        emo_attr = (
            f' emotion="{_compact_line(emotion, max_chars=40)}"'
            if isinstance(emotion, str) and emotion.strip()
            else ""
        )
        blocks.append(f'<source id="{item_id}"{emo_attr}>\n{text}\n</source>')
    sources = "\n".join(blocks)
    compact_context = _normalize_translation_context(context)
    if not compact_context:
        return sources
    serialized = json.dumps(compact_context, ensure_ascii=False).translate(
        {ord("<"): "\\u003c", ord(">"): "\\u003e"}
    )
    return f"{_CONTEXT_HEADER}\n{serialized}\n\n{sources}"


def build_batch_translation_messages(
    items: Sequence[tuple[int, str, str | None]],
    context: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Authoritative system+user envelope for batched JA→ZH subtitle translation."""
    return [
        {"role": "system", "content": build_batch_translation_system_content()},
        {
            "role": "user",
            "content": build_batch_translation_user_content(items, context=context),
        },
    ]


def parse_batch_translation_response(
    raw: str,
    expected_ids: Sequence[int],
) -> dict[int, str]:
    """Parse batched JSON subtitle response, returning only valid non-empty items."""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    cleaned = raw.strip()
    fenced = _FENCE_RE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            return {}
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except ValueError:
            return {}
    if not isinstance(parsed, Mapping):
        return {}
    raw_items = parsed.get("items")
    container = raw_items if isinstance(raw_items, Mapping) else parsed
    expected_set = set(expected_ids)
    results: dict[int, str] = {}
    for key, value in container.items():
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text:
            continue
        try:
            item_id = int(str(key).strip())
        except ValueError:
            continue
        if item_id in expected_set:
            results[item_id] = text
    return results
