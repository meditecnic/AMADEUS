"""Package the pinned models.dev v2 response supplied as a local file."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

SOURCE = "https://models.dev/experimental/v2.0/api.json"
REVISION = "3472c6cf78acd35e94b7af2654441cff51ba82ee"
DOWNLOADED_AT = "2026-12-09T05:59:03+00:00"
SHA256 = "371429376d455f6c05f92e24a22a7a2e6637fc55958b795950a812a00b214930"
DESTINATION = Path(__file__).resolve().parents[1] / "backend/characters/models-dev-v2.json.gz"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help=f"Saved response from {SOURCE}")
    args = parser.parse_args()
    raw = args.source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        parser.error("source SHA-256 does not match the pinned download")
    snapshot = {
        "schema": 2, "source": SOURCE, "source_revision": REVISION, "source_sha256": SHA256,
        "verified_at": DOWNLOADED_AT, "providers": json.loads(raw),
    }
    content = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
    DESTINATION.write_bytes(gzip.compress(content, mtime=0))


if __name__ == "__main__":
    main()
