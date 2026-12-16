"""Every table a store can hold must say what the memory candidate builder does with it."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.db import (
    CANDIDATE_TABLES,
    DatabaseKind,
    get_data_root,
    get_db,
    init_db,
    reset_initialization_cache,
)
from app.services.memory_v11 import candidate as cand
from app.services.memory_v11 import migration as mig
from app.services.memory_v11.receipts import insert_operation_results

STORES: tuple[tuple[str, DatabaseKind], ...] = (
    ("steins_gate", "control"),
    ("steins_gate", "history"),
    ("beta", "history"),
    ("steins_gate", "memory"),
    ("beta", "memory"),
)


def _store_path(worldline: str, kind: DatabaseKind) -> Path:
    root = get_data_root()
    if kind == "control":
        return root / "control.sqlite3"
    return root / "worldlines" / ("sg" if worldline == "steins_gate" else "beta") / f"{kind}.sqlite3"


def _own_tables(conn: sqlite3.Connection) -> set[str]:
    """Tables a developer created, without sqlite internals or virtual-table shadow tables."""
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    virtual = {name for name, sql in rows if (sql or "").upper().startswith("CREATE VIRTUAL")}
    return {
        name
        for name, _ in rows
        if not name.startswith("sqlite_")
        and not any(name.startswith(parent + "_") for parent in virtual)
    }


@pytest.fixture
async def initialised_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    db = await get_db("steins_gate", "memory")
    try:
        await insert_operation_results(
            db,
            session_id="owner",
            identity_mode="self",
            cursor={"conversation_id": "c1", "source_message_id": 1, "pipeline_version": "t"},
            results=["noop"],
        )
        await db.commit()
    finally:
        await db.close()
    return tmp_path


async def test_every_table_in_every_store_has_a_candidate_role(initialised_store):
    undeclared: dict[str, list[str]] = {}
    for worldline, kind in STORES:
        with closing(sqlite3.connect(_store_path(worldline, kind))) as conn:
            missing = sorted(_own_tables(conn) - set(CANDIDATE_TABLES[kind]))
        if missing:
            undeclared[f"{worldline}/{kind}"] = missing
    assert not undeclared, (
        f"tables with no role in app.db.CANDIDATE_TABLES (store: tables): {undeclared}"
    )


def _copy_store(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


async def test_candidate_builds_from_a_store_the_app_initialised(initialised_store, tmp_path):
    snapshot = tmp_path / "snapshot"
    for worldline, kind in STORES:
        path = _store_path(worldline, kind)
        _copy_store(path, snapshot / path.relative_to(get_data_root()))
    preview = tmp_path / "preview.json"
    preview.write_text(json.dumps(mig.build_legacy_core_facts_preview(snapshot)), encoding="utf-8")

    result = cand.build_memory_candidate(
        snapshot_dir=snapshot, preview_path=preview, output_dir=tmp_path / "candidate"
    )

    assert result["ok"] is True
