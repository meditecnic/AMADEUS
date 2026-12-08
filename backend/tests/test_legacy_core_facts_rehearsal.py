"""Offline legacy core-fact migration rehearsal public contract and shared helper.

`_base_source` is also imported by `tests/test_data_isolation_guard.py`.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from app.db import HISTORY_SCHEMA, MEMORY_SCHEMA
from app.services.memory_v11 import migration as mig

SG = "steins_gate"
BETA = "beta"


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _namespace(worldline: str) -> str:
    return "sg" if worldline == SG else "beta"


def _create_snapshot(root: Path) -> Path:
    src = root / "snapshot"
    for wl in (SG, BETA):
        ns_dir = src / "worldlines" / _namespace(wl)
        ns_dir.mkdir(parents=True)
        for name, schema in (("history.sqlite3", HISTORY_SCHEMA), ("memory.sqlite3", MEMORY_SCHEMA)):
            conn = _open(ns_dir / name)
            try:
                conn.executescript(schema)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version','11')"
                )
                conn.commit()
            finally:
                conn.close()
    return src


def _base_source(tmp_path: Path) -> Path:
    """SG + BETA snapshot: one planned fact per worldline, same numeric id 101."""
    src = _create_snapshot(tmp_path)
    for wl, conv_id, session_id, identity, text in (
        (SG, "conv-a-self", "ownerA", "self", "私はアニメが好きです。"),
        (BETA, "conv-beta", "ownerBeta", "okabe", "ベータ世界線の内容です。"),
    ):
        conn = _open(src / "worldlines" / _namespace(wl) / "history.sqlite3")
        try:
            conn.execute(
                "INSERT INTO conversations(id,session_id,title,title_source,is_default,identity_mode)"
                " VALUES(?,?,?,'auto',0,?)",
                (conv_id, session_id, "Conversation", identity),
            )
            conn.execute(
                "INSERT INTO messages(id,session_id,conversation_id,role,content,created_at)"
                " VALUES(101,?,?,'user',?,'2026-08-01T00:00:00+00:00')",
                (session_id, conv_id, text),
            )
            conn.commit()
        finally:
            conn.close()

    for wl, session_id, identity, key, val in (
        (SG, "ownerA", "self", "likes_anime", "喜欢看动漫"),
        (BETA, "ownerBeta", "okabe", "beta_fact", "β世界线事实"),
    ):
        conn = _open(src / "worldlines" / _namespace(wl) / "memory.sqlite3")
        try:
            conn.execute(
                "INSERT INTO core_facts(session_id,identity_mode,fact_key,fact_value,confidence,"
                "importance,is_current,is_pinned,is_dismissed,source_message_ids,created_at)"
                " VALUES(?,?,?,?,0.9,0.85,1,0,0,'[101]','2026-08-02T00:00:00+00:00')",
                (session_id, identity, key, val),
            )
            conn.commit()
        finally:
            conn.close()
    return src


def _sqlite_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*.sqlite3"))
    }


def test_rehearsal_preview_and_apply_are_idempotent_and_source_immutable(tmp_path):
    src = _base_source(tmp_path)
    before = _sqlite_hashes(src)
    preview = mig.build_legacy_core_facts_preview(src)
    assert preview["summary"]["planned"] == 2
    target = tmp_path / "target"
    first = mig.apply_legacy_core_facts(source_dir=src, target_dir=target, preview=preview)
    assert first["ok"] is True
    assert first["worldlines"][SG]["imported"] == 1
    assert first["worldlines"][BETA]["imported"] == 1
    assert _sqlite_hashes(src) == before
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == mig.TARGET_KIND
    second = mig.apply_legacy_core_facts(source_dir=src, target_dir=target, preview=preview)
    assert second["worldlines"][SG]["imported"] == 0
    assert second["worldlines"][BETA]["imported"] == 0
