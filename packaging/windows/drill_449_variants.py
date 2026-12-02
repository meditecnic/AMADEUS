"""[449] One-off drill: recompile Tauri's generated installer.nsi with deliberately broken hooks.

Each variant copies the hooks and stale_files.py into a mirror of the repository layout (the
hooks find stale_files.py three directories up), changes one place and recompiles with the NSIS
that Tauri used for the real build. "control" recompiles without a change, to show that
recompiling alone does not change the result.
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
VARIANTS = {
    "control": [],
    # Requirement 1/3: no deletion by the release lists on upgrade or uninstall.
    "break-manifest": [("desktop/src-tauri/windows/hooks.nsh", "  !insertmacro AMADEUS_STALE_FILES\n", "", 2)],
    # Requirement 4: remove the old files' directories recursively instead of only when empty.
    "break-recursive": [("packaging/windows/stale_files.py", "lines += [f'  RMDir \"$INSTDIR", "lines += [f'  RMDir /r \"$INSTDIR", 1)],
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
    running = {}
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
        copy.write_text(outfile.sub(lambda _: f'!define OUTFILE "{target}"',
                                    hooks_include.sub(lambda _: f'!include "{hooks / "hooks.nsh"}"', script)),
                        encoding="utf-8")
        # Solid LZMA over the whole payload takes about 15 minutes per variant; zlib changes only
        # the compression of the installer, not its script.
        log = (variant.parent / f"{name}.log").open("w", encoding="utf-8")
        running[name] = (subprocess.Popen([str(makensis), "-INPUTCHARSET", "UTF8", "-OUTPUTCHARSET", "UTF8", "-V2",
                                           "-XSetCompressor /FINAL zlib", copy.name], cwd=nsi.parent,
                                          stdout=log, stderr=subprocess.STDOUT), log, target, hooks)
    failed = []
    for name, (process, log, target, hooks) in running.items():
        code = process.wait()
        log.close()
        shutil.rmtree(args.output / name / "src")
        print(f"VARIANT {name} makensis exit {code}", flush=True)
        print((args.output / f"{name}.log").read_text(encoding="utf-8", errors="replace")[-2000:], flush=True)
        if code or not target.is_file():
            failed.append(name)
    if failed:
        raise RuntimeError(f"makensis failed for {failed}")


if __name__ == "__main__":
    main()
