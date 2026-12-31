"""Persistent SQLite FTS5 search index for conversation history (`old_chats.find`).

Maintains a normalized CJK + Latin n-gram inverted index in `history.sqlite3` so
substring lookup scales to 100k+ messages without loading the `messages` table
into Python. Triggers track raw SQL mutations and delete index rows atomically
with message deletion; erasure paths run FTS5 `optimize` before WAL truncation
so no deleted text survives on disk.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from typing import Any

SEARCH_INDEX_VERSION = "1"
_POPULATE_BATCH_SIZE = 2000
_PENDING_BATCH_SIZE = 512

# Letters that are written in more than one way: wide, half-width, circled, or squeezed into one.
_VARIANTS = re.compile(r"[\u2100-\u214f\u2460-\u24ff\u3300-\u33ff\uff10-\uff5a\uff61-\uffdc]+")
_CJK_RUN = re.compile(r"[\u3041-\u309f\u30a1-\u30ff\u3400-\u9fff\uf900-\ufaff々\uac00-\ud7af]+")
# Non-CJK alphanumeric/letter runs (unicode61 splits on punctuation and '_').
_WORD_RUN = re.compile(r"[^\W_\u3041-\u309f\u30a1-\u30ff\u3400-\u9fff\uf900-\ufaff々\uac00-\ud7af]+")
# Cap per-token n-gram expansion so pathological giant blobs stay bounded.
_MAX_WORD_NGRAM_LEN = 64

HISTORY_SEARCH_INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_messages_session_created ON messages(session_id, created_at, id)",
    "CREATE INDEX IF NOT EXISTS idx_messages_session_role_conv ON messages(session_id, role, conversation_id, id)",
    "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(tokens, tokenize='unicode61', detail=none)",
    """CREATE TABLE IF NOT EXISTS messages_fts_pending (
        message_id INTEGER PRIMARY KEY,
        op TEXT NOT NULL CHECK(op IN ('upsert','delete'))
    )""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_ai
    AFTER INSERT ON messages WHEN new.role IN ('user','assistant') BEGIN
      INSERT OR REPLACE INTO messages_fts_pending(message_id, op) VALUES (new.id, 'upsert');
    END""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_au
    AFTER UPDATE OF content, translation, role ON messages WHEN new.role IN ('user','assistant') BEGIN
      INSERT OR REPLACE INTO messages_fts_pending(message_id, op) VALUES (new.id, 'upsert');
    END""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_au_nonchat
    AFTER UPDATE OF role ON messages WHEN new.role NOT IN ('user','assistant') BEGIN
      DELETE FROM messages_fts WHERE rowid = old.id;
      DELETE FROM messages_fts_pending WHERE message_id = old.id;
    END""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_ad
    AFTER DELETE ON messages BEGIN
      DELETE FROM messages_fts WHERE rowid = old.id;
      DELETE FROM messages_fts_pending WHERE message_id = old.id;
    END""",
)

HISTORY_SEARCH_INDEX_DDL = ";\n".join(HISTORY_SEARCH_INDEX_STATEMENTS) + ";\n"


def normalize_plain(text: str) -> str:
    """Normalize text for case-insensitive, NFKC-variant-folded substring comparison."""
    return _VARIANTS.sub(
        lambda found: unicodedata.normalize("NFKC", found[0]),
        unicodedata.normalize("NFC", text),
    ).lower()


def index_tokens(content: str, translation: str | None) -> str:
    """Produce space-separated FTS5 tokens supporting CJK 1/2/3+ char and Latin 2/3+ char substrings."""
    plain = normalize_plain(f"{content}\n{translation or ''}")
    tokens: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        if token not in seen:
            seen.add(token)
            tokens.append(token)

    for match in _CJK_RUN.finditer(plain):
        run = match.group(0)
        for char in run:
            add(char)
        for index in range(len(run) - 1):
            add(run[index : index + 2])

    for match in _WORD_RUN.finditer(plain):
        run = match.group(0)
        length = len(run)
        if length < 2:
            continue
        add(run)
        capped = run[:_MAX_WORD_NGRAM_LEN]
        capped_len = len(capped)
        if capped_len >= 2:
            for index in range(capped_len - 1):
                add(capped[index : index + 2])
        if capped_len >= 3:
            for index in range(capped_len - 2):
                add(capped[index : index + 3])

    return " ".join(tokens)


def fts_match_query(term: str) -> str | None:
    """Build a safe quoted FTS5 MATCH expression for a normalized substring term, or None if unindexable."""
    plain = normalize_plain(term)
    parts: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        if token not in seen:
            seen.add(token)
            escaped = token.replace('"', '""')
            parts.append(f'"{escaped}"')

    for match in _CJK_RUN.finditer(plain):
        run = match.group(0)
        if len(run) == 1:
            add(run)
        else:
            for index in range(len(run) - 1):
                add(run[index : index + 2])

    for match in _WORD_RUN.finditer(plain):
        run = match.group(0)
        length = len(run)
        if length < 2:
            continue
        if length == 2:
            add(run)
        else:
            capped = run[:_MAX_WORD_NGRAM_LEN]
            for index in range(len(capped) - 2):
                add(capped[index : index + 3])

    return " ".join(parts) if parts else None


def populate_fts_sync(connection: sqlite3.Connection) -> int:
    """Populate `messages_fts` from `messages` in bounded batches on a sync connection.

    Caller owns the surrounding transaction.
    """
    connection.execute("DELETE FROM messages_fts")
    connection.execute("DELETE FROM messages_fts_pending")
    indexed = 0
    last_id = 0
    while True:
        rows = connection.execute(
            """SELECT id, content, translation FROM messages
                WHERE role IN ('user','assistant') AND id > ?
                ORDER BY id LIMIT ?""",
            (last_id, _POPULATE_BATCH_SIZE),
        ).fetchall()
        if not rows:
            break
        batch = [(int(row[0]), index_tokens(str(row[1] or ""), row[2])) for row in rows]
        connection.executemany("INSERT INTO messages_fts(rowid, tokens) VALUES (?, ?)", batch)
        indexed += len(batch)
        last_id = batch[-1][0]
    connection.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('messages_fts_version', ?)",
        (SEARCH_INDEX_VERSION,),
    )
    return indexed


async def upsert_message_fts(
    db: Any,
    message_id: int,
    role: str,
    content: str,
    translation: str | None,
) -> None:
    """Synchronize one message row in `messages_fts` inside the caller's active transaction."""
    await db.execute("DELETE FROM messages_fts WHERE rowid=?", (message_id,))
    if role in ("user", "assistant"):
        await db.execute(
            "INSERT INTO messages_fts(rowid, tokens) VALUES (?, ?)",
            (message_id, index_tokens(content, translation)),
        )
    await db.execute("DELETE FROM messages_fts_pending WHERE message_id=?", (message_id,))


