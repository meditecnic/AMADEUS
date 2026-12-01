"""Validate release versions and collect the Windows release files."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
from urllib.parse import quote

from bundle_support import digest, write_json

REPO = Path(__file__).resolve().parents[2]
NOTES_DIR = REPO / ".github/release-notes"
TEMPLATE = REPO / ".github/release-template.md"
PUBLIC_KEY_PLACEHOLDER = "REPLACE_WITH_TAURI_UPDATER_PUBLIC_KEY"


def check_version(config: dict, tag: str) -> str:
    version = config["version"]
    if tag and tag != "v" + version:
        raise ValueError(f"Tag {tag} does not match tauri.conf.json version {version}")
    return version


def check_signing(config: dict, tag: str, has_private_key: bool) -> None:
    if not tag:
        return
    key = config.get("plugins", {}).get("updater", {}).get("pubkey", "").strip()
    if not key or key == PUBLIC_KEY_PLACEHOLDER:
        raise ValueError("Tag build requires a real updater public key; pubkey is still a placeholder")
    if not has_private_key:
        raise ValueError("Tag build requires TAURI_SIGNING_PRIVATE_KEY")


def update_notes(version: str, notes_dir: Path, required: bool) -> str:
    """Return the user-facing notes for this version; a tag build must have them."""
    path = notes_dir / f"{version}.md"
    # utf-8-sig drops a leading BOM, which strip() keeps and which would pass as text.
    notes = path.read_text(encoding="utf-8-sig").strip() if path.is_file() else ""
    if required and not notes:
        raise ValueError(f"Tag build requires update notes in .github/release-notes/{version}.md")
    return notes


def release_body(version: str, notes_dir: Path, template: str) -> str:
    notes = update_notes(version, notes_dir, required=True)
    return f"## 本版更新\n\n{notes}\n\n## 安装须知\n\n{template.replace('<版本>', version)}"


def latest_manifest(version: str, installer: Path, signature: str, notes: str, repository: str) -> dict:
    if not signature.strip():
        raise ValueError("Updater signature is empty")
    return {"version": version, "notes": notes, "platforms": {"windows-x86_64": {
        "url": f"https://github.com/{repository}/releases/download/v{version}/{quote(installer.name)}",
        "signature": signature.strip(),
    }}}


def collect(work: Path, output: Path, notes_dir: Path, repository: str, tag: str) -> None:
    result = json.loads((work / "installer-result.json").read_text(encoding="utf-8"))
    version = check_version(result["config"], tag)
    notes = update_notes(version, notes_dir, required=bool(tag))
    output.mkdir(parents=True, exist_ok=False)
    installer = Path(result["installer"])
    sources = work / "materials" / f"amadeus-{version}-speech-sources.zip"
    for path in (installer, sources):
        shutil.copyfile(path, output / path.name)
    signature = result.get("updater_signature")
    if signature:
        signature = Path(signature)
        shutil.copyfile(signature, output / signature.name)
        write_json(output / "latest.json", latest_manifest(
            version, installer, signature.read_text(encoding="utf-8"), notes, repository))
    elif tag:
        raise ValueError("Tag build is missing the signed updater artifact")
    checksums = "".join(f"{digest(path)}  {path.name}\n" for path in sorted(output.iterdir()))
    (output / "SHA256SUMS.txt").write_text(checksums, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "collect", "body"))
    parser.add_argument("--config", type=Path, default=REPO / "desktop/src-tauri/tauri.conf.json")
    parser.add_argument("--tag", default=os.environ.get("RELEASE_TAG", ""))
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--notes-dir", type=Path, default=NOTES_DIR)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", "meditecnic/AMADEUS"))
    args = parser.parse_args()
    if args.mode == "check":
        config = json.loads(args.config.read_text(encoding="utf-8"))
        version = check_version(config, args.tag)
        check_signing(config, args.tag, bool(os.environ.get("TAURI_SIGNING_PRIVATE_KEY")))
        update_notes(version, args.notes_dir, required=bool(args.tag))
        print("version=" + version)
    elif args.mode == "body":
        if args.output is None:
            parser.error("body requires --output")
        version = check_version(json.loads(args.config.read_text(encoding="utf-8")), args.tag)
        args.output.write_text(release_body(version, args.notes_dir, TEMPLATE.read_text(encoding="utf-8")),
                               encoding="utf-8")
    else:
        if args.work_dir is None or args.output is None:
            parser.error("collect requires --work-dir and --output")
        collect(args.work_dir, args.output, args.notes_dir, args.repository, args.tag)


if __name__ == "__main__":
    main()
