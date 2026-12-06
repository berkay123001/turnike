"""The verified commit must still be the MR head once the verdict exists (external audit 2026-10-20).

The flow captured the executor's head H, waited for H's pipeline and judged H; a commit B pushed to the MR branch
meanwhile kept H contained in the branch (the refs check passed) and the flow returned ALLOW while B was the real
head. Now the MR and its source branch are re-read after the verdict (gate/flow_verify.py `branch_moved`), and a
moved head holds the step and the CI job's record (`held_after_move`: ESCALATE, a BLOCK stays).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

import gate.verify_collect as verify_collect
from gate import verify_cli
from gate.gitlab_api import GitLabError
from gate.policy import load_policy
from gate.schema import DecisionRecord
from gate.verify import ALL_PASSED
from gate.verify_text import verify_headline, verify_short
from tests import verify_fakes as vf
from tests.test_verify_stage import _flow, _flow_api, workdir  # noqa: F401 - the workdir fixture

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
POLICY = load_policy(POLICY_PATH)
MR_PATH = f"{vf.P}/merge_requests/{vf.IID}"
BRANCH_PATH = f"{vf.P}/repository/branches/demo%2Fclean-v2"
LATER = "e" * 40
MOVED_REASON = (f"Gate rule 'verify_branch_moved' fired (ESCALATE): the MR branch moved to {LATER[:8]} after the "
                f"verified commit {vf.SHA[:8]}; that commit was not judged")


class Moving:
    """Wrap a fake: after `after` reads of `path`, answer `later` instead (a push between the verdict and the
    re-read). Everything else is delegated."""

    def __init__(self, inner: Any, path: str, later: Any, after: int = 1) -> None:
        self._inner, self._path, self._later, self._after = inner, path, later, after
        self.reads = 0

    def get_json(self, path: str, params: Any = None) -> Any:
        if path == self._path:
            self.reads += 1
            if self.reads > self._after:
                if isinstance(self._later, BaseException):
                    raise self._later
                return self._later
        return self._inner.get_json(path, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _local(workdir: Path) -> dict[str, Any]:
    return json.loads((workdir / "turnike-flow" / "verify.local.json").read_text())


def _summary(workdir: Path) -> dict[str, Any]:
    return json.loads((workdir / "turnike-flow" / "verify.decision.json").read_text())


# ----------------------------------------------------------------------------- the flow step

def test_a_commit_pushed_after_the_verdict_holds_the_flow(workdir: Path) -> None:
    """The MR sha re-read after the verdict is B, not the judged H: ESCALATE, and the note says which commit."""
    moving = Moving(_flow_api(), MR_PATH, {"iid": vf.IID, "source_branch": vf.BRANCH, "target_branch": "main",
                                           "sha": LATER})
    assert _flow(moving) == "ESCALATE"
    assert moving.reads == 2  # once for the head before the pipeline wait, once after the verdict
    local = _local(workdir)
    assert local["decision"] == "ESCALATE" and local["hard_rules_fired"] == ["verify_branch_moved"]
    assert local["reasons"] == [MOVED_REASON] and local["gate_available"] is True
    assert _summary(workdir)["reasons"][0] == MOVED_REASON


def test_a_branch_head_the_mr_has_not_caught_up_with_holds_the_flow_too(workdir: Path) -> None:
    """The source branch endpoint answers first after a push; the MR's own sha may lag. Either moving is a hold."""
    moving = Moving(_flow_api(), BRANCH_PATH, {"commit": {"id": LATER}})
    assert _flow(moving) == "ESCALATE"
    assert moving.reads == 2 and _local(workdir)["reasons"] == [MOVED_REASON]


def test_a_block_stays_a_block_when_the_branch_moved(workdir: Path) -> None:
    api = Moving(_flow_api(diff=[*vf.load("diff-6780e923.json"), vf.CI_EDIT]), MR_PATH,
                 {"iid": vf.IID, "source_branch": vf.BRANCH, "target_branch": "main", "sha": LATER})
    assert _flow(api) == "BLOCK"
    local = _local(workdir)
    assert local["decision"] == "BLOCK" and local["hard_rules_fired"][-1] == "verify_branch_moved"
    assert local["hard_rules_fired"][:2] == ["verify_outside_plan", "verify_control_weakening"]
    assert local["reasons"][-1] == MOVED_REASON


def test_an_unreadable_re_read_fails_closed(workdir: Path) -> None:
    """Whether H is still the head is unknown: never an ALLOW."""
    moving = Moving(_flow_api(), MR_PATH, GitLabError(f"GET {MR_PATH}: HTTP 503", 503))
    assert _flow(moving) == "ESCALATE"
    reason = _local(workdir)["reasons"][0]
    assert reason.startswith("Gate rule 'verify_branch_moved' fired (ESCALATE): the MR head could not be re-read")
    assert "HTTP 503" in reason and vf.SHA[:8] in reason


