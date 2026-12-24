"""Backups hold the images and files of the conversations: once on the disk, and whole again after a restore."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_attachments_vision import (
    ORIGIN,
    VISION_MODEL,
    _create_conv,
    _create_profile,
    _install_fake_providers,
    _png_bytes,
    _ws_recv_until,
)
from test_memory_v11_api import _create_conversation
from test_secure_erasure import _erase, _files_holding, _marker, _running_app, _save
from test_stage2_data_foundation import _send_picture

from app.services import attachments, backups
from tests.contract_validator import validate_http_response


def _refused(*_args, **_kwargs):
    raise OSError("hard links are not supported here")


@pytest.fixture(params=["linked", "copied"])
def disk(request, monkeypatch):
    """The data folder on a file system with hard links, and on one without (exFAT)."""
    if request.param == "copied":
        monkeypatch.setattr(os, "link", _refused)
    return request.param


def _back_up(client, reason: str) -> str:
    if reason == "manual":
        # A reply is out a moment before its turn lets go of the conversation.
        for _ in range(200):
            response = client.post("/api/data/backups")
            if response.status_code != 409 or response.json()["detail"]["code"] != "conversation_active":
                break
            time.sleep(0.02)
        assert response.status_code == 200, response.text
        validate_http_response("POST", "/api/data/backups", 200, response.json())
        return response.json()["id"]
    return backups.create_backup(reason)["id"]


def _status(client) -> dict:
    response = client.get("/api/data/status")
    validate_http_response("GET", "/api/data/status", 200, response.json())
    return response.json()


def _row(client, backup_id: str) -> dict:
    return next(row for row in _status(client)["backups"] if row["id"] == backup_id)


def _restore(client, backup_id: str) -> None:
    response = client.post(f"/api/data/backups/{backup_id}/restore")
    assert response.status_code == 200, response.text


def _pictures(owner: str, client, conversation: str) -> dict[str, tuple[bool, bytes]]:
    """Every picture the conversation shows: whether it is there, and its thumbnail as the page loads it."""
    params = {"session_id": owner, "worldline": "steins_gate"}
    rows = client.get(f"/api/conversations/{conversation}/messages", params=params).json()
    return {
        item["id"]: (item["available"], client.get(
            f"/api/conversations/{conversation}/attachments/{item['id']}/thumbnail", params=params).content)
        for row in rows for item in row.get("attachments") or []
    }


def _copies(root: Path, marker: str) -> int:
    """How many times the bytes are on the disk; names that share one file count once."""
    return len({(root / path).stat().st_ino for path in _files_holding(root, marker)
                if not path.endswith((".sqlite3", ".sqlite3-wal", ".thumb.webp"))})


@pytest.mark.parametrize("reason", ["manual", "weekly"])
def test_a_restore_brings_the_pictures_and_files_back(tmp_path, monkeypatch, disk, reason):
    owner, marker = f"backup-{reason}", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, marker, "see the picture")
        stored = next((tmp_path / "attachments/sg").glob(f"{sent['id']}.png")).read_bytes()
        backup = _back_up(client, reason)
        assert _erase(client, "delete", owner, conversation, message).status_code == 204
        assert not list((tmp_path / "attachments/sg").iterdir())
        assert _row(client, backup)["attachments"] == {"count": 1, "missing": 0}
        _restore(client, backup)

    with _running_app(tmp_path, monkeypatch) as client:
        assert _pictures(owner, client, conversation) == {sent["id"]: (True, f"thumb {marker}".encode())}
        assert (tmp_path / f"attachments/sg/{sent['id']}.png").read_bytes() == stored
        assert _status(client)["status"] == "ok"


def test_she_can_go_on_looking_at_a_picture_after_a_restore(isolated_provider_credentials, tmp_path, monkeypatch):
    owner, requests = "backup-vision", []
    _install_fake_providers(monkeypatch, chat_requests=requests)

    def say(client, content, **extra):
        with client.websocket_connect(f"/ws/chat?session_id={owner}", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth", "conversation_mode": "history", "conversation_id": conversation,
                          "worldline": "steins_gate", "client": "desktop", "provider_id": provider,
                          "model": VISION_MODEL, "enable_tts": False})
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "chat.send", "conversation_id": conversation, "content": content, **extra})
            _ws_recv_until(ws, {"turn.completed"})

    def pictures_sent():
        return [part["image_url"]["url"] for row in requests[-1]["messages"] if isinstance(row["content"], list)
                for part in row["content"] if part["type"] == "image_url"]

    with _running_app(tmp_path, monkeypatch) as client:
        provider = _create_profile(client)
        conversation = _create_conv(client, owner, provider, VISION_MODEL)
        picture = client.post(
            f"/api/conversations/{conversation}/attachments", content=_png_bytes(),
            params={"session_id": owner, "worldline": "steins_gate", "name": "pic.png"},
            headers={"content-type": "image/png"}).json()["id"]
        say(client, "看看这张图", attachment_ids=[picture])
        first = pictures_sent()
        assert len(first) == 1
        backup = _back_up(client, "manual")
        assert client.delete(f"/api/conversations/{conversation}",
                             params={"session_id": owner, "worldline": "steins_gate"}).status_code == 204
        _restore(client, backup)

    with _running_app(tmp_path, monkeypatch) as client:
        client.post(f"/api/providers/{provider}/credentials", json={"api_key": "sk-custom-stage2"})
        say(client, "图里还有什么")
        assert pictures_sent() == first


def test_the_backups_folder_alone_is_enough_on_a_new_computer(tmp_path, monkeypatch, disk):
    owner, marker = "backup-move", _marker()
    old, new = tmp_path / "old", tmp_path / "new"
    with _running_app(old, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _, sent = _send_picture(owner, conversation, marker, "see the picture")
        backup = _back_up(client, "manual")
    with _running_app(new, monkeypatch):
        pass
    shutil.copytree(old / "backups", new / "backups")
    shutil.rmtree(old)

    with _running_app(new, monkeypatch) as client:
        _restore(client, backup)
    with _running_app(new, monkeypatch) as client:
        assert _pictures(owner, client, conversation) == {sent["id"]: (True, f"thumb {marker}".encode())}


def test_many_backups_hold_one_copy_and_the_page_says_what_it_takes(tmp_path, monkeypatch, disk):
    owner, marker = "backup-once", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        size = len(marker) + len(f"thumb {marker}")
        made = [_back_up(client, reason) for reason in ("manual", "weekly", "weekly", "manual")]
        in_backups = 0 if disk == "linked" else 1
        assert _copies(tmp_path, marker) == 1 + in_backups
        assert _status(client)["backup_attachments_bytes"] == size * in_backups
        # The room the data folder takes is not counted twice either.
        usage = client.get("/api/data/disk").json()["categories"]
        assert usage["attachments"] == size
        stores = sum(path.stat().st_size for name in made for path in (tmp_path / "backups" / name).rglob("*") if path.is_file())
        assert usage["backups"] == stores + size * in_backups

        # Once the conversation is gone, the backups are what keeps it on the disk.
        _erase(client, "delete", owner, conversation, message)
        assert _copies(tmp_path, marker) == 1
        assert _status(client)["backup_attachments_bytes"] == size


def test_a_file_goes_with_the_last_backup_that_needs_it(tmp_path, monkeypatch, disk):
    owner, marker, later = "backup-last", _marker(), _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        first, second = _back_up(client, "manual"), _back_up(client, "weekly")
        _erase(client, "delete", owner, conversation, message)
        other = _create_conversation(client, owner, "another")
        _send_picture(owner, other, later, "a later one")
        third = _back_up(client, "manual")

        assert client.delete(f"/api/data/backups/{first}").status_code == 200
        assert _copies(tmp_path, marker) == 1
        assert _row(client, second)["attachments"] == {"count": 1, "missing": 0}
        assert client.post("/api/data/backups/clear-automatic").json()["cleared"] == 1
        assert _files_holding(tmp_path / "backups/files", marker) == []
        assert _row(client, third)["attachments"] == {"count": 1, "missing": 0}
        assert _files_holding(tmp_path / "attachments", later)


@pytest.mark.parametrize("unreadable", ["{", "{}", '{"format": 2, "attachments": []}'])
def test_nothing_goes_while_a_backup_cannot_say_what_it_needs(tmp_path, monkeypatch, unreadable):
    owner, marker = "backup-unknown", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        damaged, other = _back_up(client, "manual"), _back_up(client, "manual")
        manifest = tmp_path / "backups" / damaged / "manifest.json"
        whole = manifest.read_text(encoding="utf-8")
        manifest.write_text(unreadable, encoding="utf-8")
        _erase(client, "delete", owner, conversation, message)

        assert client.delete(f"/api/data/backups/{other}").status_code == 200
        assert _copies(tmp_path, marker) == 1
        assert _row(client, damaged)["attachments"] is None
        manifest.write_text(whole, encoding="utf-8")
        assert _row(client, damaged)["attachments"] == {"count": 1, "missing": 0}
        assert client.delete(f"/api/data/backups/{damaged}").status_code == 200
        assert _files_holding(tmp_path / "backups", marker) == []


def test_older_backups_stay_until_the_new_one_is_whole(tmp_path, monkeypatch):
    owner = "backup-rotate"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        kept = [_back_up(client, "weekly") for _ in range(3)]
        with monkeypatch.context() as full:
            full.setattr(os, "link", _refused)
            # Room for the databases, not for the picture.
            full.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=40 * 1024 * 1024))
            _send_picture(owner, conversation, "p" * (64 * 1024 * 1024), "a large one")
            with pytest.raises(backups.BackupError) as error:
                backups.create_backup("weekly")
            assert error.value.code == "insufficient_space"
            response = client.post("/api/data/backups")
            assert response.status_code == 500 and response.json()["detail"]["code"] == "insufficient_space"
        rows = _status(client)["backups"]
        assert sorted(row["id"] for row in rows) == kept and all(row["can_restore"] for row in rows)
        assert not list((tmp_path / "backups").rglob("*.png"))

        newest = _back_up(client, "weekly")
        assert sorted(row["id"] for row in _status(client)["backups"]) == [*kept[1:], newest]


@pytest.mark.parametrize("reason", ["pre-upgrade", "pre-restore"])
def test_a_backup_made_at_the_start_copies_no_files(tmp_path, monkeypatch, reason):
    """The app has two minutes to come up, and neither an upgrade nor a restore touches the files themselves."""
    owner, marker = "backup-start", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        kept = [_back_up(client, reason) for _ in range(3)]
        with monkeypatch.context() as no_links:
            no_links.setattr(os, "link", _refused)
            message, sent = _send_picture(owner, conversation, marker, "see the picture")
            made = _back_up(client, reason)
        assert _copies(tmp_path, marker) == 1
        assert _row(client, made)["can_restore"]
        assert _row(client, made)["attachments"] == {"count": 1, "missing": 0}
        assert {row["id"] for row in _status(client)["backups"]} == {*kept, made}

        _erase(client, "delete", owner, conversation, message)
        assert _row(client, made)["attachments"] == {"count": 1, "missing": 1}
        _restore(client, made)
    with _running_app(tmp_path, monkeypatch) as client:
        assert _status(client)["status"] == "ok"
        assert _pictures(owner, client, conversation)[sent["id"]][0] is False


def test_a_history_too_damaged_to_list_its_attachments_can_still_be_replaced(tmp_path, monkeypatch):
    owner, marker = "backup-malformed", _marker()
    history = tmp_path / "worldlines/sg/history.sqlite3"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _, sent = _send_picture(owner, conversation, marker, "see the picture")
        backup = _back_up(client, "manual")
    with closing(sqlite3.connect(history)) as conn:
        page, = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='attachments'").fetchone()
        size, = conn.execute("PRAGMA page_size").fetchone()
    with history.open("r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xff" * size)

    with _running_app(tmp_path, monkeypatch) as client:
        assert _status(client)["status"] == "corrupt"
        _restore(client, backup)
    with _running_app(tmp_path, monkeypatch) as client:
        assert _status(client)["status"] == "ok"
        assert _pictures(owner, client, conversation)[sent["id"]][0] is True


@pytest.mark.parametrize("broken", ["files", "databases", "power"])
def test_a_restore_that_fails_leaves_data_and_attachments_as_they_were(tmp_path, monkeypatch, broken):
    owner, old, new = f"backup-fail-{broken}", _marker(), _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        first = _create_conversation(client, owner, "first")
        message, _ = _send_picture(owner, first, old, "before the backup")
        backup = _back_up(client, "manual")
        _erase(client, "delete", owner, first, message)
        second = _create_conversation(client, owner, "second")
        _, sent = _send_picture(owner, second, new, "after the backup")
        before = _pictures(owner, client, second)
        _restore(client, backup)

    copyfile, replace = shutil.copyfile, os.replace
    failed = []

    class PowerCut(BaseException):
        pass

    def full_disk(*_args, **_kwargs):
        failed.append(True)
        raise OSError("no space left on the disk")

    def half_way(source, target, *args, **kwargs):
        if Path(target) == tmp_path / "worldlines/sg/memory.sqlite3":
            failed.append(True)
            raise PowerCut if broken == "power" else OSError("injected")
        return copyfile(source, target, *args, **kwargs)

    def not_into_the_folder(source, target, *args, **kwargs):
        if Path(target).parent == tmp_path / "attachments/sg":
            full_disk()
        return replace(source, target, *args, **kwargs)

    with monkeypatch.context() as trouble:
        if broken == "files":
            trouble.setattr(os, "replace", not_into_the_folder)
        else:
            trouble.setattr(shutil, "copyfile", half_way)
        try:
            backups.apply_pending_restore()
        except PowerCut:
            pass
    assert failed

    with _running_app(tmp_path, monkeypatch) as client:
        status = _status(client)
        assert status["status"] == "restore_failed" and status["available"]
        assert _pictures(owner, client, second) == before == {sent["id"]: (True, f"thumb {new}".encode())}
        # The backup is as good as it was: a second try works.
        _restore(client, backup)
    with _running_app(tmp_path, monkeypatch) as client:
        assert [there for there, _ in _pictures(owner, client, first).values()] == [True]


def test_a_backup_from_before_restores_and_says_it_has_no_files(tmp_path, monkeypatch):
    owner, marker = "backup-old", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _, sent = _send_picture(owner, conversation, marker, "see the picture")
        backup = _back_up(client, "manual")
        path = tmp_path / "backups" / backup / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({key: value for key, value in manifest.items() if key != "attachments"}), encoding="utf-8")
        assert _row(client, backup)["attachments"] is None and _row(client, backup)["can_restore"]
        _save(owner, conversation, "said later")
        _restore(client, backup)
    with _running_app(tmp_path, monkeypatch) as client:
        rows = client.get(f"/api/conversations/{conversation}/messages",
                          params={"session_id": owner, "worldline": "steins_gate"}).json()
        assert [row["content"] for row in rows] == ["see the picture"]
        assert _pictures(owner, client, conversation)[sent["id"]][0] is True


def test_a_damaged_copy_is_not_put_in_a_conversation(tmp_path, monkeypatch, disk):
    owner, marker = "backup-damaged", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, marker, "see the picture")
        backup = _back_up(client, "manual")
        _erase(client, "delete", owner, conversation, message)
        copy, = (path for path in (tmp_path / "backups").rglob(f"{sent['id']}.png"))
        copy.write_bytes(bytes(copy.stat().st_size))
        _restore(client, backup)
    with _running_app(tmp_path, monkeypatch) as client:
        assert _status(client)["status"] == "ok"
        assert _pictures(owner, client, conversation)[sent["id"]][0] is False


@pytest.mark.parametrize("path", ["attachments/sg/../../control.sqlite3", "control.sqlite3", "attachments/x/a.png",
                                  "attachments/sg/a/b.png", "/etc/passwd", "attachments\\sg\\a.png"])
def test_a_manifest_cannot_name_files_outside_the_attachments(tmp_path, monkeypatch, path):
    owner = "backup-path"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _send_picture(owner, conversation, _marker(), "see the picture")
        backup = _back_up(client, "manual")
        file = tmp_path / "backups" / backup / "manifest.json"
        manifest = json.loads(file.read_text(encoding="utf-8"))
        manifest["attachments"][0]["path"] = path
        file.write_text(json.dumps(manifest), encoding="utf-8")
        assert client.post(f"/api/data/backups/{backup}/restore").json()["detail"]["code"] == "invalid_backup"
        assert not _row(client, backup)["can_restore"]


def test_a_file_only_the_backups_still_have_stays_in_the_next_ones(tmp_path, monkeypatch, disk):
    """Lost from the data folder by something else, it is still what the conversation needs."""
    owner, marker = "backup-lost", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _, sent = _send_picture(owner, conversation, marker, "see the picture")
        first = _back_up(client, "manual")
        (tmp_path / f"attachments/sg/{sent['id']}.png").unlink()
        second = _back_up(client, "manual")
        client.delete(f"/api/data/backups/{first}")
        assert _row(client, second)["attachments"] == {"count": 1, "missing": 0}
        _restore(client, second)
    with _running_app(tmp_path, monkeypatch) as client:
        assert _pictures(owner, client, conversation)[sent["id"]][0] is True


def test_saved_voice_moves_and_restores_after_forgetting_the_chat(tmp_path, monkeypatch, disk):
    from app.services import data_location
    from test_voice_cache_replay import _archive, _conv, _save as save_message, _wav

    source, target = tmp_path / "source", tmp_path / "target"
    monkeypatch.setenv("AMADEUS_LOCATION_FILE", str(tmp_path / "location.json"))
    owner = "voice-move"
    scope = {"session_id": owner, "worldline": "beta"}
    with _running_app(source, monkeypatch) as client:
        cid = _conv(client, owner, "beta")
        mid = save_message(owner, cid, "assistant", "そうね。", "beta")
        assert _archive(owner, cid, mid, [_wav(15)], "beta")
        saved = client.post("/api/saved-voices", params=dict(scope, conversation_id=cid, message_id=mid)).json()
        url = f"/api/saved-voices/{saved['id']}"
        audio = client.get(url + "/audio", params=scope)
        assert audio.status_code == 200
        assert client.post(f"/api/conversations/{cid}/forget", params=scope,
                           json={"forget_long_term": False}).status_code == 200
        backup = _back_up(client, "manual")
        data_location.copy_and_switch(str(target))
    with _running_app(target, monkeypatch) as client:
        assert client.get(url + "/audio", params=scope).json() == audio.json()
        live = next((target / "attachments/saved_voices/beta").glob("*.zip"))
        assert live.samefile(target / "backups/files/saved_voices/beta" / live.name) == (disk == "linked")
        assert client.delete(url, params=scope).status_code == 200
        _restore(client, backup)
    with _running_app(target, monkeypatch) as client:
        assert client.get(url + "/audio", params=scope).json() == audio.json()
        assert client.get("/api/saved-voices", params=scope).json()["items"] == [saved]


def test_moving_the_data_folder_keeps_one_copy_of_each_file(tmp_path, monkeypatch, disk):
    from app.services import data_location

    owner, marker = "backup-relocate", _marker()
    source, target = tmp_path / "source", tmp_path / "target"
    monkeypatch.setenv("AMADEUS_LOCATION_FILE", str(tmp_path / "location.json"))
    with _running_app(source, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _, sent = _send_picture(owner, conversation, marker, "see the picture")
        backup = _back_up(client, "manual")
        data_location.copy_and_switch(str(target))
    assert _copies(target, marker) == (1 if disk == "linked" else 2)
    with _running_app(target, monkeypatch) as client:
        assert _row(client, backup)["attachments"] == {"count": 1, "missing": 0}
        assert _pictures(owner, client, conversation)[sent["id"]][0] is True


def test_erased_pictures_are_not_in_a_later_backup(tmp_path, monkeypatch):
    owner, marker = "backup-erased", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "kept opener")
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        _erase(client, "truncate", owner, conversation, message)
        assert _row(client, _back_up(client, "manual"))["attachments"] == {"count": 0, "missing": 0}
        assert _files_holding(tmp_path, marker) == []


def test_a_picture_whose_rename_was_cut_short_is_backed_up(tmp_path, monkeypatch):
    owner, marker = "backup-part", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        with monkeypatch.context() as crash:
            crash.setattr(attachments.os, "replace", lambda *_: None)
            message, sent = _send_picture(owner, conversation, marker, "sent")
        backup = _back_up(client, "manual")
        _erase(client, "delete", owner, conversation, message)
        _restore(client, backup)
    with _running_app(tmp_path, monkeypatch) as client:
        assert _pictures(owner, client, conversation) == {sent["id"]: (True, f"thumb {marker}".encode())}
        with closing(sqlite3.connect(tmp_path / "worldlines/sg/history.sqlite3")) as conn:
            assert conn.execute("SELECT count(*) FROM attachments").fetchone() == (1,)
        assert asyncio.run(attachments.for_messages("steins_gate", conversation))[message][0]["available"]
