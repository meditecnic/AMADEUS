"""Offline Stage-A candidate builder smoke contract and shared snapshot helpers.

`_make_snapshot` and `_make_preview` are also imported by
`tests/test_data_isolation_guard.py`.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path

from app.db import CONTROL_SCHEMA, HISTORY_SCHEMA, MEMORY_SCHEMA, SCHEMA_VERSION
from app.services.memory_v11 import candidate as cand
from app.services.memory_v11 import migration as mig

NOW = "2026-09-09T00:00:00+00:00"

LEGACY_IMPORTS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS legacy_core_fact_imports (
    import_key TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    worldline TEXT NOT NULL,
    session_id TEXT NOT NULL,
    identity_mode TEXT NOT NULL,
    legacy_row_id INTEGER NOT NULL,
    fact_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    imported_at TEXT NOT NULL
)
"""

LEGACY_IMPORTS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_legacy_core_fact_imports_scope "
    "ON legacy_core_fact_imports(session_id, identity_mode, legacy_row_id)"
)


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _db_paths(snapshot: Path) -> dict[str, Path]:
    return {
        "control": snapshot / "control.sqlite3",
        "sg_history": snapshot / "worldlines" / "sg" / "history.sqlite3",
        "sg_memory": snapshot / "worldlines" / "sg" / "memory.sqlite3",
        "beta_history": snapshot / "worldlines" / "beta" / "history.sqlite3",
        "beta_memory": snapshot / "worldlines" / "beta" / "memory.sqlite3",
    }


def _make_snapshot(
    root: Path,
    *,
    pending_erasure: bool = False,
    completed_without_commit: bool = False,
    orphan_commit: bool = False,
    drop_receipts: bool = False,
    unknown_table: bool = False,
) -> Path:
    snapshot = root / "snapshot"
    paths = _db_paths(snapshot)
    for key, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        schema = {
            "control": CONTROL_SCHEMA,
            "sg_history": HISTORY_SCHEMA,
            "beta_history": HISTORY_SCHEMA,
            "sg_memory": MEMORY_SCHEMA,
            "beta_memory": MEMORY_SCHEMA,
        }[key]
        conn = _open(path)
        try:
            conn.executescript(schema)
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version',?)",
                (str(SCHEMA_VERSION),),
            )
            conn.commit()
        finally:
            conn.close()

    conn = _open(paths["control"])
    try:
        conn.execute(
            """INSERT INTO model_usage
            (time_utc,worldline,conversation_id,category,source,provider_id,model_id,input_tokens,output_tokens,reported)
            VALUES(?,'steins_gate','conv-a-self','background','memory','custom','offline-test',111,22,1)""",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO session_worldlines(session_id,worldline,revision,updated_at_utc)"
            " VALUES('ownerA','steins_gate',1,?)",
            (NOW,),
        )
        conn.commit()
    finally:
        conn.close()

    for wl_ns, owner, conv, identity, message_id in (
        ("sg", "ownerA", "conv-a-self", "self", 101),
        ("sg", "ownerB", "conv-b-self", "self", 104),
        ("beta", "ownerBeta", "conv-beta", "okabe", 101),
    ):
        conn = _open(paths[f"{wl_ns}_history"])
        try:
            conn.execute(
                "INSERT INTO conversations(id,session_id,title,title_source,is_default,"
                "identity_mode) VALUES(?,?,?,'auto',0,?)",
                (conv, owner, "Conversation", identity),
            )
            conn.execute(
                "INSERT INTO messages(id,session_id,conversation_id,role,content)"
                " VALUES(?,?,?,'user',?)",
                (message_id, owner, conv, "私はアニメが好きです。"),
            )
            conn.commit()
        finally:
            conn.close()

    _fill_memory_db(
        paths["sg_memory"],
        owner="ownerA",
        other_owner="ownerB",
        other_owner_source=104,
        conv_id="conv-a-self",
        identity="self",
        source_message_id=101,
        erasure_kwargs=dict(
            pending=pending_erasure,
            completed_without_commit=completed_without_commit,
            orphan_commit=orphan_commit,
        ),
        drop_receipts=drop_receipts,
        unknown_table=unknown_table,
        rich=True,
    )
    _fill_memory_db(
        paths["beta_memory"],
        owner="ownerBeta",
        other_owner=None,
        other_owner_source=None,
        conv_id="conv-beta",
        identity="okabe",
        source_message_id=101,
        planned_key="beta_fact",
        planned_value="β事实",
        erasure_kwargs=dict(),
        drop_receipts=False,
        unknown_table=False,
        rich=False,
    )
    return snapshot


