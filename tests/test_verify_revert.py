"""`verify.on_block: revert` undoes the whole executor chain (external audit 2026-10-20).

Before, the job reverted only when the executor made exactly one commit that was still the branch head: two
executor commits, or a harmless commit appended before the revert, left the harmful change in place. Now the
chain is reverted newest first through the Commits API, stopping at the first failure; later commits are left
untouched and named. The guards stay: only the MR source branch, only the executor's commits, only on a BLOCK,
and a branch that no longer descends from the judged commit is reported, never reverted.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from gate.gitlab_api import GitLabError
from gate.schema import DecisionRecord
from gate.verify_revert import LATER_MAX, main as revert_main, plan_action, revert_chain
from tests import verify_fakes as vf

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
FIRST = "a" * 40  # the executor's first commit (older), SHA its second (the judged head)
LATER = "e" * 40  # a commit someone pushed after the executor
BRANCH_PATH = f"{vf.P}/repository/branches/demo%2Fclean-v2"
REVERT = f"{vf.P}/repository/commits/{{}}/revert"


def _record(commits: tuple[str, ...] = (vf.SHA,), **update: Any) -> DecisionRecord:
    base = DecisionRecord.model_validate({
        "stage": "verify", "mr_iid": vf.IID, "timestamp": vf.NOW, "model": "turnike-verify", "latency_ms": 1,
        "input_sha256": "0" * 64, "autonomy": "supervised", "blast_radius": "high", "questions": {},
        "hard_rules_fired": ["verify_outside_plan"], "model_rules_fired": [], "decision": "BLOCK", "reasons": ["x"],
        "verify": {"commit": commits[-1], "commits": list(commits), "source_branch": vf.BRANCH}})
    return base.model_copy(update=update)


def _api(head: str = vf.SHA, later: tuple[str, ...] = ()) -> Any:
    """The branch at `head`; `later` commits (newest first) sit above the executor's last commit SHA."""
    api = vf.mr10_api()
    api.json_map[BRANCH_PATH] = {"commit": {"id": head}}
    chain = [*later, vf.SHA]
    for sha, parent in zip(chain, chain[1:]):
        api.json_map[f"{vf.P}/repository/commits/{sha}"] = {"id": sha, "parent_ids": [parent]}
    return api


class RefusingPost:
    """Wrap a fake: the `nth` post fails with HTTP `status`; the others are delegated and recorded."""

    def __init__(self, inner: Any, nth: int, status: int = 400) -> None:
        self._inner, self._nth, self._status = inner, nth, status
        self.calls = 0

    def post_json(self, path: str, payload: Any) -> Any:
        self.calls += 1
        if self.calls == self._nth:
            raise GitLabError(f"POST {path}: HTTP {self._status}", self._status)
        return self._inner.post_json(path, payload)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _revert_policy(tmp_path: Path) -> Path:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    path = tmp_path / "policy.yml"
    path.write_text(yaml.safe_dump({**data, "verify": {**data["verify"], "on_block": "revert"}}, sort_keys=False),
                    encoding="utf-8")
    return path


def test_two_executor_commits_are_reverted_newest_first() -> None:
    api = _api()
    lines = revert_chain(api, vf.PROJECT, _record((FIRST, vf.SHA)))
    assert api.posts == [(REVERT.format(vf.SHA), {"branch": vf.BRANCH}), (REVERT.format(FIRST), {"branch": vf.BRANCH})]
    assert lines == (f"turnike: reverted {vf.SHA[:8]} on {vf.BRANCH} with 1",
                     f"turnike: reverted {FIRST[:8]} on {vf.BRANCH} with 2")


def test_a_later_foreign_commit_is_left_in_place_and_named() -> None:
    """A harmless commit on top no longer shields the executor's: the API reverts by sha."""
    api = _api(head=LATER, later=(LATER,))
    lines = revert_chain(api, vf.PROJECT, _record((FIRST, vf.SHA)))
    assert [p for p, _ in api.posts] == [REVERT.format(vf.SHA), REVERT.format(FIRST)]
    assert lines[0] == f"turnike: {vf.BRANCH} moved past {vf.SHA[:8]}; 1 later commit(s) left untouched: {LATER[:8]}"
    assert LATER[:8] not in "".join(lines[1:])  # never reverted


