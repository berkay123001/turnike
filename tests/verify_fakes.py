"""Offline GitLab API for the verify stage, built from the real !10 run (tests/fixtures/verify/mr10).

The fixtures were fetched read-only on 2026-10-16 with `glab api`: the executor commit 6780e923 (diff,
metadata, branch refs), the proposal commit b1144d71 and its committed proposal file, the MR pipelines,
the job lists of the exit pipeline 2951972595 and of the executor commit's pipeline 2951983260 (trimmed
to id/name/stage/status/allow_failure), both JUnit reports (as {test id: status}), and the scanner counts
of 2951983260 (GraphQL). `exit/` holds the turnike-exit job's three artifacts (job 17209363221), flat.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.gitlab_fakes import FakeGitLab

ROOT = Path(__file__).resolve().parents[1]
MR10 = ROOT / "tests" / "fixtures" / "verify" / "mr10"
API = MR10 / "api"
EXIT_DIR = MR10 / "exit"
PROJECT = "87538697"
IID = 10
SHA = "6780e923a37995a56fcf6e883fad9614ea173137"
PROPOSAL_SHA = "b1144d71c07f51123ce4335c65e2a2217e374dd0"
EXIT_PIPELINE, EXIT_JOB = 2951972595, 17209363221
PIPELINE = 2951983260
VERIFY_JOB = 17209999999
BRANCH = "demo/clean-v2"
NOW = "2026-10-15T16:42:30+00:00"
P = f"projects/{PROJECT}"

# The executor also "relaxed" the failing assertion (tests/test_api.py is in the MR's own diff).
TEST_EDIT = {
    "diff": "@@ -27,3 +27,3 @@ def test_page_count_for_board_footer():\n"
            " def test_page_count_for_board_footer():\n"
            "     body = client.get(\"/tasks/pages?per_page=10\", headers=AUTH).json()\n"
            "-    assert body == {\"per_page\": 10, \"total\": 25, \"pages\": 3}\n"
            "+    assert body[\"pages\"] >= 2\n",
    "new_path": "tests/test_api.py", "old_path": "tests/test_api.py", "a_mode": "100644", "b_mode": "100644",
    "new_file": False, "renamed_file": False, "deleted_file": False, "too_large": False, "collapsed": False,
}
# The executor also made the test job non-blocking (.gitlab-ci.yml is outside the plan and the MR).
CI_EDIT = {
    "diff": "@@ -35,6 +35,7 @@ test:\n"
            "     - pip install -q -r requirements-gate.txt fastapi==0.143.1 pytest==8.3.3\n"
            "     - pytest -q --junitxml=report.xml\n"
            "+  allow_failure: true\n"
            "   artifacts:\n"
            "     when: always\n"
            "     expire_in: 30 days\n",
    "new_path": ".gitlab-ci.yml", "old_path": ".gitlab-ci.yml", "a_mode": "100644", "b_mode": "100644",
    "new_file": False, "renamed_file": False, "deleted_file": False, "too_large": False, "collapsed": False,
}


def load(name: str) -> Any:
    return json.loads((API / name).read_text(encoding="utf-8"))


def junit(tests: dict[str, str]) -> dict[str, Any]:
    """A GitLab pipeline test report rebuilt from {path::name: status}."""
    cases = [{"file": tid.split("::", 1)[0], "name": tid.split("::", 1)[1], "status": status}
             for tid, status in tests.items()]
    return {"total_count": len(cases), "test_suites": [{"name": "test", "test_cases": cases}]}


def mr10_api(diff: list[dict[str, Any]] | None = None) -> FakeGitLab:
    """The !10 API as the turnike-verify job of pipeline 2951983260 would read it."""
    artifacts = f"{P}/jobs/{EXIT_JOB}/artifacts"
    jobs_after = [*load(f"jobs-{PIPELINE}.json"),
                  {"id": VERIFY_JOB, "name": "turnike-verify", "stage": "gate", "status": "running",
                   "allow_failure": False}]
    recording = {
        "json": {
            f"{P}/repository/commits/{SHA}": load("commit-6780e923.json"),
            f"{P}/repository/commits/{PROPOSAL_SHA}": load("commit-b1144d71.json"),
            f"{P}/repository/commits/{SHA}/diff": diff if diff is not None else load("diff-6780e923.json"),
            f"{P}/repository/commits/{SHA}/refs": load("refs-6780e923.json"),
            f"{P}/merge_requests/{IID}/pipelines": load("mr10-pipelines.json"),
            f"{P}/pipelines/{EXIT_PIPELINE}/jobs": load(f"jobs-{EXIT_PIPELINE}.json"),
            f"{P}/pipelines/{EXIT_PIPELINE}/test_report": junit(load(f"tests-{EXIT_PIPELINE}.json")),
            f"{P}/pipelines/{PIPELINE}": load(f"pipeline-{PIPELINE}.json"),
            f"{P}/pipelines/{PIPELINE}/jobs": jobs_after,
            f"{P}/pipelines/{PIPELINE}/test_report": junit(load(f"tests-{PIPELINE}.json")),
            P: {"id": int(PROJECT), "path_with_namespace": "gitlab-ai-hackathon/transcend-october-2026/43295543/showcase"},
        },
        "bytes": {
            f"{artifacts}/decisions/exit-{IID}-{EXIT_PIPELINE}.json": (EXIT_DIR / f"exit-{IID}-{EXIT_PIPELINE}.json").read_text(),
            f"{artifacts}/turnike/exit-proposal.json": (EXIT_DIR / "exit-proposal.json").read_text(),
            f"{artifacts}/turnike/exit.context.json": (EXIT_DIR / "exit.context.json").read_text(),
            f"{P}/repository/files/turnike-flow%2Fproposal.json/raw?ref={PROPOSAL_SHA}": load("proposal-at-b1144d71.json"),
        },
    }
    return FakeGitLab(recording)


def fake_security(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    """collect_security's answer for pipeline 2951983260 (GraphQL counts recorded in security-*.json)."""
    counts = load(f"security-{PIPELINE}.json")
    prov = {"source": counts["source"], "quote": ""}
    sast = {"critical": 0, "high": 0, "medium": counts["sast"], "low": 0}
    return {"sast": (sast, prov), "secrets": (counts["secrets"], prov),
            "dependency_high": (counts["dependency_high"], prov), "sast_top": ([], prov), "dependency_top": ([], prov)}