def _fill_memory_db(
    db_path: Path,
    *,
    owner: str,
    other_owner: str | None,
    other_owner_source: int | None,
    conv_id: str,
    identity: str,
    source_message_id: int,
    erasure_kwargs: dict,
    drop_receipts: bool,
    unknown_table: bool,
    rich: bool,
    planned_key: str = "likes_anime",
    planned_value: str = "喜欢看动漫",
) -> None:
    conn = _open(db_path)
    try:
        conn.execute(
            "INSERT INTO core_facts(session_id,identity_mode,fact_key,fact_value,confidence,"
            "importance,is_current,is_pinned,is_dismissed,source_message_ids,created_at)"
            " VALUES(?,?,?,?,0.9,0.85,1,0,0,?,?)",
            (owner, identity, planned_key, planned_value, json.dumps([source_message_id]), NOW),
        )
        if other_owner:
            conn.execute(
                "INSERT INTO core_facts(session_id,identity_mode,fact_key,fact_value,confidence,"
                "importance,is_current,is_pinned,is_dismissed,source_message_ids,created_at)"
                " VALUES(?,?,'other_owner_fact','他人事实',0.9,0.85,1,0,0,?,?)",
                (other_owner, identity, json.dumps([other_owner_source]), NOW),
            )
        conn.execute(
            "INSERT INTO memory_embeddings(memory_type,memory_id,model,dimensions,vector)"
            " VALUES('episodic',1,'intfloat/multilingual-e5-small',384,?)",
            (struct.pack("<384f", *([0.5] * 384)),),
        )
        conn.execute(
            "INSERT INTO conversation_erasure_requests(request_id,session_id,identity_mode,"
            "conversation_id,action,forget_long_term,source_message_ids,state,created_at,cutoff_message_id)"
            " VALUES('r1',?,?,?,'forget',1,'[102]','completed',?,102)",
            (owner, identity, conv_id, NOW),
        )
        if erasure_kwargs.get("pending"):
            conn.execute(
                "INSERT INTO conversation_erasure_requests(request_id,session_id,identity_mode,"
                "conversation_id,action,forget_long_term,source_message_ids,state,created_at)"
                " VALUES('r2',?,?,?,'delete',1,'[102]','pending',?)",
                (owner, identity, conv_id, NOW),
            )
        if erasure_kwargs.get("completed_without_commit"):
            conn.execute(
                "INSERT INTO conversation_erasure_requests(request_id,session_id,identity_mode,"
                "conversation_id,action,forget_long_term,source_message_ids,state,created_at)"
                " VALUES('r3',?,?,?,'delete',1,'[103]','completed',?)",
                (owner, identity, conv_id, NOW),
            )
        if not drop_receipts:
            conn.execute(
                "INSERT INTO memory_ingest_receipts(session_id,conversation_id,identity_mode,"
                "source_message_id,pipeline_version,receipt_kind,created_at) VALUES("
                "?,?,'self',55,'memory-v11-1','provider_empty',?)",
                (owner, conv_id, NOW),
            )
        if rich:
            conn.execute(LEGACY_IMPORTS_TABLE_DDL)
            conn.execute(LEGACY_IMPORTS_INDEX_DDL)
        if unknown_table:
            conn.execute("CREATE TABLE unknown_business_table(id INTEGER)")
        conn.commit()
    finally:
        conn.close()

    history = db_path.parent / "history.sqlite3"
    conn = _open(history)
    try:
        conn.execute("INSERT INTO conversation_erasure_commits(request_id) VALUES('r1')")
        if erasure_kwargs.get("orphan_commit"):
            conn.execute("INSERT INTO conversation_erasure_commits(request_id) VALUES('r-orphan')")
        conn.commit()
    finally:
        conn.close()


