"""Exercise source/frozen entry points in fresh processes with synthetic user dirs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from app.db import CONTROL_SCHEMA, HISTORY_SCHEMA, MEMORY_SCHEMA, SCHEMA_VERSION
from app.services.memory_v11 import migration as memory_migration


BACKEND = Path(__file__).resolve().parents[1]
REFUSAL = "AMADEUS_DATA_DIR required"


@pytest.fixture
def child_environment(tmp_path):
    # Keep conftest's credential/network/cache isolation; replace only user paths.
    env = os.environ.copy()
    for key in ("AMADEUS_DATA_DIR", "AMADEUS_DB_PATH"):
        env.pop(key, None)
    home = tmp_path / "home"
    appdata = home / "AppData" / "Roaming"
    appdata.mkdir(parents=True)
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "HF_HOME": str(home / ".cache" / "huggingface"),
        "PYTHONPATH": str(BACKEND),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "AMADEUS_CREDENTIAL_BACKEND": "memory",
    })
    return env, appdata


def _run_python(args, env):
    return subprocess.run(
        [sys.executable, *args], cwd=BACKEND, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )


def _assert_refused(result, appdata):
    # Check the whole synthetic home; fixture-created directories are allowed.
    home = appdata.parent.parent
    assert [path for path in home.rglob("*") if path.is_file()] == []
    assert result.returncode == 1, result.stdout + result.stderr
    assert REFUSAL in result.stderr


@pytest.mark.parametrize("frozen", [False, True], ids=["source", "frozen"])
def test_data_root_requires_explicit_directory(child_environment, frozen):
    env, appdata = child_environment
    home = Path(env["HOME"])
    before = set(home.rglob("*"))
    code = f"""
import os, sys
sys.frozen = {frozen!r}
from app.db import get_data_root
appdata = os.environ.get("APPDATA")
for has_appdata in (True, False):
    if has_appdata and appdata is not None:
        os.environ["APPDATA"] = appdata
    else:
        os.environ.pop("APPDATA", None)
    for configured in (None, "", " \\t"):
        if configured is None:
            os.environ.pop("AMADEUS_DATA_DIR", None)
        else:
            os.environ["AMADEUS_DATA_DIR"] = configured
        try:
            get_data_root()
        except RuntimeError as exc:
            assert {REFUSAL!r} in str(exc), str(exc)
        else:
            raise AssertionError((has_appdata, configured))
"""
    result = _run_python(["-c", code], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [path for path in home.rglob("*") if path.is_file()] == []
    assert set(home.rglob("*")) == before
    assert not (home / ".amadeus").exists()


def test_backend_startup_requires_data_directory(child_environment):
    env, appdata = child_environment
    # No fixed port or lifespan side effects, even if the rejection is broken.
    result = _run_python([
        "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
        "--port", "0", "--lifespan", "off",
    ], env)
    _assert_refused(result, appdata)


@pytest.mark.parametrize("args", [
    ["scripts/seed_memory_demo.py", "--session-id", "guard-synthetic-owner"],
    ["scripts/purge_mistaken_demo_seed.py"],
    ["-m", "scripts._smoke_tts_preflight"],
    ["-m", "tests.run_adversarial_live"],
], ids=["seed", "purge", "tts-preflight", "live-runner"])
def test_source_script_requires_data_directory(child_environment, args):
    env, appdata = child_environment
    _assert_refused(_run_python(args, env), appdata)


def test_database_override_requires_data_directory(child_environment):
    env, appdata = child_environment
    env["AMADEUS_DB_PATH"] = str(appdata / "Amadeus" / "legacy.sqlite3")
    code = f"""
import asyncio
from app import db
for coro_factory in (db.get_db, db.init_db):
    try:
        asyncio.run(coro_factory())
    except RuntimeError as exc:
        assert {REFUSAL!r} in str(exc), str(exc)
    else:
        raise AssertionError(coro_factory)
"""
    result = _run_python(["-c", code], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [path for path in appdata.parent.parent.rglob("*") if path.is_file()] == []


def test_packaged_entry_requires_data_directory(child_environment):
    env, appdata = child_environment
    env["AMADEUS_LOCAL_API_TOKEN"] = "synthetic-data-guard"
    home = Path(env["HOME"])
    before = set(home.rglob("*"))
    entry = BACKEND.parent / "packaging/windows/backend_entry.py"
    code = f"""
import contextlib, io, os, runpy, sys
sys.frozen = True
sys._MEIPASS = {str(home)!r}
namespace = runpy.run_path({str(entry)!r})
def forbid_configuration():
    raise AssertionError('must refuse before configuration or app imports')
namespace['main'].__globals__['configure_environment'] = forbid_configuration
for args in ([], ['--self-check']):
    for configured in (None, '', ' \\t'):
        if configured is None:
            os.environ.pop('AMADEUS_DATA_DIR', None)
        else:
            os.environ['AMADEUS_DATA_DIR'] = configured
        sys.argv = [{str(entry)!r}, *args]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = namespace['main']()
        assert rc == 1, (args, configured, rc)
        assert out.getvalue() == ''
        err_text = err.getvalue()
        assert {REFUSAL!r} in err_text
        assert len(err_text.splitlines()) == 1
        assert 'Traceback' not in err_text
