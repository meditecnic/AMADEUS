"""Q18-SHARED-FACTS-FOUNDATION-01: shared_user_facts schema and migration.

The shared-fact writer and reader are gone; the control-store table, its
migration and its DB-level CHECK constraints remain.
"""
from __future__ import annotations

import sqlite3

import pytest

from app import db as db_module
from app.db import (
    get_data_root,
    init_db,
    reset_initialization_cache,
    validate_schema,
)


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _control_connection() -> sqlite3.Connection:
    connection = sqlite3.connect(get_data_root() / "control.sqlite3")
    connection.row_factory = sqlite3.Row
    return connection


def _shared_rows() -> list[sqlite3.Row]:
    connection = _control_connection()
    try:
        return connection.execute(
            "SELECT * FROM shared_user_facts ORDER BY id"
        ).fetchall()
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# A. Schema / migration
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fresh_control_store_has_shared_user_facts_table(isolated_store):
    connection = _control_connection()
    try:
        table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='shared_user_facts'"
        ).fetchone()
        version = connection.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()[0]
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(shared_user_facts)")
        }
    finally:
        connection.close()
    assert table is not None
    assert version == str(db_module.SCHEMA_VERSION)
    assert {
        "id", "owner_session_id", "fact_key", "fact_value", "confidence",
        "importance", "is_current", "is_pinned", "origin_worldline",
        "origin_conversation_id", "origin_identity_mode", "source_message_ids",
        "created_at", "superseded_by",
    } <= columns


@pytest.mark.asyncio
async def test_validate_schema_reports_control_once_outside_worldline_loop(isolated_store):
    result = await validate_schema()
    assert result["ok"] is True
    databases = result["databases"]
    assert databases["control"] is True
    # control is a single store: exactly one key, never worldline-prefixed.
    assert set(databases.keys()) == {
        "steins_gate:history", "steins_gate:memory",
        "beta:history", "beta:memory", "control",
    }


@pytest.mark.asyncio
async def test_validate_schema_flags_incomplete_control_schema(isolated_store):
    """A control store missing a required index must fail validation."""
    connection = _control_connection()
    try:
        connection.execute("DROP INDEX idx_shared_fact_hot")
        connection.commit()
    finally:
        connection.close()
    result = await validate_schema()
    assert result["databases"]["control"] is False
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_amadeus_db_path_compat_still_resolves_control_via_existing_rule(tmp_path, monkeypatch):
    """Regression: the legacy AMADEUS_DB_PATH override rule stays untouched."""
    base = tmp_path / "compat.sqlite3"
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AMADEUS_DB_PATH", str(base))
    reset_initialization_cache()
    await init_db()
    assert base.with_name("compat.sg.control.sqlite3").is_file()


@pytest.mark.asyncio
async def test_direct_sql_insert_violating_checks_is_rejected_by_sqlite(isolated_store):
    """DB-level defense in depth: CHECK constraints hold even past the service."""
    base_row = (
        "raw-owner", "k", "v", 0.9, 0.7, 1, 0,
        "steins_gate", "c-1", "self", "[1]", "2026-07-26T00:00:00+00:00",
    )
    insert_sql = """INSERT INTO shared_user_facts(
            owner_session_id,fact_key,fact_value,confidence,importance,
            is_current,is_pinned,origin_worldline,origin_conversation_id,
            origin_identity_mode,source_message_ids,created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"""
    connection = _control_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                insert_sql,
                base_row[:9] + ("okabe",) + base_row[10:],
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                insert_sql,
                base_row[:7] + ("gamma",) + base_row[8:],
            )
    finally:
        connection.close()
    assert _shared_rows() == []