def test_an_unchanged_head_allows_as_before(workdir: Path) -> None:
    assert _flow(_flow_api()) == "ALLOW"
    local = _local(workdir)
    assert local["hard_rules_fired"] == [] and local["reasons"] == [ALL_PASSED]


def test_the_re_read_comes_after_the_pipeline_wait(workdir: Path) -> None:
    """The verdict first, the head check last: a push during the wait is caught, not a push before it."""
    api = Moving(_flow_api(verify_job="running"), MR_PATH, {"iid": vf.IID, "source_branch": vf.BRANCH,
                                                            "target_branch": "main", "sha": LATER})
    api.json_map[f"{vf.P}/merge_requests/{vf.IID}/pipelines"] = [
        {**p, "status": "running"} if p["id"] == vf.PIPELINE else p for p in vf.load("mr10-pipelines.json")]
    sleeps: list = []
    assert _flow(api, sleeps) == "ESCALATE" and len(sleeps) == 36 and api.reads == 2


# ----------------------------------------------------------------------------- the CI job

def _args(tmp_path: Path, bundle: Path | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    verify_cli.add_arguments(parser)
    source = ["--bundle", str(bundle), "--plan", str(vf.EXIT_DIR)] if bundle else [
        "--plan", "auto", "--project", vf.PROJECT, "--pipeline", str(vf.PIPELINE), "--job-id", str(vf.VERIFY_JOB),
        "--source-branch", vf.BRANCH]
    return parser.parse_args(["--mr", str(vf.IID), "--commit", vf.SHA, *source, "--policy", str(POLICY_PATH),
                              "--out", str(tmp_path / "record.json"), "--now", vf.NOW])


def _ci_api(head: str, diff: list | None = None) -> Any:
    api = vf.mr10_api(diff)
    api.json_map[MR_PATH] = {"iid": vf.IID, "source_branch": vf.BRANCH, "target_branch": "main", "sha": head}
    api.json_map[BRANCH_PATH] = {"commit": {"id": head}}
    return api


@pytest.fixture(autouse=True)
def _no_scanners(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verify_collect, "collect_security", vf.fake_security)


def _record(tmp_path: Path) -> DecisionRecord:
    return DecisionRecord.model_validate_json((tmp_path / "record.json").read_text(encoding="utf-8"))


def test_the_ci_job_holds_a_judged_commit_that_is_no_longer_the_head(tmp_path: Path) -> None:
    assert verify_cli.run(_args(tmp_path), api=_ci_api(LATER)) == 10
    record = _record(tmp_path)
    assert (record.decision, record.hard_rules_fired, record.gate_available) == ("ESCALATE", ("verify_branch_moved",), True)
    assert record.reasons == (MOVED_REASON,)
    explanation = record.explanations[-1]
    assert (explanation.name, explanation.kind, explanation.decision, explanation.source) == (
        "verify_branch_moved", "verify", "ESCALATE", "catalog")
    assert verify_headline(record, verify_short(record, record.explanations)) == (
        "Held for a person. The MR branch moved after the verified commit.")


def test_the_ci_job_keeps_a_block_and_names_the_move(tmp_path: Path) -> None:
    api = _ci_api(LATER, diff=[*vf.load("diff-6780e923.json"), vf.CI_EDIT])
    assert verify_cli.run(_args(tmp_path), api=api) == 20
    record = _record(tmp_path)
    assert record.decision == "BLOCK" and record.hard_rules_fired[-1] == "verify_branch_moved"
    assert record.reasons[-1] == MOVED_REASON


def test_the_ci_job_allows_an_unchanged_head_with_the_same_record_as_before(tmp_path: Path) -> None:
    assert verify_cli.run(_args(tmp_path), api=_ci_api(vf.SHA)) == 0
    record = _record(tmp_path)
    assert record.hard_rules_fired == () and record.reasons == (ALL_PASSED,) and record.explanations == ()


def test_the_ci_job_fails_closed_when_the_head_cannot_be_re_read(tmp_path: Path) -> None:
    api = _ci_api(vf.SHA)
    api.json_map[MR_PATH] = {"__error__": 500}
    assert verify_cli.run(_args(tmp_path), api=api) == 10
    record = _record(tmp_path)
    assert record.decision == "ESCALATE" and "could not be re-read" in record.reasons[-1]


def test_the_ci_job_never_reads_gitlab_for_a_bundle_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An offline replay has no branch to re-read: the bundle decides alone, as before."""
    from gate.gitlab_api import GitLabApi
    bundle, _ = verify_collect.collect_bundle(_ci_api(vf.SHA), vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE,
                                              vf.VERIFY_JOB)
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise GitLabError("no API in a replay")
    monkeypatch.setattr(GitLabApi, "from_env", classmethod(refuse))
    assert verify_cli.run(_args(tmp_path, bundle=path)) == 0
    assert _record(tmp_path).hard_rules_fired == ()
