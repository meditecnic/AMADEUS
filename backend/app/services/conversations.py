"""Durable conversation ownership and selection within isolated worldlines."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from collections.abc import Mapping
from itertools import chain, repeat
from typing import NotRequired, TypedDict

from app import config
from app.db import (
    DEFAULT_IDENTITY_MODE,
    DEFAULT_DB_BUDGET_SECONDS,
    IdentityMode,
    Worldline,
    default_conversation_id,
    get_db,
    normalize_identity_mode,
    normalize_worldline,
)
from app.services.conversation_admission import conversation_admission
from app.domain.emotion_tags import EMO_TAG
from app.services.conversation_erasure import ErasureProgress, history_erasure_cursor


logger = logging.getLogger(__name__)
DEFAULT_CONVERSATION_TITLE = "Default Conversation"
NEW_CONVERSATION_TITLE = "New Conversation"
RECENT_RUNTIME_SECONDS = 0.1


class ConversationNotFound(LookupError):
    pass


class IdentityModeImmutableError(ValueError):
    """identity_mode cannot be changed after conversation creation (Q21)."""


class ConversationRecord(TypedDict):
    id: str
    session_id: str
    title: str
    title_source: str
    is_default: bool
    is_pinned: bool
    provider_id: str | None
    model_id: str | None
    identity_mode: IdentityMode
    identity_acknowledged: bool
    created_at: str
    updated_at: str
    last_active_at: str
    worldline: Worldline
    match_snippet: NotRequired[str]
    is_selected: NotRequired[bool]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(row, worldline: str) -> ConversationRecord:
    result = dict(row)
    # Pre-v4 rows should not appear after migration; default for safety.
    mode = result.get("identity_mode") or DEFAULT_IDENTITY_MODE
    return {
        "id": str(result["id"]),
        "session_id": str(result["session_id"]),
        "title": str(result["title"]),
        "title_source": str(result["title_source"]),
        "is_default": bool(result["is_default"]),
        "is_pinned": bool(result["is_pinned"]),
        "provider_id": result.get("provider_id"),
        "model_id": result.get("model_id"),
        "identity_mode": normalize_identity_mode(str(mode)),
        # IDENTITY-ACK-01: pre-v7 rows default to "never explained" (False).
        "identity_acknowledged": bool(result.get("identity_acknowledged") or 0),
        "created_at": str(result["created_at"]),
        "updated_at": str(result["updated_at"]),
        "last_active_at": str(result["last_active_at"]),
        "worldline": normalize_worldline(worldline),
    }

_REPAIR_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
_REPAIR_MAX_DELAY = 30.0

class ConversationService:
    def __init__(self) -> None:
        self._title_tasks: dict[tuple[str, str, str, int | None], asyncio.Task] = {}
        self._repairs: set[asyncio.Task] = set()

    async def create(
        self,
        session_id: str,
        worldline: str,
        *,
        reuse_empty: bool = False,
        title: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        identity_mode: str | None = None,
    ) -> ConversationRecord:
        wl = normalize_worldline(worldline)
        mode = normalize_identity_mode(identity_mode)
        conversation_id = str(uuid.uuid4())
        clean_title = (title or "").strip() or NEW_CONVERSATION_TITLE
        title_source = "manual" if title and title.strip() else "auto"
        db = await get_db(wl, "history")
        try:
            if reuse_empty and title_source == "auto":
                from app.services.conversation_slots import registry

                # Serialize the lookup and insert so overlapping clicks share the same empty row.
                await db.execute("BEGIN IMMEDIATE")
                candidates = await (await db.execute(
                    """SELECT * FROM conversations c
                       WHERE session_id=? AND identity_mode=? AND title_source='auto' AND title=? AND is_pinned=0
                         AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=c.id)
                         AND NOT EXISTS (SELECT 1 FROM attachments WHERE conversation_id=c.id)
                       ORDER BY last_active_at DESC, created_at DESC""",
                    (session_id, mode, NEW_CONVERSATION_TITLE),
                )).fetchall()
                for row in candidates:
                    key = (wl, session_id, str(row["id"]))
                    if not registry.sealed(*key) and not registry.busy(*key):
                        # Reused, it is as good as new: at the top of the list, on the model a new one would get.
                        reused = await (await db.execute(
                            """UPDATE conversations
                               SET provider_id=?,model_id=?,last_active_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                               WHERE id=? RETURNING *""",
                            (provider_id, model_id, row["id"]),
                        )).fetchone()
                        await db.commit()
                        return _record(reused, wl)

            await db.execute(
                """INSERT INTO conversations(
                       id,session_id,title,title_source,is_default,is_pinned,
                       provider_id,model_id,identity_mode
                   ) VALUES(?,?,?,?,0,0,?,?,?)""",
                (
                    conversation_id,
                    session_id,
                    clean_title,
                    title_source,
                    provider_id,
                    model_id,
                    mode,
                ),
            )
            await db.commit()
        finally:
            await db.close()
        return await self.require_owned(conversation_id, session_id, wl)

    async def runtime_of(self, record: Mapping[str, object] | None, session_id: str) -> tuple[str, str]:
        """The model a conversation talks to: its own, else the one the person used last in either world line."""
        if record is not None and record.get("provider_id"):
            return str(record["provider_id"]), str(record.get("model_id") or config.DEEPSEEK_MODEL)
        from app.services.model_catalog import ModelUnavailableError
        from app.services.provider_runtime import provider_registry

        used: list[tuple[str, str, str]] = []
        for worldline in ("steins_gate", "beta"):
            try:
                db = await get_db(worldline, "history", budget=RECENT_RUNTIME_SECONDS)
                try:
                    rows = await (await db.execute(
                        """SELECT MAX(last_active_at),provider_id,model_id FROM conversations
                           WHERE session_id=? AND provider_id IS NOT NULL AND model_id IS NOT NULL
                           GROUP BY provider_id,model_id""", (session_id,),
                    )).fetchall()
                finally:
                    await db.close()
            except sqlite3.OperationalError:
                continue  # A switch must not wait for the other world line's database.
            used.extend((str(row[0]), str(row[1]), str(row[2])) for row in rows)
        for _at, provider_id, model_id in sorted(used, reverse=True):
            try:
                provider_registry.snapshot(provider_id, model_id)
            except (KeyError, ModelUnavailableError):
                continue
            return provider_id, model_id
        return "deepseek", config.DEEPSEEK_MODEL

    async def count_using(self, session_id: str, provider_id: str) -> int:
        """The conversations `move_runtime` would move."""
        count = 0
        for worldline in ("steins_gate", "beta"):
            db = await get_db(worldline, "history")
            try:
                row = await (await db.execute(
                    "SELECT COUNT(*) FROM conversations WHERE session_id=? AND provider_id=?", (session_id, provider_id),
                )).fetchone()
                count += int(row[0]) if row else 0
            finally:
                await db.close()
        return count

    async def move_runtime(self, session_id: str, from_provider_id: str, provider_id: str, model_id: str) -> int:
        moved = 0
        for worldline in ("steins_gate", "beta"):
            db = await get_db(worldline, "history")
            try:
                cursor = await db.execute(
                    "UPDATE conversations SET provider_id=?,model_id=?,updated_at=? WHERE session_id=? AND provider_id=?",
                    (provider_id, model_id, _utc_now(), session_id, from_provider_id),
                )
                await db.commit()
                moved += cursor.rowcount
            finally:
                await db.close()
        return moved

    async def get_or_create_default(self, session_id: str, worldline: str) -> ConversationRecord:
        wl = normalize_worldline(worldline)
        db = await get_db(wl, "history")
        try:
            row = await (
                await db.execute(
                    "SELECT * FROM conversations WHERE session_id=? AND is_default=1",
                    (session_id,),
                )
            ).fetchone()
            if row is None:
                control = await get_db("steins_gate", "control")
                try:
                    prior_selection = await (
                        await control.execute(
                            """SELECT 1 FROM session_conversation_selections
                               WHERE session_id=? AND worldline=?""",
                            (session_id, wl),
                        )
                    ).fetchone()
                finally:
                    await control.close()
                if prior_selection is not None:
                    raise ConversationNotFound("default conversation was removed")
                conversation_id = default_conversation_id(session_id, wl)
                await db.execute(
                    """INSERT OR IGNORE INTO conversations(
                           id,session_id,title,title_source,is_default,is_pinned,identity_mode
                       ) VALUES(?,?,?,'auto',1,0,?)""",
                    (
                        conversation_id,
                        session_id,
                        DEFAULT_CONVERSATION_TITLE,
                        DEFAULT_IDENTITY_MODE,
                    ),
                )
                await db.commit()
                row = await (
                    await db.execute(
                        "SELECT * FROM conversations WHERE session_id=? AND is_default=1",
                        (session_id,),
                    )
                ).fetchone()
            if row is None:
                raise RuntimeError(f"failed to create default conversation for {session_id!r}")
            return _record(row, wl)
        finally:
            await db.close()

    async def require_owned(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        *,
        budget: float = DEFAULT_DB_BUDGET_SECONDS,
    ) -> ConversationRecord:
        wl = normalize_worldline(worldline)
        db = await get_db(wl, "history", budget=budget)
        try:
            row = await (
                await db.execute(
                    "SELECT * FROM conversations WHERE id=? AND session_id=?",
                    (conversation_id, session_id),
                )
            ).fetchone()
            if row is None:
                raise ConversationNotFound(
                    f"conversation {conversation_id!r} is not owned by session {session_id!r} in {wl}"
                )
            return _record(row, wl)
        finally:
            await db.close()

    async def mark_identity_acknowledged(
        self,
        session_id: str,
        worldline: str,
        conversation_id: str,
    ) -> None:
        """IDENTITY-ACK-01: one-way False→True on the owned conversation row only.

        No global state, no memory-system writes; conversation binding keeps the
        flag scoped per (session, worldline, identity_mode) automatically.
        """
        wl = normalize_worldline(worldline)
        db = await get_db(wl, "history")
        try:
            await db.execute(
                "UPDATE conversations SET identity_acknowledged=1 "
                "WHERE id=? AND session_id=?",
                (conversation_id, session_id),
            )
            await db.commit()
        finally:
            await db.close()

    async def list_for_session(
        self,
        session_id: str,
        worldline: str,
        *,
        query: str | None = None,
    ) -> list[ConversationRecord]:
        wl = normalize_worldline(worldline)
        await self.get_selected(session_id, wl)
        db = await get_db(wl, "history")
        try:
            from app.services.conversation_slots import registry

            term = (query or "").strip()
            if not term:
                rows = await (await db.execute(
                    """SELECT * FROM conversations WHERE session_id=?
                       ORDER BY is_pinned DESC, last_active_at DESC, created_at DESC LIMIT 200""",
                    (session_id,),
                )).fetchall()
                return [_record(row, wl) for row in rows
                        if not registry.deleting(wl, session_id, str(row["id"]))]

            needle = term.lower()

            def excerpt(role: str, content: str, translation: str | None) -> str | None:
                if role == "assistant":
                    content = EMO_TAG.sub("", content).strip()
                for text in (content, translation):
                    if not text or (pos := text.lower().find(needle)) < 0:
                        continue
                    start = max(0, pos - 10)
                    end = pos + min(len(term), 48) + 20
                    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
                return None

            await db.create_function("excerpt", 3, excerpt, deterministic=True)
            rows = await (await db.execute(
                """SELECT c.*, (
                       SELECT excerpt(role, content, translation) AS snippet FROM messages
                       WHERE conversation_id=c.id AND session_id=c.session_id
                         AND role IN ('user','assistant') AND snippet IS NOT NULL
                       ORDER BY id DESC LIMIT 1
                   ) AS hit
                   FROM conversations c
                   WHERE c.session_id=:session AND (instr(lower(c.title), lower(:term)) > 0 OR hit IS NOT NULL)
                   ORDER BY c.is_pinned DESC, c.last_active_at DESC, c.created_at DESC LIMIT 200""",
                {"session": session_id, "term": term},
            )).fetchall()
            matches = []
            for row in rows:
                if registry.sealed(wl, session_id, str(row["id"])):
                    continue
                record = _record(row, wl)
                if row["hit"] is not None:
                    record["match_snippet"] = row["hit"]
                matches.append(record)
            return matches
        finally:
            await db.close()

    async def update(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        changes: Mapping[str, object],
    ) -> ConversationRecord:
        wl = normalize_worldline(worldline)
        await self.require_owned(conversation_id, session_id, wl)
        if "identity_mode" in changes:
            raise IdentityModeImmutableError(
                "identity_mode cannot be changed after conversation creation"
            )
        assignments: list[str] = []
        values: list[object] = []
        if "title" in changes:
            title = str(changes["title"] or "").strip()
            if not title:
                raise ValueError("title must not be empty")
            assignments.extend(["title=?", "title_source='manual'"])
            values.append(title)
        if "is_pinned" in changes:
            assignments.append("is_pinned=?")
            values.append(1 if changes["is_pinned"] else 0)
        if "provider_id" in changes:
            assignments.append("provider_id=?")
            values.append(changes["provider_id"])
        if "model_id" in changes:
            assignments.append("model_id=?")
            values.append(changes["model_id"])
        if not assignments:
            return await self.require_owned(conversation_id, session_id, wl)
        assignments.append("updated_at=?")
        values.append(_utc_now())
        values.extend([conversation_id, session_id])
        db = await get_db(wl, "history")
        try:
            async with db.execute(
                f"UPDATE conversations SET {', '.join(assignments)} "
                "WHERE id=? AND session_id=? RETURNING *",
                values,
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                raise ConversationNotFound(
                    f"conversation {conversation_id!r} is not owned by session {session_id!r} in {wl}"
                )
            updated = _record(row, wl)
            await db.commit()
            return updated
        finally:
            await db.close()

    async def set_auto_title(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        title: str,
        *,
        expected_erasure: int,
    ) -> ConversationRecord:
        wl = normalize_worldline(worldline)
        clean = title.strip()
        if not clean:
            raise ValueError("title must not be empty")
        async with conversation_admission(wl, session_id, conversation_id):
            if await history_erasure_cursor(wl, session_id, conversation_id) == expected_erasure:
                db = await get_db(wl, "history")
                try:
                    await db.execute(
                        """UPDATE conversations SET title=?,updated_at=?
                           WHERE id=? AND session_id=? AND title_source='auto' AND title IN (?,?)""",
                        (clean, _utc_now(), conversation_id, session_id,
                         NEW_CONVERSATION_TITLE, DEFAULT_CONVERSATION_TITLE),
                    )
                    await db.commit()
                finally:
                    await db.close()
        return await self.require_owned(conversation_id, session_id, wl)

    async def generate_auto_title(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        *,
        user_text: str,
        assistant_text: str,
        api_key: str,
        provider_snapshot,
        expected_erasure: int | None = None,
    ) -> ConversationRecord:
        record = await self.require_owned(conversation_id, session_id, worldline)
        if record["title_source"] != "auto" or record["title"] not in (NEW_CONVERSATION_TITLE, DEFAULT_CONVERSATION_TITLE):
            return record
        if expected_erasure is None:
            expected_erasure = await history_erasure_cursor(worldline, session_id, conversation_id)
        from app.services.provider_registry import ProviderTask

        provider_snapshot.require(ProviderTask.TITLE)
        from app.services.model_usage import usage_scope

        with usage_scope(source="title", worldline=worldline, conversation_id=conversation_id):
            payload = await provider_snapshot.adapter.complete_json(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "请为这段对话生成简洁、具体的中文标题。"
                            "只返回 JSON 对象，格式为 {\"title\": \"...\"}。"
                            "不要使用泛化标题，不要超过 20 个汉字。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"用户：{user_text}\n红莉栖：{assistant_text}",
                    },
                ],
                api_key=api_key,
                model=provider_snapshot.model_id,
                temperature=0.1,
            )
        title = str(payload.get("title") or "").strip().replace("\n", " ")
        if not title:
            raise ValueError("provider returned an empty conversation title")
        return await self.set_auto_title(
            conversation_id,
            session_id,
            worldline,
            title[:80],
            expected_erasure=expected_erasure,
        )

    async def retitle_after_truncate(self, record, session_id: str, worldline: str) -> None:
        if record["title_source"] != "auto":
            return
        from app.services.credentials import credential_store
        from app.services.model_catalog import ModelUnavailableError
        from app.services.provider_runtime import provider_registry

        cid = record["id"]
        scope = (session_id, cid)
        db = await get_db(worldline, "history")
        try:
            rows = list(await (await db.execute(
                """SELECT role,content FROM messages WHERE session_id=? AND conversation_id=?
                   AND id >= (SELECT MAX(id) FROM messages WHERE session_id=? AND conversation_id=? AND role='user')
                   ORDER BY id""", (*scope, *scope),
            )).fetchall())
        finally:
            await db.close()
        if not rows:
            return
        try:
            provider = provider_registry.snapshot(*await self.runtime_of(record, session_id))
        except (KeyError, ModelUnavailableError):
            return
        key = credential_store.get(provider.provider_id)
        if provider.credential_required and not key:
            return
        self.schedule_auto_title(
            cid, session_id, worldline, user_text=rows[0]["content"],
            assistant_text="\n".join(row["content"] for row in rows if row["role"] == "assistant"),
            api_key=key or "", provider_snapshot=provider,
            expected_erasure=await history_erasure_cursor(worldline, session_id, cid),
        )

    def schedule_auto_title(self, conversation_id: str, session_id: str, worldline: str, **kwargs) -> asyncio.Task:
        key = (conversation_id, session_id, worldline, kwargs.get("expected_erasure"))
        if key in self._title_tasks:
            return self._title_tasks[key]
        task = asyncio.create_task(self.generate_auto_title(conversation_id, session_id, worldline, **kwargs))
        self._title_tasks[key] = task

        def finished(completed: asyncio.Task) -> None:
            self._title_tasks.pop(key, None)
            try:
                completed.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("automatic conversation title skipped: %s", type(exc).__name__)

        task.add_done_callback(finished)
        return task

    async def close(self) -> None:
        tasks = [*self._title_tasks.values(), *self._repairs]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def delete(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        *,
        forget_long_term: bool = False,
        progress: ErasureProgress | None = None,
    ) -> None:
        wl = normalize_worldline(worldline)
        record = await self.require_owned(conversation_id, session_id, wl)
        from app.services.conversation_erasure import request_erasure
        await request_erasure(session_id=session_id, identity_mode=str(record['identity_mode']),
                              worldline=wl, conversation_id=conversation_id,
                              action='delete', forget_long_term=forget_long_term, progress=progress)

    async def neighbor(self, conversation_id: str, session_id: str, worldline: str) -> str | None:
        rows = await self.list_for_session(session_id, worldline)
        ids = [str(row["id"]) for row in rows]
        if conversation_id not in ids:
            return None
        index = ids.index(conversation_id)
        return ids[index + 1] if index + 1 < len(ids) else ids[index - 1] if index > 0 else None

    async def forget(
        self,
        conversation_id: str,
        session_id: str,
        worldline: str,
        *,
        forget_long_term: bool = False,
        progress: ErasureProgress | None = None,
    ) -> dict[str, int]:
        wl = normalize_worldline(worldline)
        record = await self.require_owned(conversation_id, session_id, wl)
        from app.services.conversation_erasure import request_erasure
        return await request_erasure(session_id=session_id, identity_mode=str(record['identity_mode']),
                                     worldline=wl, conversation_id=conversation_id,
                                     action='forget', forget_long_term=forget_long_term, progress=progress)

    async def replace_selection(self, session_id: str, worldline: str, expected: str, replacement: str) -> bool:
        wl = normalize_worldline(worldline)
        db = await get_db("steins_gate", "control")
        try:
            cursor = await db.execute(
                """UPDATE session_conversation_selections SET conversation_id=?, updated_at_utc=?
                   WHERE session_id=? AND worldline=? AND conversation_id=?""",
                (replacement, _utc_now(), session_id, wl, expected),
            )
            await db.commit()
            return cursor.rowcount == 1
        finally:
            await db.close()

    def repair_selection(self, session_id: str, worldline: str, expected: str, replacement: str) -> None:
        async def repair() -> None:
            for delay in chain((0.0,), _REPAIR_DELAYS, repeat(_REPAIR_MAX_DELAY)):
                await asyncio.sleep(delay)
                try:
                    await self.replace_selection(session_id, worldline, expected, replacement)
                    return
                except Exception as exc:
                    logger.warning("[Conversation] selection repair failed (%s)", type(exc).__name__)

        task = asyncio.get_running_loop().create_task(repair())
        self._repairs.add(task)
        task.add_done_callback(self._repairs.discard)

    async def _select_if_unset(self, session_id: str, worldline: str, conversation_id: str) -> None:
        db = await get_db("steins_gate", "control")
        try:
            await db.execute(
                """INSERT INTO session_conversation_selections(session_id,worldline,conversation_id,updated_at_utc)
                   VALUES(?,?,?,?) ON CONFLICT(session_id,worldline) DO NOTHING""",
                (session_id, worldline, conversation_id, _utc_now()),
            )
            await db.commit()
        finally:
            await db.close()

    async def _selection(self, session_id: str, worldline: str):
        db = await get_db("steins_gate", "control")
        try:
            return await (
                await db.execute(
                    """SELECT conversation_id FROM session_conversation_selections
                       WHERE session_id=? AND worldline=?""",
                    (session_id, worldline),
                )
            ).fetchone()
        finally:
            await db.close()

    async def _replacement(self, session_id: str, worldline: str) -> ConversationRecord | None:
        from app.services.conversation_slots import registry

        history = await get_db(worldline, "history")
        try:
            rows = await (
                await history.execute(
                    """SELECT * FROM conversations WHERE session_id=?
                       ORDER BY is_pinned DESC, last_active_at DESC, created_at DESC""",
                    (session_id,),
                )
            ).fetchall()
        finally:
            await history.close()
        for row in rows:
            if not registry.sealed(worldline, session_id, str(row["id"])):
                return _record(row, worldline)
        return None

    async def read_selected(self, session_id: str, worldline: str) -> ConversationRecord | None:
        wl = normalize_worldline(worldline)
        row = await self._selection(session_id, wl)
        if row is None or not row["conversation_id"]:
            return None
        try:
            return await self.require_owned(row["conversation_id"], session_id, wl)
        except ConversationNotFound:
            return None

    async def get_selected(self, session_id: str, worldline: str) -> ConversationRecord | None:
        wl = normalize_worldline(worldline)
        for _attempt in range(3):
            row = await self._selection(session_id, wl)
            if row is None:
                try:
                    default = await self.get_or_create_default(session_id, wl)
                except ConversationNotFound:
                    continue
                await self._select_if_unset(session_id, wl, str(default["id"]))
                continue
            current = row["conversation_id"] or ""
            if current:
                try:
                    return await self.require_owned(current, session_id, wl)
                except ConversationNotFound:
                    pass
            replacement = await self._replacement(session_id, wl)
            if replacement is None and not current:
                return None
            if await self.replace_selection(
                session_id, wl, current, str(replacement["id"]) if replacement is not None else "",
            ):
                return replacement
        return await self.read_selected(session_id, wl)


conversation_service = ConversationService()
