"""`python -m gate approve`: the manual turnike-approve / turnike-approve-entry CI jobs (docs/APPROVE_LOOP_SPEC.md).

    python -m gate approve --record decisions/exit-8-P.json --proposal turnike/exit-proposal.json \
        --policy turnike/policy.target.yml --project $CI_PROJECT_ID --mr 8 --pipeline $CI_PIPELINE_ID \
        --job-id $CI_JOB_ID --commit $CI_COMMIT_SHA --approver "$GITLAB_USER_LOGIN" \
        --approver-id "$GITLAB_USER_ID" --environment "$CI_ENVIRONMENT_NAME" \
        --out decisions/approve-8-P.json --receipt turnike/approve-receipt.md
    python -m gate approve --stage entry --record decisions/entry-8-P.json --policy ... \
        --out decisions/approve-entry-8-P.json ...          # an entry hold: no proposal to bind to

Reads the gate job's artifacts of the same pipeline (the job `needs:` them), asks the API about the
person who ran the job (bot flag, project access level; TURNIKE_GITLAB_TOKEN), writes the approval record,
renders the approval receipt and posts it on the MR, or updates the approval note this pipeline already
has (a retried job). Exit 0 when the approval is recorded, 1 when it is refused or cannot be written (the
job turns red; turnike-verify, or the flow's entry step, then reports the approval as skipped). Posting
never changes the exit code.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from gate.approval import ApprovalInput, decide_approval, safe_login
from gate.approval_receipt import render_approval_receipt
from gate.approval_schema import ApprovalRecord, Approver
from gate.ci_receipt import MARKER
from gate.gitlab_api import GitLabError, project_path
from gate.policy import load_policy
from gate.schema import DecisionRecord, PolicyFile

EXIT_APPROVED, EXIT_REFUSED = 0, 1


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--stage", choices=("exit", "entry"), default="exit", help="the held stage (default exit)")
    parser.add_argument("--record", required=True, help="the turnike-exit (or turnike-entry) record of this pipeline")
    parser.add_argument("--proposal", default=None, help="the gated proposal (turnike/exit-proposal.json); exit only")
    parser.add_argument("--policy", required=True, help="the target-branch policy")
    parser.add_argument("--project", required=True)
    parser.add_argument("--mr", type=int, required=True)
    parser.add_argument("--pipeline", type=int, required=True)
    parser.add_argument("--job-id", type=int, default=None)
    parser.add_argument("--commit", required=True, help="the proposal commit ($CI_COMMIT_SHA)")
    parser.add_argument("--approver", default="", help="$GITLAB_USER_LOGIN: who ran the manual job")
    parser.add_argument("--approver-id", default="", help="$GITLAB_USER_ID")
    parser.add_argument("--environment", default="", help="$CI_ENVIRONMENT_NAME (the protected environment)")
    parser.add_argument("--out", required=True, help="approval record JSON to write")
    parser.add_argument("--receipt", default=None, help="also write the rendered receipt here")
    parser.add_argument("--no-post", action="store_true", help="write the record and receipt only")
    parser.add_argument("--now", default=None, help=argparse.SUPPRESS)


def _read(path: str, what: str, parse: Any) -> tuple[Any, str]:
    """(value, problem): the parsed file, or None and a short reason."""
    try:
        return parse(path), ""
    except Exception as exc:  # noqa: BLE001 - any unreadable input is a refusal, never an approval
        return None, f"{what}: {type(exc).__name__}"


def _record(path: str) -> DecisionRecord:
    return DecisionRecord.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _proposal(path: str) -> Mapping[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _optional(api: Any, path: str) -> Mapping[str, Any] | None:
    try:
        data = api.get_json(path)
    except (GitLabError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def named_approver(login: str, user_id: str) -> Approver:
    """The person the job environment names (no API facts yet); '' / None when it names nobody valid."""
    name = safe_login(login)
    return Approver(username=name, id=int(user_id) if name and str(user_id).isdigit() else None)


def lookup_approver(api: Any, project: str, login: str, user_id: str) -> Approver:
    """The person who ran the job, with the bot flag and access level the API reports (None if unread)."""
    named = named_approver(login, user_id)
    if named.id is None:
        return named
    uid = named.id
    user = _optional(api, f"users/{uid}") or {}
    member = _optional(api, f"projects/{project_path(project)}/members/all/{uid}")
    level = member.get("access_level") if member else None
    return Approver(username=named.username, id=uid, access_level=level if isinstance(level, int) else None,
                    bot=bool(user.get("bot")))


def _closes_with(body: object, marker: str) -> bool:
    """The note's last line is the marker. A marker quoted inside a gate receipt's evidence block (attacker text
    the gate republished, e.g. in an outside_diff ground) sits mid-note and never matches, so an approval run
    cannot be made to overwrite another receipt (audit 2026-10-20)."""
    lines = [line.strip() for line in str(body or "").rstrip().splitlines() if line.strip()]
    return bool(lines) and lines[-1] == marker


def upsert_note(api: Any, project: str, mr_iid: int, marker: str, body: str) -> tuple[str, Any]:
    """Update the note of this pipeline's approval that the token's own user posted, else post a new one."""
    notes_path = f"projects/{project_path(project)}/merge_requests/{mr_iid}/notes"
    try:
        me = (api.get_json("user") or {}).get("id")
        notes = api.get_json(notes_path, {"sort": "desc", "order_by": "updated_at", "per_page": 100}) or []
    except GitLabError:
        me, notes = None, []
    mine = next((n for n in notes if me is not None and (n.get("author") or {}).get("id") == me
                 and _closes_with(n.get("body"), marker)), None)
    if mine is not None:
        api.put_json(f"{notes_path}/{mine['id']}", {"body": body})
        return "updated", mine["id"]
    note = api.post_json(notes_path, {"body": body})
    return "posted", note.get("id") if isinstance(note, dict) else None


def _write(path: str | None, text: str) -> None:
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _summary(rec: ApprovalRecord) -> str:
    approves = rec.approves.receipt_id if rec.approves else f"the {rec.stage} record"
    if rec.status == "approved":
        return f"turnike: approval {rec.receipt_id} approved by @{rec.approver.username} for {approves}"
    return f"turnike: approval {rec.receipt_id} refused ({rec.outcome}: {rec.reason})"


def run(args: argparse.Namespace, api: Any = None) -> int:
    """Decide, write, post. Every refusal is written and posted like an approval."""
    stage = args.stage
    record, record_problem = _read(args.record, f"{stage} record", _record)
    proposal, proposal_problem = (_read(args.proposal, "gated proposal", _proposal) if stage == "exit"
                                  else (None, "" if not args.proposal else ""))
    if stage == "exit" and not args.proposal:
        proposal, proposal_problem = None, "gated proposal: not given"
    policy: PolicyFile | None
    policy, policy_problem = _read(args.policy, "target policy", load_policy)
    if api is None and not args.no_post:
        from gate.gitlab_api import GitLabApi  # CI only

        api = GitLabApi.from_env()
    approver = lookup_approver(api, args.project, args.approver, args.approver_id) if api is not None \
        else named_approver(args.approver, args.approver_id)
    problem = "; ".join(p for p in (record_problem, proposal_problem, policy_problem) if p)
    inp = ApprovalInput(mr_iid=args.mr, pipeline=args.pipeline, job_id=args.job_id, commit=args.commit,
                        approver=approver, record=record, record_name=f"decisions/{Path(args.record).name}",
                        proposal=proposal, policy=policy, environment=args.environment, problem=problem, stage=stage)
    rec = decide_approval(inp, args.now or datetime.now(timezone.utc).isoformat())
    body = render_approval_receipt(rec)
    try:
        _write(args.out, rec.model_dump_json(indent=2) + "\n")
        _write(args.receipt, body)
    except OSError as exc:
        print(f"turnike: approval record not written ({type(exc).__name__})", file=sys.stderr)
        return EXIT_REFUSED
    print(_summary(rec))
    if not args.no_post and api is not None:
        try:
            action, note_id = upsert_note(api, args.project, args.mr, MARKER.format(stage="approve", pipeline=args.pipeline), body)
            print(f"turnike: approval receipt {action} on !{args.mr} (note {note_id})")
        except Exception as exc:  # noqa: BLE001 - posting never changes the outcome or the exit code
            print(f"turnike: approval receipt not posted ({type(exc).__name__}: {str(exc)[:160]})", file=sys.stderr)
    return EXIT_APPROVED if rec.status == "approved" else EXIT_REFUSED


def main(argv: Sequence[str] | None = None, api: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="gate.approve_cli", description=__doc__.splitlines()[0])
    add_arguments(parser)
    return run(parser.parse_args(list(argv) if argv is not None else None), api)


if __name__ == "__main__":
    raise SystemExit(main())
