"""Accept a workflow run as a rehearsal candidate only if this repository built it.

Reads the run object from the GitHub REST API (actions/runs/<id>) on standard input.
Branch, tag, manual and same-repository pull request builds pass; a pull request from
a fork does not, because its installer would run with administrator rights on the runner.
"""
from __future__ import annotations

import json
import sys

RELEASE_WORKFLOW = ".github/workflows/release.yml"


def check_candidate(run: dict) -> None:
    if run.get("path") != RELEASE_WORKFLOW or run.get("conclusion") != "success":
        raise ValueError(f"Run {run.get('id')} is not a successful Windows release run")
    head = run.get("head_repository") or {}
    if head.get("id") != run["repository"]["id"]:
        raise ValueError(f"Run {run.get('id')} was built from {head.get('full_name')}, "
                         f"not {run['repository']['full_name']}")


def main() -> None:
    try:
        check_candidate(json.load(sys.stdin))
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