def test_an_api_failure_on_the_second_revert_keeps_the_first_and_says_so(tmp_path: Path, capsys: Any) -> None:
    api = RefusingPost(_api(), nth=2)
    path = tmp_path / "record.json"
    path.write_text(_record((FIRST, vf.SHA)).model_dump_json(), encoding="utf-8")
    code = revert_main([str(path), "--policy", str(_revert_policy(tmp_path)), "--project", vf.PROJECT,
                        "--mr", str(vf.IID)], api=api)
    assert code == 0  # the step never fails the job (today's convention)
    assert api.posts == [(REVERT.format(vf.SHA), {"branch": vf.BRANCH})]
    out = capsys.readouterr().out
    assert "on_block -> revert (reverting 2 executor commit(s)" in out
    assert f"turnike: reverted {vf.SHA[:8]} on {vf.BRANCH}" in out
    assert (f"turnike: revert of {FIRST[:8]} on {vf.BRANCH} failed (HTTP 400); still on the branch: {FIRST[:8]}; "
            f"reverted before that: {vf.SHA[:8]}") in out


def test_a_single_commit_at_the_head_is_reverted_exactly_once() -> None:
    api = _api()
    assert revert_chain(api, vf.PROJECT, _record()) == (f"turnike: reverted {vf.SHA[:8]} on {vf.BRANCH} with 1",)
    assert api.posts == [(REVERT.format(vf.SHA), {"branch": vf.BRANCH})]


def test_a_rewritten_branch_is_reported_never_reverted() -> None:
    """The head does not descend from the judged commit (force push): the executor's commits are gone anyway."""
    api = vf.mr10_api()
    api.json_map[BRANCH_PATH] = {"commit": {"id": LATER}}
    api.json_map[f"{vf.P}/repository/commits/{LATER}"] = {"id": LATER, "parent_ids": []}
    (line,) = revert_chain(api, vf.PROJECT, _record())
    assert line.startswith(f"turnike: not reverted, {vf.BRANCH} head {LATER[:8]} does not descend from") and api.posts == []


def test_a_head_too_far_above_the_chain_is_reported_never_reverted() -> None:
    walk = tuple(f"{n:040x}" for n in range(1, LATER_MAX + 2))  # LATER_MAX + 1 commits above SHA
    api = _api(head=walk[0], later=walk)
    (line,) = revert_chain(api, vf.PROJECT, _record())
    assert "not reverted" in line and f"within {LATER_MAX} commits" in line and api.posts == []


def test_an_unreadable_walk_is_reported_never_reverted() -> None:
    api = vf.mr10_api()
    api.json_map[BRANCH_PATH] = {"commit": {"id": LATER}}  # LATER itself is not readable (404)
    (line,) = revert_chain(api, vf.PROJECT, _record())
    assert "not reverted" in line and api.posts == []


def test_only_the_mr_source_branch_is_ever_written_to() -> None:
    api = _api(head=LATER, later=(LATER,))
    revert_chain(api, vf.PROJECT, _record((FIRST, vf.SHA)))
    assert {payload["branch"] for _, payload in api.posts} == {vf.BRANCH} and api.puts == []


def test_a_chain_not_ending_at_the_judged_commit_is_reported() -> None:
    """A record whose commit list does not end at the judged head is not this stage's record: by hand."""
    odd = _record((vf.SHA, FIRST)).model_copy(update={"verify": _record((vf.SHA, FIRST)).verify.model_copy(
        update={"commit": vf.SHA})})
    action, why = plan_action(odd, "revert", vf.IID)
    assert action == "report" and "ending at the judged commit" in why


def test_the_plan_names_the_chain_length() -> None:
    assert plan_action(_record((FIRST, vf.SHA)), "revert", vf.IID) == (
        "revert", f"reverting 2 executor commit(s) on {vf.BRANCH}, newest first")
    assert plan_action(_record(decision="ESCALATE"), "revert", vf.IID)[0] == "none"
    assert plan_action(_record(), "report", vf.IID)[0] == "report"
