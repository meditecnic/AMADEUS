"""Write the NSIS list of files an earlier Amadeus release installed that this installer does not.

desktop/src-tauri/windows/stale-cleanup.nsh runs this through !system while makensis compiles
Tauri's installer.nsi, so "this installer" is exactly the file list being compiled.
installed-files/<version>.txt holds every file one published release put in its installation
directory; add the list of each release when it is published.
"""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re

MANIFESTS = Path(__file__).resolve().with_name("installed-files")
RESOURCE = re.compile(r'^\s*File /a "/oname=([^"]+)"', re.M)  # Tauri's resources and sidecars.
MAIN_BINARY = re.compile(r'^!define MAINBINARYNAME "([^"]+)"', re.M)
UNSAFE = re.compile(r'["*?<>|:\\\x00-\x1f]')


def released_files(directory: Path = MANIFESTS) -> dict[str, str]:
    """Relative paths from every release list, keyed case-insensitively as Windows compares them."""
    files: dict[str, str] = {}
    for manifest in sorted(directory.glob("*.txt")):
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = PurePosixPath(line).parts
            if line.startswith("/") or UNSAFE.search(line) or "/".join(parts) != line or {".", ".."} & set(parts):
                raise ValueError(f"{manifest.name}: not a plain relative path: {line!r}")
            files.setdefault(line.casefold(), line)
    return files


def installed_files(nsi: str) -> set[str]:
    main = MAIN_BINARY.findall(nsi)
    if len(main) != 1:
        raise ValueError("installer.nsi does not define MAINBINARYNAME once")
    # Tauri escapes $ and ` for NSIS in the /oname value.
    names = [name.replace("$\\`", "`").replace("$$", "$").replace("\\", "/") for name in RESOURCE.findall(nsi)]
    if not names:  # Otherwise every listed file, including the ones just installed, would be deleted.
        raise ValueError("installer.nsi installs no File /a /oname resources; has Tauri's template changed?")
    return {name.casefold() for name in (*names, main[0] + ".exe", "uninstall.exe")}


def stale_files(released: dict[str, str], installed: set[str]) -> list[str]:
    return sorted(path for key, path in released.items() if key not in installed)


def render(stale: list[str]) -> str:
    """Delete each file, then try each parent directory deepest first; RMDir without /r only
    removes a directory that is already empty."""
    def nsis(path: str) -> str:
        return path.replace("/", "\\").replace("$", "$$")

    directories = {str(parent).casefold(): str(parent) for path in stale
                   for parent in PurePosixPath(path).parents if str(parent) != "."}
    lines = ["!macro AMADEUS_STALE_FILES"]
    lines += [f'  !insertmacro AMADEUS_DELETE_STALE_FILE "{nsis(path)}"' for path in stale]
    lines += [f'  RMDir "$INSTDIR\\{nsis(path)}"'
              for path in sorted(directories.values(), key=lambda path: (-path.count("/"), path))]
    return "\n".join([*lines, "!macroend", ""])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer_nsi", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    stale = stale_files(released_files(), installed_files(args.installer_nsi.read_text(encoding="utf-8-sig")))
    args.output.write_text(render(stale), encoding="utf-8")
    print(f"AMADEUS_STALE_FILES {len(stale)} file(s) from earlier releases", flush=True)


if __name__ == "__main__":
    main()
