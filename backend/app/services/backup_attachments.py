"""The images and files in backups: one of each under `backups/files`, shared by every backup that needs it.

An attachment is never written to again once it has its name, so a second name for the same file (a hard link) keeps it:
nothing is copied, and it stays when the conversation lets go of it. Without hard links (exFAT) it is copied, once.
"""
from collections.abc import Callable, Iterable
from contextlib import closing, suppress
import errno
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat

FOLDERS = ("sg", "beta")
_LIVE, _KEPT = "attachments/", "backups/files/"
_PATH = re.compile(r"attachments/(?:saved_voices/)?(sg|beta)/[A-Za-z0-9][A-Za-z0-9._-]*")
_UNFINISHED = ".tmp-"

Files = dict[str, os.stat_result]


def valid(item: dict) -> bool:
    return (bool(_PATH.fullmatch(item["path"])) and isinstance(item["size"], int)
            and (item["sha256"] is None or isinstance(item["sha256"], str)))


def other_name(relative: str) -> str | None:
    """Where the same file is kept for the backups, or is used by the conversations."""
    if relative.startswith(_LIVE):
        return _KEPT + relative.removeprefix(_LIVE)
    return _LIVE + relative.removeprefix(_KEPT) if relative.startswith(_KEPT) else None


def _kept_path(root: Path, relative: str) -> Path:
    return root / (_KEPT + relative.removeprefix(_LIVE))


def _list(root: Path, prefix: str) -> Files:
    found: Files = {}
    for folder in (*FOLDERS, *(f"saved_voices/{name}" for name in FOLDERS)):
        directory = root / prefix / folder
        for path in directory.iterdir() if directory.is_dir() else ():
            with suppress(FileNotFoundError):
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and not path.name.startswith(_UNFINISHED):
                    found[f"{_LIVE}{folder}/{path.name}"] = info
    return found


def kept(root: Path) -> Files:
    return _list(root, _KEPT)


def in_use(root: Path) -> Files:
    return _list(root, _LIVE)


def lost(items: Iterable[dict], *places: Files) -> list[dict]:
    """The items none of the places holds whole."""
    return [item for item in items
            if not any(item["path"] in place and place[item["path"]].st_size == item["size"] for place in places)]


def _id(relative: str) -> str:
    return relative.rpartition("/")[2].partition(".")[0]


def count(items: Iterable[dict]) -> int:
    """Attachments, not files: a picture and its thumbnail are one."""
    return len({_id(item["path"]) for item in items})


def bytes_of_their_own(files: Files) -> int:
    return sum(info.st_size for info in files.values() if info.st_nlink == 1)


def _ids(history: Path) -> set[str]:
    with closing(sqlite3.connect(history.as_uri() + "?immutable=1", uri=True)) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
            return set()
        ids = {_id(row[0]) for row in connection.execute("SELECT file_path FROM attachments")}
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_voices'").fetchone():
            ids.update(_id(row[0]) for row in connection.execute("SELECT file_path FROM saved_voices"))
        return ids


def keep(root: Path, histories: dict[str, Path], known: dict[str, dict], digest: Callable[[Path], str],
         *, starting: bool) -> list[dict]:
    """Keep every file the conversations in these history snapshots need, and list them for the manifest.

    `known` is what other backups' manifests say of files already kept. While the app is `starting` it only takes the
    time to give out second names: nothing is copied or read through, and what could not be kept is listed all the same,
    since the data folder still has it.
    """
    held, live = kept(root), in_use(root)
    sources, sizes = {}, {}
    for relative, info in live.items():
        name = relative.removesuffix(".part")  # Saved, and about to get its real name.
        if name == relative or name not in live:
            sources[name], sizes[name] = root / relative, info.st_size
    needed = [relative for folder, history in histories.items() if (ids := _ids(history))
              for relative in sorted(sources.keys() | held.keys())
              if relative.startswith((f"{_LIVE}{folder}/", f"{_LIVE}saved_voices/{folder}/")) and _id(relative) in ids]
    settled = {relative for relative in needed if relative in held
               and (relative not in sources or relative in known and known[relative]["size"] == held[relative].st_size)}
    to_keep = [relative for relative in needed if relative not in settled]
    try:
        _place(((sources[relative], _kept_path(root, relative)) for relative in to_keep), root,
               sum(sizes[relative] for relative in to_keep), digest, copy=not starting)
    except OSError as exc:
        if not starting:
            raise
        logging.getLogger(__name__).warning("Not every attachment could be kept for this backup (%s)", type(exc).__name__)
    items = []
    for relative in needed:
        path = _kept_path(root, relative)
        if relative in settled and relative in known:
            items.append({key: known[relative][key] for key in ("path", "size", "sha256")})
            continue
        with suppress(FileNotFoundError):  # Erased meanwhile.
            found = path if path.is_file() else sources[relative]
            items.append({"path": relative, "size": found.stat().st_size, "sha256": None if starting else digest(found)})
    return items


def give_back(root: Path, items: list[dict], digest: Callable[[Path], str]) -> None:
    """Put back the files the data folder lacks. What it has stays, so there is nothing to undo when a restore fails.

    One by one, so that a restore cut short here goes on from where it was.
    """
    missing = lost(items, in_use(root))
    gone = lost(missing, kept(root))

    def whole():
        for item in missing:
            path = _kept_path(root, item["path"])
            if item in gone or item["sha256"] is not None and digest(path) != item["sha256"]:
                logging.getLogger(__name__).warning("An attachment of this backup is missing or damaged and was left out")
            else:
                yield path, root / item["path"]

    _place(whole(), root, sum(item["size"] for item in missing), digest)


def drop_all_but(root: Path, needed: set[str]) -> None:
    for relative in kept(root).keys() - needed:
        with suppress(OSError):  # Held open: it goes the next time.
            _kept_path(root, relative).unlink()


def clear_unfinished(root: Path) -> None:
    for prefix in (_LIVE, _KEPT):
        for path in (root / prefix).glob(f"**/{_UNFINISHED}*"):
            with suppress(OSError):
                path.unlink()


def _place(pairs: Iterable[tuple[Path, Path]], root: Path, size: int, digest: Callable[[Path], str], *, copy: bool = True) -> None:
    """Give each source its second name, or a copy when the file system knows no second names."""
    room = False
    for source, target in pairs:
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(_UNFINISHED + target.name)
        staged.unlink(missing_ok=True)
        try:
            os.link(source, staged)
        except OSError:
            if not copy or not source.exists():
                continue
            if not room and (needed := int(size * 1.2)) > shutil.disk_usage(root).free:
                raise OSError(errno.ENOSPC, f"The images and files require {needed} bytes of free space") from None
            room = True
            try:
                _copy(source, staged)
                if digest(staged) != digest(source):
                    raise OSError(errno.EIO, "A copied attachment differs from its original")
            except OSError:
                staged.unlink(missing_ok=True)
                raise
        os.replace(staged, target)
        staged.unlink(missing_ok=True)  # Renaming onto another name of the same file does nothing.


def _copy(source: Path, target: Path) -> None:
    with source.open("rb") as original, target.open("wb") as copy:
        shutil.copyfileobj(original, copy, 1024 * 1024)
        copy.flush()
        os.fsync(copy.fileno())