"""
    result = _run_python(["-c", code], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(home.rglob("*")) == before


def test_frozen_explicit_data_root_remains_compatible(child_environment, tmp_path):
    env, appdata = child_environment
    expected = tmp_path / "explicit-data"
    env["AMADEUS_DATA_DIR"] = str(expected)
    code = """
import asyncio
import sys
sys.frozen = True
from app import db
async def probe():
    connection = await db.get_db(kind="control")
    await connection.execute("CREATE TABLE guard_probe (id INTEGER)")
    await connection.commit()
    await connection.close()
asyncio.run(probe())
print(db.get_data_root())
"""
    result = _run_python(["-c", code], env)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == expected.resolve()
    assert (expected / "control.sqlite3").is_file()
    assert list(appdata.rglob("*")) == []


def test_explicit_directory_keeps_legacy_database_precedence(child_environment, tmp_path):
    env, appdata = child_environment
    data = tmp_path / "explicit-data"
    legacy = tmp_path / "legacy" / "test.sqlite3"
    env.update(AMADEUS_DATA_DIR=str(data), AMADEUS_DB_PATH=str(legacy))
    result = _run_python(["-c", """
import asyncio
import json
from app import db
asyncio.run(db.init_db())
print(json.dumps([str(db.get_data_root()), db._resolve_path()]))
"""], env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [str(data.resolve()), str(legacy.resolve())]
    assert legacy.is_file()
    assert (legacy.parent / f".migration-v{SCHEMA_VERSION}.complete").is_file()
    assert not (data / "control.sqlite3").exists()
    assert list(appdata.rglob("*")) == []


def _make_minimal_snapshot(root: Path, *, include_control: bool, schema_version: int) -> Path:
    snapshot = root / "snapshot"
    dbs: list[tuple[Path, str]] = []
    if include_control:
        dbs.append((snapshot / "control.sqlite3", CONTROL_SCHEMA))
    for ns in ("sg", "beta"):
        dbs.append((snapshot / "worldlines" / ns / "history.sqlite3", HISTORY_SCHEMA))
        dbs.append((snapshot / "worldlines" / ns / "memory.sqlite3", MEMORY_SCHEMA))
    for path, schema in dbs:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.executescript(schema)
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version',?)",
                (str(schema_version),),
            )
            conn.commit()
        finally:
            conn.close()

    for ns, owner, conv, identity, key, val, msg in (
        ("sg", "ownerA", "conv-a", "self", "likes_anime", "喜欢看动漫", "私はアニメが好きです。"),
        ("beta", "ownerBeta", "conv-b", "okabe", "beta_fact", "β事实", "ベータ世界線の内容です。"),
    ):
        hist = sqlite3.connect(str(snapshot / "worldlines" / ns / "history.sqlite3"))
        try:
            hist.execute(
                "INSERT INTO conversations(id,session_id,title,title_source,is_default,identity_mode)"
                " VALUES(?,?,?,'auto',0,?)",
                (conv, owner, "Conversation", identity),
            )
            hist.execute(
                "INSERT INTO messages(id,session_id,conversation_id,role,content)"
                " VALUES(101,?,?,'user',?)",
                (owner, conv, msg),
            )
            hist.commit()
        finally:
            hist.close()
        mem = sqlite3.connect(str(snapshot / "worldlines" / ns / "memory.sqlite3"))
        try:
            mem.execute(
                "INSERT INTO core_facts(session_id,identity_mode,fact_key,fact_value,confidence,"
                "importance,is_current,is_pinned,is_dismissed,source_message_ids,created_at)"
                " VALUES(?,?,?,?,0.9,0.85,1,0,0,'[101]','2026-08-02T00:00:00+00:00')",
                (owner, identity, key, val),
            )
            mem.commit()
        finally:
            mem.close()
    return snapshot


def test_offline_builder_without_data_directory(child_environment, tmp_path):
    env, appdata = child_environment
    snapshot = _make_minimal_snapshot(tmp_path, include_control=True, schema_version=SCHEMA_VERSION)
    preview_path = tmp_path / "inputs" / "preview.json"
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    preview_data = memory_migration.build_legacy_core_facts_preview(snapshot)
    preview_path.write_text(json.dumps(preview_data, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "candidate"
    result = _run_python([
        "scripts/build_memory_candidate.py", "--snapshot", str(snapshot),
        "--preview", str(preview_path), "--out", str(output),
    ], env)
    assert list(appdata.rglob("*")) == []
    assert result.returncode == 0, result.stdout + result.stderr
    assert (output / "manifest.json").is_file()
    assert (output / "worldlines" / "sg" / "memory.sqlite3").is_file()


def test_offline_rehearsal_without_data_directory(child_environment, tmp_path):
    env, appdata = child_environment
    source = _make_minimal_snapshot(tmp_path, include_control=False, schema_version=11)
    preview = tmp_path / "preview.json"
    result = _run_python([
        "scripts/legacy_core_facts_rehearsal.py", "preview", "--source", str(source),
        "--out", str(preview),
    ], env)
    assert list(appdata.rglob("*")) == []
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(preview.read_text(encoding="utf-8"))["summary"]["planned"] == 2
    result = _run_python([
        "scripts/legacy_core_facts_rehearsal.py", "apply", "--source", str(source),
        "--target", str(tmp_path / "rehearsal"), "--preview", str(preview),
    ], env)
    assert list(appdata.rglob("*")) == []
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["ok"] is True