async def optimize_fts(db: Any) -> None:
    """Merge FTS5 segments inside the caller's transaction so erased text leaves disk pages."""
    exists = await (await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
    )).fetchone()
    if exists is not None:
        await db.execute("INSERT INTO messages_fts(messages_fts) VALUES('optimize')")


async def sync_pending_fts(db: Any) -> int:
    """Flush any rows queued by SQLite triggers (e.g. raw SQL updates) into `messages_fts`."""
    first = await (await db.execute("SELECT 1 FROM messages_fts_pending LIMIT 1")).fetchone()
    if first is None:
        return 0
    synced = 0
    while True:
        await db.execute("BEGIN IMMEDIATE")
        try:
            pending = list(await (await db.execute(
                "SELECT message_id, op FROM messages_fts_pending ORDER BY message_id LIMIT ?",
                (_PENDING_BATCH_SIZE,),
            )).fetchall())
            if not pending:
                await db.commit()
                break
            upsert_ids = [int(row["message_id"]) for row in pending if row["op"] == "upsert"]
            delete_ids = [int(row["message_id"]) for row in pending if row["op"] == "delete"]
            all_ids = [int(row["message_id"]) for row in pending]
            if delete_ids:
                marks = ",".join("?" * len(delete_ids))
                await db.execute(f"DELETE FROM messages_fts WHERE rowid IN ({marks})", delete_ids)
            if upsert_ids:
                marks = ",".join("?" * len(upsert_ids))
                rows = await (await db.execute(
                    f"""SELECT id, role, content, translation FROM messages
                         WHERE id IN ({marks})""",
                    upsert_ids,
                )).fetchall()
                present: set[int] = set()
                for row in rows:
                    mid = int(row["id"])
                    present.add(mid)
                    await db.execute("DELETE FROM messages_fts WHERE rowid=?", (mid,))
                    if row["role"] in ("user", "assistant"):
                        await db.execute(
                            "INSERT INTO messages_fts(rowid, tokens) VALUES (?, ?)",
                            (mid, index_tokens(str(row["content"] or ""), row["translation"])),
                        )
                missing = [mid for mid in upsert_ids if mid not in present]
                if missing:
                    missing_marks = ",".join("?" * len(missing))
                    await db.execute(f"DELETE FROM messages_fts WHERE rowid IN ({missing_marks})", missing)
            all_marks = ",".join("?" * len(all_ids))
            await db.execute(f"DELETE FROM messages_fts_pending WHERE message_id IN ({all_marks})", all_ids)
            await db.commit()
            synced += len(all_ids)
        except BaseException:
            await db.rollback()
            raise
    return synced


