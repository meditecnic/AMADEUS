"""[456] Independent recheck B: recompile Tauri's installer.nsi with control and post-uninstall break variants.

Recompiles sequentially with the exact NSIS Tauri used (zlib compression) so concurrent stale_files.py
writes to installed-files.txt cannot race.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess

REPO = Path(__file__).resolve().parents[2]
SOURCES = ("desktop/src-tauri/windows", "packaging/windows/installed-files")
FILES = ("packaging/windows/stale_files.py",)

POSTUNINSTALL_FULL = (
    "!macro NSIS_HOOK_POSTUNINSTALL\n"
    "  !insertmacro AMADEUS_STALE_FILES\n"
    '  RMDir "$INSTDIR"\n'
    "!macroend"
)

VARIANTS = {
    "control": [],
    # Requirement 3: leave NSIS_HOOK_POSTINSTALL intact, drop AMADEUS_STALE_FILES only from POSTUNINSTALL.
    "break-postuninstall": [(
        "desktop/src-tauri/windows/hooks.nsh",
        POSTUNINSTALL_FULL,
        '!macro NSIS_HOOK_POSTUNINSTALL\n  RMDir "$INSTDIR"\n!macroend',
        1,
    )],
    # Requirement 3/4: keep AMADEUS_STALE_FILES in both hooks, drop only final RMDir "$INSTDIR" in POSTUNINSTALL.
    "break-postuninstall-rmdir": [(
        "desktop/src-tauri/windows/hooks.nsh",
        POSTUNINSTALL_FULL,
        "!macro NSIS_HOOK_POSTUNINSTALL\n  !insertmacro AMADEUS_STALE_FILES\n!macroend",
        1,
    )],
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--installer-name", required=True)
    args = parser.parse_args()
    nsi = next((args.work_dir / "cargo-target").rglob("nsis/x64/installer.nsi"))
    makensis = min((Path(os.environ["LOCALAPPDATA"]) / "tauri").rglob("makensis.exe"), key=lambda p: len(p.parts))
    print(f"NSI {nsi}\nMAKENSIS {makensis}", flush=True)
    script = nsi.read_text(encoding="utf-8")
    hooks_include = re.compile(r'!include "[^"\r\n]*hooks\.nsh"')
    outfile = re.compile(r'!define OUTFILE "[^"\r\n]*"')
    if len(hooks_include.findall(script)) != 1 or len(outfile.findall(script)) != 1:
        raise RuntimeError("installer.nsi does not have exactly one hooks include and OUTFILE")
    failed = []
    for name, patches in VARIANTS.items():
        variant = (args.output / name).resolve()
        variant.mkdir(parents=True)
        mirror = variant / "src"
        for source in SOURCES:
            shutil.copytree(REPO / source, mirror / source)
        for source in FILES:
            shutil.copyfile(REPO / source, mirror / source)
        for relative, old, new, count in patches:
            path = mirror / relative
            text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            if text.count(old) != count:
                raise RuntimeError(f"{name}: patch target found {text.count(old)} times in {relative}")
            path.write_text(text.replace(old, new), encoding="utf-8")
        hooks = mirror / "desktop/src-tauri/windows"
        target = variant / args.installer_name
        copy = nsi.with_name(f"installer-{name}.nsi")
        copy.write_text(
            outfile.sub(
                lambda _: f'!define OUTFILE "{target}"',
                hooks_include.sub(lambda _: f'!include "{hooks / "hooks.nsh"}"', script),
            ),
            encoding="utf-8",
        )
        log_path = variant.parent / f"{name}.log"
        with log_path.open("w", encoding="utf-8") as log:
            done = subprocess.run(
                [str(makensis), "-INPUTCHARSET", "UTF8", "-OUTPUTCHARSET", "UTF8", "-V2",
                 "-XSetCompressor /FINAL zlib", "-XSetCompress off", copy.name],
                cwd=nsi.parent,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=600,
            )
        shutil.rmtree(mirror)
        print(f"VARIANT {name} makensis exit {done.returncode}", flush=True)
        print(log_path.read_text(encoding="utf-8", errors="replace")[-2000:], flush=True)
        if done.returncode or not target.is_file():
            failed.append(name)
    if failed:
        raise RuntimeError(f"makensis failed for {failed}")


if __name__ == "__main__":
    main()
