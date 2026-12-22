"""How much of a conversation goes along word for word: by its size, not by the number of turns."""

from app import config, models
from app.services.prompt_compiler import PromptCompiler


def tokens(rows: list[dict]) -> int:
    return sum(PromptCompiler._estimate_tokens(str(row.get("content") or "")) for row in rows)


def newest(rows: list[dict], budget: int) -> list[dict]:
    """The newest rows that fit, from a user's message on. The last exchange always stays."""
    start = len(rows)
    left = budget
    while start and (left := left - tokens(rows[start - 1:start])) >= 0:
        start -= 1
    last_question = max((i for i, row in enumerate(rows) if row.get("role") == "user"), default=0)
    while 0 < start < last_question and rows[start].get("role") != "user":
        start += 1
    return rows[min(start, last_question):]


async def word_for_word(session_id: str, worldline: str, conversation_id: str | None) -> list[dict]:
    """What a conversation starts with after a restart; anything older is in its summary."""
    rows = await models.get_messages_after(session_id, worldline, conversation_id or "", 0)
    return newest(rows, config.HISTORY_COMPRESS_TOKENS)


def is_long(rows: list[dict]) -> bool:
    return tokens(rows) > config.HISTORY_COMPRESS_TOKENS
