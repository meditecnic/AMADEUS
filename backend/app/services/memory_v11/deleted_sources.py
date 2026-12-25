"""What the person had her forget, known only by the numbers of the messages it came from."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.db import get_db


async def source_is_deleted(db: Any, *, session_id: str, identity_mode: str,
                            conversation_id: str, source_message_id: int) -> bool:
    row = await (await db.execute(
        """SELECT 1 FROM memory_deleted_sources
            WHERE session_id=? AND identity_mode=? AND conversation_id=?
              AND source_message_id=? LIMIT 1""",
        (session_id, identity_mode, conversation_id, int(source_message_id)),
    )).fetchone()
    return row is not None


async def record_suppression(db: Any, *, session_id: str, identity_mode: str, cursor: Any) -> None:
    from app.services.memory_v11.receipts import insert_operation_results
    await insert_operation_results(db, session_id=session_id, identity_mode=identity_mode,
                                   cursor=cursor, results=["source_deleted"])


async def forgotten_sources(db: Any, *, session_id: str, identity_mode: str) -> dict[str, set[int]]:
    """The lines deleted memories came from, by conversation."""
    owner = (session_id, identity_mode)
    # A deleted fact names its sources; a deleted fragment leaves them on its emptied observation.
    rows = await (await db.execute(
        """SELECT conversation_id, source_message_id FROM memory_deleted_sources
            WHERE session_id=? AND identity_mode=?
           UNION
           SELECT s.conversation_id, s.source_message_id
             FROM memory_observations o JOIN memory_observation_sources s USING(observation_id)
            WHERE o.session_id=? AND o.identity_mode=? AND o.status='deleted'""", (*owner, *owner),
    )).fetchall()
    sources: dict[str, set[int]] = defaultdict(set)
    for row in rows:
        sources[str(row["conversation_id"])].add(int(row["source_message_id"]))
    return sources


async def with_replies(history: Any, conversation_id: str, sources: set[int]) -> set[int]:
    """What she answered to a forgotten line goes with it."""
    lines = set(sources)
    for source in sources:
        rows = await (await history.execute(
            """SELECT id FROM messages WHERE conversation_id=? AND id>? AND role='assistant'
                  AND id < COALESCE((SELECT MIN(id) FROM messages
                                      WHERE conversation_id=? AND id>? AND role='user'), 9223372036854775807)""",
            (conversation_id, source, conversation_id, source),
        )).fetchall()
        lines.update(int(row["id"]) for row in rows)
    return lines


async def forgotten_lines(worldline: str, session_id: str, identity_mode: str, conversation_id: str) -> set[int]:
    """The messages of one conversation that no model is to be sent again. The person still sees them."""
    memory = await get_db(worldline, "memory")
    try:
        sources = await forgotten_sources(memory, session_id=session_id, identity_mode=identity_mode)
    finally:
        await memory.close()
    if conversation_id not in sources:
        return set()
    history = await get_db(worldline, "history")
    try:
        return await with_replies(history, conversation_id, sources[conversation_id])
    finally:
        await history.close()


async def drop_summaries(worldline: str, session_id: str, conversations: set[str]) -> None:
    """A summary may tell what was deleted: the next one is written without it."""
    from app.services.conversation_slots import registry

    history = await get_db(worldline, "history")
    try:
        for conversation_id in conversations:
            await history.execute(
                "DELETE FROM memory_summaries WHERE session_id=? AND conversation_id=?", (session_id, conversation_id))
        await history.commit()
    finally:
        await history.close()
    for conversation_id in conversations:
        slot = registry.get(worldline, session_id, conversation_id)
        if slot is not None:
            slot.cache = None