def _make_preview(snapshot: Path, out_dir: Path) -> Path:
    preview = mig.build_legacy_core_facts_preview(snapshot)
    out_dir.mkdir(parents=True, exist_ok=True)
    preview_path = out_dir / "preview.json"
    preview_path.write_text(json.dumps(preview, ensure_ascii=False, indent=2), encoding="utf-8")
    return preview_path


def test_candidate_build_public_smoke(tmp_path):
    snapshot = _make_snapshot(tmp_path)
    preview_path = _make_preview(snapshot, tmp_path / "inputs")
    output = tmp_path / "candidate"
    result = cand.build_memory_candidate(
        snapshot_dir=snapshot,
        preview_path=preview_path,
        output_dir=output,
    )
    assert result["ok"] is True
    assert (output / "manifest.json").is_file()
    assert (output / "worldlines" / "sg" / "memory.sqlite3").is_file()
    assert (output / "worldlines" / "beta" / "memory.sqlite3").is_file()


def test_candidate_build_accepts_legacy_control_snapshot_and_rejects_unknown_control_table(tmp_path):
    snapshot = _make_snapshot(tmp_path / "legacy")
    control_db = snapshot / "control.sqlite3"
    conn = _open(control_db)
    try:
        conn.execute("DROP TABLE capability_opt_ins")
        conn.commit()
    finally:
        conn.close()

    preview_path = _make_preview(snapshot, tmp_path / "legacy-inputs")
    output = tmp_path / "legacy-candidate"
    result = cand.build_memory_candidate(
        snapshot_dir=snapshot,
        preview_path=preview_path,
        output_dir=output,
    )
    assert result["ok"] is True
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert "capability_opt_ins" not in manifest["validation"]["source_table_counts"]["control"]

    rogue_snapshot = _make_snapshot(tmp_path / "rogue")
    conn = _open(rogue_snapshot / "control.sqlite3")
    try:
        conn.execute("CREATE TABLE rogue_control_table(id INTEGER)")
        conn.commit()
    finally:
        conn.close()
    rogue_preview = _make_preview(rogue_snapshot, tmp_path / "rogue-inputs")
    try:
        cand.build_memory_candidate(
            snapshot_dir=rogue_snapshot,
            preview_path=rogue_preview,
            output_dir=tmp_path / "rogue-candidate",
        )
    except cand.CandidateBuildError as exc:
        assert exc.code == "unknown_table"
    else:
        raise AssertionError("expected unknown_table for rogue_control_table")


def test_candidate_build_preserves_capability_opt_ins_rows(tmp_path):
    snapshot = _make_snapshot(tmp_path)
    expected_rows = [
        ("custom:agg", "https://a.example/v1", "qwen4-max", "vision", 1, NOW),
        ("custom:agg", "https://a.example/v1", "qwen4-max", "ocr", 0, NOW),
    ]
    conn = _open(snapshot / "control.sqlite3")
    try:
        conn.executemany(
            "INSERT INTO capability_opt_ins(provider_id,base_url,model,capability,enabled,updated_at_utc)"
            " VALUES(?,?,?,?,?,?)",
            expected_rows,
        )
        conn.commit()
    finally:
        conn.close()

    preview_path = _make_preview(snapshot, tmp_path / "inputs")
    output = tmp_path / "candidate"
    result = cand.build_memory_candidate(
        snapshot_dir=snapshot,
        preview_path=preview_path,
        output_dir=output,
    )
    assert result["ok"] is True
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["validation"]["source_table_counts"]["control"]["capability_opt_ins"] == 2

    out_conn = _open(output / "control.sqlite3")
    try:
        rows = [
            tuple(r)
            for r in out_conn.execute(
                "SELECT provider_id, base_url, model, capability, enabled, updated_at_utc "
                "FROM capability_opt_ins ORDER BY capability DESC"
            )
        ]
    finally:
        out_conn.close()
    assert rows == expected_rows
