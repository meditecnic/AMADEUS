"""How much of a conversation goes along word for word: by its size, not by the number of turns."""

from app import config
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


def is_long(rows: list[dict]) -> bool:
    return tokens(rows) > config.HISTORY_COMPRESS_TOKENS
