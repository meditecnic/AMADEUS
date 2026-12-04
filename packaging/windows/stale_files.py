"""Write the NSIS list of files an earlier Amadeus release installed that this installer does not.

desktop/src-tauri/windows/stale-cleanup.nsh runs this through !system while makensis compiles
Tauri's installer.nsi, so "this installer" is exactly the file list being compiled. The same run
writes that list to installed-files.txt next to installer.nsi; the release build uploads it.
installed-files/v<version>.txt holds every file one published release put in its installation
directory: archive each release's list there once it is published (--require-list checks it).
"""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re

MANIFESTS = Path(__file__).resolve().with_name("installed-files")
EXPORT = "installed-files.txt"
INSTALL_SECTION = re.compile(r"^Section Install[ \t]*$(.*?)^SectionEnd[ \t]*$", re.M | re.S)
FILE_LINE = re.compile(r"^[ \t]*File\b.*$", re.M)
RESOURCE = re.compile(r'[ \t]*File /a "/oname=([^"]+)" ')  # Tauri's resources and sidecars.
OTHER_FILES = ('File "${MAINBINARYSRCPATH}"',)  # Named through MAINBINARYNAME.
MAIN_BINARY = re.compile(r'^!define MAINBINARYNAME "([^"]+)"', re.M)
UNSAFE = re.compile(r'["*?<>|:\\`\x00-\x1f]')
RELEASE_TAG = re.compile(r"v\d+\.\d+\.\d+")


def plain_path(path: str, where: str) -> str:
    parts = PurePosixPath(path).parts
    if path.startswith("/") or UNSAFE.search(path) or "/".join(parts) != path or {".", ".."} & set(parts):
        raise ValueError(f"{where}: not a plain relative path: {path!r}")
    return path


def released_files(directory: Path = MANIFESTS) -> dict[str, str]:
    """Relative paths from every release list, keyed case-insensitively as Windows compares them."""
    files: dict[str, str] = {}
    for manifest in sorted(directory.glob("*.txt")):
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                files.setdefault(plain_path(line, manifest.name).casefold(), line)
    return files


def installed_files(nsi: str) -> dict[str, str]:
    """Every file the Install section writes, keyed case-insensitively. Any File line this does not
    understand stops the build: a missed file would count as old and be deleted after install."""
    main = MAIN_BINARY.findall(nsi)
    sections = INSTALL_SECTION.findall(nsi)
    if len(main) != 1 or len(sections) != 1:
        raise ValueError("installer.nsi does not define MAINBINARYNAME and Section Install once")
    names = []
    for line in FILE_LINE.findall(sections[0]):
        if match := RESOURCE.match(line):  # Tauri escapes $ for NSIS in the /oname value.
            names.append(plain_path(match[1].replace("$$", "$").replace("\\", "/"), "installer.nsi"))
        elif line.strip() not in OTHER_FILES and not line.strip().startswith('File "/oname=$TEMP\\'):  # WebView2.
            raise ValueError(f"installer.nsi installs a file in an unknown form: {line.strip()!r}")
    if not names:
        raise ValueError("installer.nsi installs no File /a /oname resources; has Tauri's template changed?")
    return {name.casefold(): name for name in (*names, main[0] + ".exe", "uninstall.exe")}


def stale_files(released: dict[str, str], installed: dict[str, str]) -> list[str]:
    return sorted(path for key, path in released.items() if key not in installed)


def render(stale: list[str]) -> str:
    """Delete each file, then try each parent directory deepest first; RMDir without /r only
    removes a directory that is already empty. Failures are reported, never left in the error flag."""
    def nsis(path: str) -> str:
        return path.replace("/", "\\").replace("$", "$$")

    directories = {str(parent).casefold(): str(parent) for path in stale
                   for parent in PurePosixPath(path).parents if str(parent) != "."}
    lines = ["!macro AMADEUS_STALE_FILES"]
    lines += [f'  !insertmacro AMADEUS_DELETE_STALE_FILE "{nsis(path)}"' for path in stale]
    lines += [f'  RMDir "$INSTDIR\\{nsis(path)}"'
              for path in sorted(directories.values(), key=lambda path: (-path.count("/"), path))]
    return "\n".join([*lines, "  ClearErrors", "!macroend", ""])


def export(installed: dict[str, str]) -> str:
    return "\n".join(["# Every file this installer puts in the installation directory, from its installer.nsi.",
                      *sorted(installed.values()), ""])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer_nsi", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--require-list", metavar="TAG", help="fail unless installed-files/TAG.txt lists files")
    args = parser.parse_args(argv)
    if args.require_list:
        if not RELEASE_TAG.fullmatch(args.require_list):
            parser.error(f"not a release tag: {args.require_list!r}")
        archived = MANIFESTS / f"{args.require_list}.txt"
        if not (archived.is_file() and len(released_files(archived.parent)) and any(
                line and not line.startswith("#") for line in archived.read_text(encoding="utf-8").splitlines())):
            parser.exit(1, f"Archive the installed files of {args.require_list} as "
                           f"packaging/windows/installed-files/{archived.name} (installed-files artifact of its build)\n")
        print(f"AMADEUS_RELEASE_LIST {args.require_list} archived", flush=True)
        return
    if not (args.installer_nsi and args.output):
        parser.error("installer_nsi and output are required")
    installed = installed_files(args.installer_nsi.read_text(encoding="utf-8-sig"))
    stale = stale_files(released_files(), installed)
    args.output.write_text(render(stale), encoding="utf-8")
    args.installer_nsi.with_name(EXPORT).write_text(export(installed), encoding="utf-8")
    print(f"AMADEUS_STALE_FILES {len(stale)} file(s) from earlier releases; {len(installed)} installed", flush=True)


if __name__ == "__main__":
    main()
