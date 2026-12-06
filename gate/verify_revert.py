"""What a post-execution BLOCK does to the executor's commits (`verify.on_block` in the policy).

    python -m gate.verify_revert decisions/verify-10-123.json --policy turnike/policy.target.yml \
        --project $CI_PROJECT_ID --mr $CI_MERGE_REQUEST_IID

* `report` (default): nothing; the receipt the CI job posts is the only action.
* `revert`: revert the executor's commits on the MR source branch through the GitLab API
  (`POST /projects/:id/repository/commits/:sha/revert` with `branch`), the whole chain the record judged
  (`verify.commits`, gate/verify_collect.py `executor_chain`), newest first, stopping at the first failure.
  Guards: the record is an available stage-"verify" BLOCK for this MR whose chain ends at the judged commit on a
  known branch; the branch head still descends from that commit (a rewritten branch is reported, never
  reverted). Commits pushed after the executor's last one are left untouched and named in the log: the API
  reverts by sha, so the executor's commits are undone under them (2026-10-20, external audit; before, only a
  single executor commit that was still the head was reverted). Only the MR source branch is ever written to,
  and only the executor's own commits are reverted.

Always exits 0 and never changes the gate's decision; the outcome goes to stdout for the job log.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import quote

from gate.gitlab_api import GitLabApi, GitLabError, project_path
from gate.policy import load_policy
from gate.schema import DecisionRecord

LATER_MAX = 10  # how far the branch head may sit above the executor's last commit and still be walked and named


def plan_action(record: DecisionRecord, on_block: str, mr_iid: int) -> tuple[str, str]:
    """("none" | "report" | "revert", why) from the record and the policy, before any API call."""
    if record.stage != "verify" or record.mr_iid != mr_iid or not record.gate_available:
        return "none", "not an available verify record for this MR"
    if record.decision != "BLOCK":
        return "none", f"verify decision {record.decision}, nothing to undo"
    if on_block != "revert":
        return "report", "verify.on_block is report: the commit stays, the receipt says why"
    info = record.verify
    if info is None or not info.commits or not info.source_branch or info.commits[-1] != info.commit:
        return "report", "no executor commit chain ending at the judged commit on a known branch: revert it by hand"
    return "revert", f"reverting {len(info.commits)} executor commit(s) on {info.source_branch}, newest first"


def _short_error(exc: GitLabError) -> str:
    return str(exc).rsplit(": ", 1)[-1][:80]


def _shas(commits: Sequence[str]) -> str:
    return ", ".join(sha[:8] for sha in commits)


def later_commits(api: Any, proj: str, head: str, last: str) -> tuple[str, ...] | None:
    """The commits on the branch above the executor's last commit `last`, newest first (empty when `last` is the
    head); None when `last` is not among the first parents of `head` within LATER_MAX steps or that cannot be
    read: the branch was rewritten or is unknown, and nothing is reverted."""
    later: tuple[str, ...] = ()
    current = head
    for _ in range(LATER_MAX + 1):
        if current == last:
            return later
        try:
            commit = api.get_json(f"projects/{proj}/repository/commits/{current}")
        except GitLabError:
            return None
        later = (*later, current)
        parents = commit.get("parent_ids") or []
        if not parents:
            return None
        current = str(parents[0])
    return None


def _revert_one(api: Any, proj: str, sha: str, branch: str) -> tuple[str, str | None]:
    """(the revert commit's sha, None) or ("", why) when the API refused."""
    try:
        done = api.post_json(f"projects/{proj}/repository/commits/{sha}/revert", {"branch": branch})
    except GitLabError as exc:
        return "", _short_error(exc)
    return str((done or {}).get("id") or ""), None


def revert_chain(api: Any, project: str, record: DecisionRecord) -> tuple[str, ...]:
    """Revert the record's executor commits on its source branch, newest first; one log line per step.

    Stops at the first failed revert and names the commits that are still on the branch."""
    info = record.verify
    if info is None:
        return ("turnike: not reverted, the record has no verify block",)
    proj, branch = project_path(project), info.source_branch
    ref = api.get_json(f"projects/{proj}/repository/branches/{quote(branch, safe='')}")
    head = str((ref.get("commit") or {}).get("id") or "")
    later = later_commits(api, proj, head, info.commit)
    if later is None:
        return (f"turnike: not reverted, {branch} head {head[:8] or 'unknown'} does not descend from the executor "
                f"commit {info.commit[:8]} within {LATER_MAX} commits; revert by hand",)
    lines: tuple[str, ...] = ()
    if later:
        lines = (f"turnike: {branch} moved past {info.commit[:8]}; {len(later)} later commit(s) left untouched: "
                 f"{_shas(later)}",)
    chain = tuple(reversed(info.commits))
    for n, sha in enumerate(chain):
        revert_sha, why = _revert_one(api, proj, sha, branch)
        if why is not None:
            left = chain[n:]
            return (*lines, f"turnike: revert of {sha[:8]} on {branch} failed ({why}); still on the branch: "
                            f"{_shas(left)}; reverted before that: {_shas(chain[:n]) or 'none'}")
        lines = (*lines, f"turnike: reverted {sha[:8]} on {branch} with {revert_sha[:8]}")
    return lines


def main(argv: Sequence[str] | None = None, api: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="gate.verify_revert", description=__doc__.splitlines()[0])
    parser.add_argument("record", help="the verify DecisionRecord")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--mr", type=int, required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        record = DecisionRecord.model_validate(json.loads(Path(args.record).read_text(encoding="utf-8")))
        action, why = plan_action(record, load_policy(args.policy).verify.on_block, args.mr)
        print(f"turnike: verify on_block -> {action} ({why})")
        if action == "revert":
            print("\n".join(revert_chain(api or GitLabApi.from_env(), args.project, record)))
    except Exception as exc:  # noqa: BLE001 - this step never fails the job or changes the decision
        print(f"turnike: verify revert step failed ({type(exc).__name__}: {str(exc)[:160]})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
