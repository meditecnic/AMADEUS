"""Only this repository's own release builds may become a rehearsal candidate."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "release_candidate.py"
sys.path.insert(0, str(SCRIPT.parent))
from release_candidate import check_candidate

REPOSITORY = {"id": 1001, "full_name": "meditecnic/AMADEUS"}
FORK = {"id": 2002, "full_name": "someone/AMADEUS"}


def release_run(event: str, head: dict | None, **changes) -> dict:
    run = {"id": 7, "path": ".github/workflows/release.yml", "conclusion": "success",
           "event": event, "repository": REPOSITORY, "head_repository": head}
    run.update(changes)
    return run


class ReleaseCandidateTests(unittest.TestCase):
    def test_accepts_tag_manual_and_same_repository_pull_request_builds(self):
        for event in ("push", "workflow_dispatch", "pull_request"):
            check_candidate(release_run(event, dict(REPOSITORY)))

    def test_rejects_fork_pull_request_build(self):
        with self.assertRaisesRegex(ValueError, "built from someone/AMADEUS, not meditecnic/AMADEUS"):
            check_candidate(release_run("pull_request", FORK))
        with self.assertRaisesRegex(ValueError, "built from None"):
            check_candidate(release_run("pull_request", None))

    def test_rejects_other_workflows_and_unsuccessful_runs(self):
        for changes in ({"path": ".github/workflows/ci.yml"}, {"conclusion": "failure"}, {"conclusion": None}):
            with self.assertRaisesRegex(ValueError, "not a successful Windows release run"):
                check_candidate(release_run("push", dict(REPOSITORY), **changes))

    def test_command_exits_nonzero_with_reason_for_fork_build(self):
        def run(payload: dict) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(payload),
                                  capture_output=True, text=True, check=False)

        self.assertEqual(run(release_run("pull_request", dict(REPOSITORY))).returncode, 0)
        rejected = run(release_run("pull_request", FORK))
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("built from someone/AMADEUS", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
