"""Comprehensive tests for the persistent FTS5 search index backing `old_chats.find`."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app import db, models
from app.services import conversation_erasure, old_chats
from app.services.conversations import conversation_service
from app.services.history_search_index import (
    SEARCH_INDEX_VERSION,
    check_fts_integrity,
    fts_match_query,
    rebuild_fts_index,
)
from app.services.memory_v11.recall import MemoryScope
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)
from tests.test_old_chats import SG, _forget, _look, _observation, _remember, _talk, _turn, _write

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]


async def _fts_hits(term: str, *, worldline: str = SG) -> list[int]:
    query = fts_match_query(term)
    assert query is not None
    conn = await db.get_db(worldline, "history")
    try:
        rows = await (await conn.execute(
            "SELECT rowid FROM messages_fts WHERE messages_fts MATCH ? ORDER BY rowid",
            (query,),
        )).fetchall()
        return [int(row[0]) for row in rows]
    finally:
        await conn.close()


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("伞", "把伞忘在车站"),
        ("齿轮", "钟表展的齿轮"),
        ("望遠鏡", "天文台の望遠鏡"),
        ("林さん", "名義は林さんね"),
        ("暗号7", "暗号7写在笔记本里"),
        ("secret", "mysecretcode"),
        ("QH-7720", "QH-7720"),
        ("abc123", "ＡＢＣ１２３"),
        ("NOT", "do not forget AND OR NEAR"),
        ("AND", "do not forget AND OR NEAR"),
    ],
)
async def test_cjk_english_mixed_script_and_operator_keywords_match_accurately(query, expected):
    owner = f"idx-{uuid4()}"
    await _talk(
        owner,
        ("把伞忘在车站了", "また？", "又忘了？"),
        ("周末去看了钟表展的齿轮", "天文台の望遠鏡もすごかった。", "天文台的望远镜也很厉害。"),
        ("名義は林さんね，暗号7写在笔记本里", "了解。", "知道了。"),
        ("tag is mysecretcode and QH-7720 and ＡＢＣ１２３", "do not forget AND OR NEAR", "别忘了。"),
    )
    text = await _look(owner, query)
    assert expected in text


async def test_isolation_across_session_identity_worldline_role_date_and_session_switch():
    owner = f"iso-{uuid4()}"
    other = f"other-{uuid4()}"
    day1 = datetime(2026, 9, 10, 6, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 9, 20, 6, 0, tzinfo=timezone.utc)

    conv_self, ids_self = await _talk(owner, ("翡翠石放在抽屉里", "了解。", "知道了。"), at=day1, mode="self", worldline=SG)
    await _talk(owner, ("翡翠石其实是假的", "そうなの？", "真的吗？"), at=day2, mode="self", worldline=SG)
    await _talk(owner, ("翡翠石在实验室", "そう。", "嗯。"), at=day1, mode="okabe", worldline=SG)
    await _talk(owner, ("翡翠石在β世界线", "そう。", "嗯。"), at=day1, mode="self", worldline="beta")
    await _talk(other, ("翡翠石是别人的", "そう。", "嗯。"), at=day1, mode="self", worldline=SG)
    # System/tool messages must never appear in old_chats.find or messages_fts.
    await models.save_message(owner, "system", "翡翠石系统提示词", worldline=SG, conversation_id=conv_self)
    await models.save_message(owner, "tool", "翡翠石工具输出", worldline=SG, conversation_id=conv_self)

    # Session & identity & worldline isolation
    text = await _look(owner, "翡翠石")
    assert "抽屉里" in text and "其实是假的" in text
    assert "实验室" not in text and "β世界线" not in text and "别人的" not in text
    assert "系统提示词" not in text and "工具输出" not in text

    # Session switch to okabe sees only okabe's conversation
    okabe_text = await _look(owner, "翡翠石", turn=_turn(owner, mode="okabe"))
    assert "实验室" in okabe_text and "抽屉里" not in okabe_text

    # Date filter isolates day1 vs day2 in matched passages
    d1 = f"{day1.astimezone():%Y-%m-%d}"
    d1_text = await _look(owner, "翡翠石", **{"from": d1, "to": d1})
    matched_section = d1_text.split("(perhaps, ")[0]
    assert "抽屉里" in matched_section and "其实是假的" not in matched_section

    # in_view_from excludes messages currently in view in the active conversation
    hidden = await _look(owner, "翡翠石", turn=_turn(owner, conversation=conv_self, in_view_from=ids_self[0]))
    assert "抽屉里" not in hidden and "其实是假的" in hidden


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
async def test_erasure_removes_retracted_content_from_search_and_fts_index(action):
    owner = f"erase-{action}-{uuid4()}"
    token = f"retract{uuid4().hex[:10]}"
    conversation, ids = await _talk(
        owner,
        ("保留的第一句", "うん。", "嗯。"),
        (f"秘密标记 {token} 需要清除", "分かった。", "知道了。"),
    )
    assert token in await _look(owner, token)
    assert await _fts_hits(token)

    if action == "delete":
        await conversation_service.delete(conversation, owner, SG, forget_long_term=True)
    elif action == "forget":
        await conversation_service.forget(conversation, owner, SG, forget_long_term=True)
    else:
        history = await db.get_db(SG, "history")
        try:
            last_row = await (await history.execute(
                "SELECT MAX(id) FROM messages WHERE conversation_id=?", (conversation,),
            )).fetchone()
            assert last_row is not None
            last_id = int(last_row[0])
        finally:
            await history.close()
        await conversation_erasure.request_erasure(
            session_id=owner,
            identity_mode="self",
            worldline=SG,
            conversation_id=conversation,
            action="forget",
            forget_long_term=True,
            cutoff=(ids[1], last_id),
        )

    assert token not in await _look(owner, token)
    assert await _fts_hits(token) == []


async def test_regenerate_and_cut_reply_update_fts_index_without_ghosts():
    owner = f"regen-{uuid4()}"
    old_token = f"oldreply{uuid4().hex[:8]}"
    new_token = f"newreply{uuid4().hex[:8]}"
    tail_token = f"cuttail{uuid4().hex[:8]}"

    conversation, ids = await _talk(owner, ("请回答这个问题", f"古い答え {old_token} です。", "旧回答。"))
    history = await db.get_db(SG, "history")
    try:
        reply_row = await (await history.execute(
            "SELECT id FROM messages WHERE conversation_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
            (conversation,),
        )).fetchone()
        assert reply_row is not None
        reply_id = int(reply_row[0])
    finally:
        await history.close()

    assert old_token in await _look(owner, old_token)
    assert await _fts_hits(old_token) == [reply_id]

    # Cut reply: tail must disappear from both find() and messages_fts.
    await models.cut_reply(
        reply_id, SG,
        content=f"途中で切った {new_token}",
        translation=f"截断了 {new_token}",
        ending=None,
        cut={"reason": "user"},
    )
    assert old_token not in await _look(owner, old_token)
    assert await _fts_hits(old_token) == []
    assert new_token in await _look(owner, new_token)
    assert await _fts_hits(new_token) == [reply_id]

    # Direct regenerate via _erase_history replaces old reply with staged reply.
    req_id = f"v17:{uuid4()}"
    await _write(
        """INSERT INTO staged_replies(request_id,user_id,reply_id,content,translation,sheets,image_ids,ending)
           VALUES(?,?,?,?,?,'[]','[]',NULL)""",
        (req_id, ids[0], reply_id, f"やり直し {tail_token}", f"重新回答 {tail_token}"),
    )
    await conversation_erasure._erase_history(
        {
            "request_id": req_id,
            "session_id": owner,
            "identity_mode": "self",
            "conversation_id": conversation,
            "action": "regenerate",
            "source_message_ids": f"[{reply_id}]",
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
        SG,
    )
    assert new_token not in await _look(owner, new_token)
    assert await _fts_hits(new_token) == []
    assert tail_token in await _look(owner, tail_token)
    assert len(await _fts_hits(tail_token)) == 1


async def test_legacy_v20_db_migrates_cleanly_and_indexes_existing_messages(tmp_path, monkeypatch):
    owner = f"legacy-{uuid4()}"
    await _talk(owner, ("旧数据库里的青铜钥匙", "古い鍵ね。", "旧钥匙。"))

    # Downgrade history store to v20 (no FTS5 tables/triggers/meta).
    history_path = db._resolve_path(SG, "history")
    marker = db.get_data_root() / f".migration-v{db.SCHEMA_VERSION}.complete"
    marker.unlink(missing_ok=True)
    with closing(sqlite3.connect(history_path)) as conn:
        for trig in ("messages_fts_ai", "messages_fts_au", "messages_fts_au_nonchat", "messages_fts_ad"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("DROP TABLE IF EXISTS messages_fts")
        conn.execute("DROP TABLE IF EXISTS messages_fts_pending")
        conn.execute("DELETE FROM schema_meta WHERE key='messages_fts_version'")
        conn.execute("UPDATE schema_meta SET value='20' WHERE key='schema_version'")
        conn.commit()
    db.reset_initialization_cache()

    await db.init_db()

    conn = await db.get_db(SG, "history")
    try:
        ver = await (await conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'")).fetchone()
        fts_ver = await (await conn.execute("SELECT value FROM schema_meta WHERE key='messages_fts_version'")).fetchone()
        assert ver is not None and ver[0] == str(db.SCHEMA_VERSION)
        assert fts_ver is not None and fts_ver[0] == SEARCH_INDEX_VERSION
        assert await check_fts_integrity(conn)
    finally:
        await conn.close()

    assert "青铜钥匙" in await _look(owner, "青铜钥匙")
    assert "古い鍵" in await _look(owner, "古い鍵")


async def test_migration_failure_rolls_back_and_never_leaks_wrong_or_retracted_memories(monkeypatch):
    owner = f"migfail-{uuid4()}"
    conv, ids = await _talk(owner, ("我讨厌香菜", "パクチー嫌いね。", "讨厌香菜。"))
    await _talk(owner, ("别人的香菜", "そう。", "嗯。"), mode="okabe")
    await _remember(owner, conv, ids[0], _observation("用户讨厌香菜"), monkeypatch)
    await _forget(owner, "fact")

    history_path = db._resolve_path(SG, "history")
    marker = db.get_data_root() / f".migration-v{db.SCHEMA_VERSION}.complete"
    marker.unlink(missing_ok=True)
    with closing(sqlite3.connect(history_path)) as conn:
        for trig in ("messages_fts_ai", "messages_fts_au", "messages_fts_au_nonchat", "messages_fts_ad"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        conn.execute("DROP TABLE IF EXISTS messages_fts")
        conn.execute("DROP TABLE IF EXISTS messages_fts_pending")
        conn.execute("DELETE FROM schema_meta WHERE key='messages_fts_version'")
        conn.execute("UPDATE schema_meta SET value='20' WHERE key='schema_version'")
        conn.execute(
            """CREATE TRIGGER fail_v21_upgrade BEFORE UPDATE ON schema_meta
               WHEN NEW.key='schema_version' AND NEW.value='21'
               BEGIN SELECT RAISE(ABORT, 'simulated v21 migration failure'); END"""
        )
        conn.commit()
    db.reset_initialization_cache()

    with pytest.raises(sqlite3.IntegrityError, match="simulated v21 migration failure"):
        await db.init_db()

    assert db._migration_state["status"] == "error"
    with closing(sqlite3.connect(history_path)) as conn:
        assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone() == ("20",)
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
        ).fetchone() is None

    # Even if find() is called after a failed migration, it must NEVER return retracted or cross-identity lines.
    text = await _look(owner, "香菜")
    assert "香菜" not in text

    with closing(sqlite3.connect(history_path)) as conn:
        conn.execute("DROP TRIGGER fail_v21_upgrade")
        conn.commit()


async def test_corrupted_fts_index_detected_rebuilt_and_falls_back_safely(monkeypatch):
    owner = f"corrupt-{uuid4()}"
    conv, ids = await _talk(owner, ("望远镜借给朋友了", "貸したのね。", "借出去了。"))
    await _talk(owner, ("忘了这个秘密", "内緒ね。", "保密。"))
    await _talk(owner, ("别人的望远镜", "そう。", "嗯。"), mode="okabe")
    await _remember(owner, conv, ids[0], _observation("望远镜"), monkeypatch)

    # 1. Corrupt FTS5 internal shadow table -> check_fts_integrity detects it, find() rebuilds automatically.
    history_path = db._resolve_path(SG, "history")
    with closing(sqlite3.connect(history_path)) as conn:
        conn.execute("DELETE FROM messages_fts_data")
        conn.commit()

    conn = await db.get_db(SG, "history")
    try:
        assert not await check_fts_integrity(conn)
    finally:
        await conn.close()

    recovered = await _look(owner, "望远镜")
    assert "借给朋友了" in recovered and "别人的望远镜" not in recovered

    conn = await db.get_db(SG, "history")
    try:
        assert await check_fts_integrity(conn)
    finally:
        await conn.close()

    # 2. If both FTS5 query AND rebuild fail, bounded fallback still enforces identity & forgotten isolation.
    await _forget(owner, "fact")
    await _talk(owner, ("新买的咖啡豆很香", "いい香りね。", "很香呢。"))

    async def fail_sync(_db):
        raise sqlite3.DatabaseError("database disk image is malformed")

    async def fail_rebuild(_db):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(old_chats, "sync_pending_fts", fail_sync)
    monkeypatch.setattr(old_chats, "rebuild_fts_index", fail_rebuild)

    fallback_hit = await _look(owner, "咖啡豆")
    assert "新买的咖啡豆很香" in fallback_hit
    fallback_retracted = await _look(owner, "望远镜")
    assert "望远镜" not in fallback_retracted and "别人的望远镜" not in fallback_retracted

    # Direct rebuild helper restores clean index state.
    conn = await db.get_db(SG, "history")
    try:
        indexed = await rebuild_fts_index(conn)
        assert indexed >= 6
        assert await check_fts_integrity(conn)
    finally:
        await conn.close()