async def check_fts_integrity(db: Any) -> bool:
    """Return True iff `messages_fts`, its triggers, and FTS5 internal structure are intact."""
    try:
        objects = {
            (str(row[0]).lower(), str(row[1]).lower())
            for row in await (await db.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table','trigger')"
            )).fetchall()
        }
        required = {
            ("table", "messages_fts"),
            ("table", "messages_fts_pending"),
            ("trigger", "messages_fts_ai"),
            ("trigger", "messages_fts_au"),
            ("trigger", "messages_fts_au_nonchat"),
            ("trigger", "messages_fts_ad"),
        }
        if not required.issubset(objects):
            return False
        await db.execute("INSERT INTO messages_fts(messages_fts) VALUES('integrity-check')")
        return True
    except (sqlite3.DatabaseError, sqlite3.OperationalError):
        return False


async def rebuild_fts_index(db: Any) -> int:
    """Drop, recreate, and repopulate `messages_fts` atomically from `messages`."""
    await db.execute("BEGIN IMMEDIATE")
    try:
        for trigger in ("messages_fts_ai", "messages_fts_au", "messages_fts_au_nonchat", "messages_fts_ad"):
            await db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        fts_exists = await (await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
        )).fetchone()
        if fts_exists is not None:
            try:
                await db.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
            except (sqlite3.DatabaseError, sqlite3.OperationalError):
                pass
        try:
            await db.execute("DROP TABLE IF EXISTS messages_fts")
        except sqlite3.DatabaseError:
            await db.execute("PRAGMA writable_schema=ON")
            try:
                await db.execute(
                    "DELETE FROM sqlite_master WHERE name='messages_fts' OR name LIKE 'messages_fts_%'"
                )
            finally:
                await db.execute("PRAGMA writable_schema=RESET")
        await db.execute("DROP TABLE IF EXISTS messages_fts_pending")
        for statement in HISTORY_SEARCH_INDEX_STATEMENTS:
            await db.execute(statement)
        indexed = 0
        last_id = 0
        while True:
            rows = await (await db.execute(
                """SELECT id, content, translation FROM messages
                    WHERE role IN ('user','assistant') AND id > ?
                    ORDER BY id LIMIT ?""",
                (last_id, _POPULATE_BATCH_SIZE),
            )).fetchall()
            if not rows:
                break
            batch = [
                (int(row["id"]), index_tokens(str(row["content"] or ""), row["translation"]))
                for row in rows
            ]
            await db.executemany("INSERT INTO messages_fts(rowid, tokens) VALUES (?, ?)", batch)
            indexed += len(batch)
            last_id = batch[-1][0]
        await db.execute("INSERT INTO messages_fts(messages_fts) VALUES('optimize')")
        await db.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('messages_fts_version', ?)",
            (SEARCH_INDEX_VERSION,),
        )
        await db.commit()
        return indexed
    except BaseException:
        await db.rollback()
        raise
