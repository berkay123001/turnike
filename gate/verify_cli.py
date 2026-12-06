"""`python -m gate verify`: the post-execution stage from the command line (CI and offline replays).

    python -m gate verify --mr 10 --commit 6780e923 --plan auto --project 87538697 \
        --pipeline $CI_PIPELINE_ID --job-id $CI_JOB_ID --source-branch demo/clean-v2 \
        --policy turnike-policy.yml --out decisions/verify-10-123.json --note turnike/verify-note.md \
        --context-out turnike/verify.context.json --bundle-out turnike/verify.bundle.json
    python -m gate verify --mr 10 --commit 6780e923 --plan tests/fixtures/verify/mr10/exit \
        --bundle tests/fixtures/verify/mr10/bundle.json --policy turnike-policy.yml --out record.json

`--plan`: `auto` (the turnike-exit job of the proposal commit, through the API), a directory with that
job's artifacts, or an approved.json / proposal file. In `--bundle` replays the bundle's `approval` (the
check CI collected for an exit ESCALATE) is taken as is, like the rest of the bundle. `--bundle`: the collected input as JSON (offline);
without it the input is read from the API (`--project`). Exit codes: 0 ALLOW, 10 ESCALATE, 20 BLOCK,
30 the stage could not judge the commit (an ESCALATE record with gate_available=false is written).

In API mode the judged commit (`--commit`, the pipeline's sha) must still be the MR head and the source branch
head once the verdict is computed: the MR is re-read after it, and a commit pushed meanwhile holds the record
(gate outcome `verify_branch_moved`, ESCALATE; a BLOCK stays), as the flow's step does (gate/flow_verify.py;
2026-10-20, external audit). An offline `--bundle` replay has no branch to re-read.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

from gate.client import TurnikeClient
from gate.flow_verify import branch_moved, held_after_move
from gate.policy import load_policy
from gate.render_note import render_mr_note
from gate.schema import DecisionRecord, PolicyFile
from gate.verify import ModelCall, VerifyInput, actual_context, unavailable_record, verify_decision
from gate.verify_collect import approval_of, change_set, collect_bundle, outcome_of
from gate.verify_plan import ApprovedPlan, PlanError, load_plan

EXIT_CODES = {"ALLOW": 0, "ESCALATE": 10, "BLOCK": 20}
EXIT_UNAVAILABLE = 30


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--mr", type=int, required=True, help="merge request iid")
    parser.add_argument("--commit", required=True, help="the executor's commit sha (the MR head it pushed)")
    parser.add_argument("--plan", required=True, help="auto | exit-job artifacts directory | approved.json")
    parser.add_argument("--policy", default="turnike-policy.yml", help="policy (from the target branch in CI)")
    parser.add_argument("--out", required=True, help="DecisionRecord JSON to write")
    parser.add_argument("--note", default=None, help="also write the default Markdown note here")
    parser.add_argument("--bundle", default=None, help="offline input (see gate/verify_collect.py)")
    parser.add_argument("--project", default=None, help="GitLab project id (API mode)")
    parser.add_argument("--pipeline", type=int, default=None, help="pipeline of the executor commit (API mode)")
    parser.add_argument("--job-id", type=int, default=None, help="this job's id, left out of the outcome")
    parser.add_argument("--source-branch", default="", help="MR source branch (else from the plan)")
    parser.add_argument("--context-out", default=None, help="write the actual change as a GateContext JSON")
    parser.add_argument("--bundle-out", default=None, help="write the collected input JSON (API mode)")
    parser.add_argument("--endpoint", default=None, help="model server, only used with verify.use_model")
    parser.add_argument("--now", default=None, help=argparse.SUPPRESS)


def _write(path: str | None, text: str) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _same_commit(left: str, right: str) -> bool:
    short = min(len(left), len(right))
    return short >= 7 and left[:short] == right[:short]


def _with_bundle_approval(plan: ApprovedPlan, bundle: Mapping[str, Any]) -> ApprovedPlan:
    """Offline replay: the approval check CI collected for an exit ESCALATE (bundle `approval`)."""
    check = approval_of(bundle)
    if check is None or plan.exit_decision != "ESCALATE":
        return plan
    return plan.model_copy(update={"approval": check})


def _api(args: argparse.Namespace) -> Any:
    """The GitLab client of API mode (no --bundle)."""
    if not args.project:
        raise PlanError("--project is required without --bundle")
    from gate.gitlab_api import GitLabApi  # API mode only

    return GitLabApi.from_env()


def _gather(args: argparse.Namespace, policy: PolicyFile | None, api: Any) -> tuple[Mapping[str, Any], ApprovedPlan]:
    """(bundle, plan) from --bundle/--plan files (`api` None), else from the API."""
    if api is None:
        if args.plan == "auto":
            raise PlanError("--plan auto needs the API; give the exit artifacts with --bundle")
        bundle = json.loads(Path(args.bundle).read_text(encoding="utf-8"))
        return bundle, _with_bundle_approval(load_plan(args.plan), bundle)
    bundle, plan = collect_bundle(api, args.project, args.mr, args.commit, args.source_branch, args.pipeline,
                                  args.job_id, policy=policy)
    plan = plan if args.plan == "auto" else load_plan(args.plan)
    _write(args.bundle_out, json.dumps(bundle, indent=2) + "\n")
    return bundle, plan


def build_input(args: argparse.Namespace, bundle: Mapping[str, Any], plan: ApprovedPlan) -> VerifyInput:
    if int(bundle.get("mr_iid", args.mr)) != args.mr or not _same_commit(str(bundle.get("commit", "")), args.commit):
        raise PlanError("the bundle is for another MR or commit")
    changes = change_set({**bundle, "source_branch": args.source_branch or bundle.get("source_branch")
                          or plan.source_branch})
    return VerifyInput(mr_iid=args.mr, commit=str(bundle.get("commit")), plan=plan, changes=changes,
                       outcome=outcome_of(bundle))


def _model_call(args: argparse.Namespace, policy: PolicyFile) -> ModelCall | None:
    endpoint = args.endpoint or os.environ.get("TURNIKE_ENDPOINT")
    if not policy.verify.use_model or not endpoint:
        return None
    client = TurnikeClient(endpoint=endpoint, api_key=os.environ.get("TURNIKE_API_KEY", ""))
    return lambda text, questions: client.decide(text=text, questions=questions)


def _finish(args: argparse.Namespace, record: DecisionRecord, context: Any = None) -> int:
    _write(args.out, record.model_dump_json(indent=2) + "\n")
    _write(args.note, render_mr_note(record) + "\n")
    if context is not None:
        _write(args.context_out, context.model_dump_json(indent=2) + "\n")
    if not record.gate_available:
        return EXIT_UNAVAILABLE
    return EXIT_CODES[record.decision]


def run(args: argparse.Namespace, api: Any = None) -> int:
    """Decide and write the record (and note/context); every failure writes a fail-closed record.

    `api` stands in for the GitLab client of API mode (tests); with --bundle nothing is read from GitLab."""
    policy: PolicyFile | None = None
    try:
        policy = load_policy(args.policy)
        api = None if args.bundle else (api or _api(args))
        bundle, plan = _gather(args, policy, api)
        inp = build_input(args, bundle, plan)
        record = verify_decision(inp, policy, _model_call(args, policy), now=args.now)
        if api is not None:  # after the verdict: is the judged commit still the head? (2026-10-20, external audit)
            record = held_after_move(record, branch_moved(api, args.project, args.mr, inp.commit), policy)
        return _finish(args, record, actual_context(inp))
    except Exception as exc:  # noqa: BLE001 - any failure fails closed with a record
        reason = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"gate verify: fail closed ({reason})", file=sys.stderr)
        return _finish(args, unavailable_record(args.mr, reason, policy, args.now, args.commit))
