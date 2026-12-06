"""Command-line interface for running Turnike gate decisions."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Sequence

from gate.client import TurnikeClient
from gate.context_text import context_sha256
from gate.ground import ground_record
from gate.policy import evaluate, load_policy
from gate.policy_lint import add_arguments as add_lint_arguments, lint
from gate.render_note import render_mr_note
from gate import approve_cli, verify_cli
from gate.schema import DecisionRecord, DecisionType, GateContext, PolicyFile
from gate.windowed import scan_decide

EXIT_CODES: dict[DecisionType, int] = {"ALLOW": 0, "ESCALATE": 10, "BLOCK": 20}
EXIT_UNAVAILABLE = 30
GROUND_TIMEOUT_S = 60.0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gate", description="Turnike calibrated decision gate CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    decide_p = sub.add_parser("decide", help="Evaluate a GateContext against the policy and model")
    decide_p.add_argument("--context", required=True, help="Path to input GateContext JSON file")
    decide_p.add_argument("--policy", required=True, help="Path to turnike-policy.yml")
    decide_p.add_argument("--stage", choices=("entry", "exit"), required=True)
    decide_p.add_argument("--endpoint", required=True, help="Turnike inference server base URL")
    decide_p.add_argument("--api-key", default=None, help="API key (defaults to TURNIKE_API_KEY env var)")
    decide_p.add_argument("--out", required=True, help="Output path or directory for the DecisionRecord JSON")
    decide_p.add_argument("--note", default=None, help="Optional output path for the Markdown MR note")
    decide_p.add_argument("--provenance", default=None,
                          help="Evidence provenance JSON (default: <context stem>.provenance.json when present)")
    decide_p.add_argument("--no-ground", action="store_true",
                          help="Skip grounded receipts (also TURNIKE_GROUND=0); the decision is the same either way")
    verify_p = sub.add_parser("verify", help="Post-execution stage: the executor's commit vs the approved plan")
    verify_cli.add_arguments(verify_p)
    approve_p = sub.add_parser("approve", help="Manual turnike-approve job: record who approved an exit ESCALATE")
    approve_cli.add_arguments(approve_p)
    lint_p = sub.add_parser("policy-lint", help="Validate the policy and show each rule's receipt text source")
    add_lint_arguments(lint_p)
    return parser


def _query_server(
    client: TurnikeClient,
    context: GateContext,
    stage: str,
) -> tuple[dict[str, dict[str, float]], dict[str, object]]:
    """Query the inference server once per scan window (gate/windowed.py).

    Connection failures are fail-closed, not exceptions: any window that cannot be asked makes the
    whole decision `gate_available=false`.
    """
    return scan_decide(context, stage, lambda text, questions: client.decide(text=text, questions=questions))


def _compact_stamp(timestamp: str) -> str:
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        parsed = datetime.now(timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _output_path(out: Path, stage: str, mr_iid: int, timestamp: str) -> Path:
    """When --out is a directory, name the record <stage>-<mr_iid>-<timestamp>.json."""
    if out.is_dir():
        return out / f"{stage}-{mr_iid}-{_compact_stamp(timestamp)}.json"
    return out


def _write_record(path: Path, record: DecisionRecord, note: str | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if not note:
        return
    note_path = Path(note)
    note_path.parent.mkdir(parents=True, exist_ok=True)
    note_path.write_text(render_mr_note(record) + "\n", encoding="utf-8")


def _load_context(path: str) -> GateContext:
    return GateContext.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _failure_record(
    args: argparse.Namespace,
    context: GateContext | None,
    policy: PolicyFile | None,
) -> DecisionRecord:
    now = datetime.now(timezone.utc).isoformat()
    digest = context_sha256(context) if context is not None else hashlib.sha256(b"").hexdigest()
    return DecisionRecord(
        stage=args.stage,
        mr_iid=context.mr_iid if context is not None else 0,
        timestamp=now,
        model="unavailable",
        latency_ms=0.0,
        energy_j=None,
        input_sha256=digest,
        autonomy=policy.autonomy if policy is not None else "supervised",
        blast_radius="medium",
        questions={},
        hard_rules_fired=(),
        model_rules_fired=(),
        decision="ESCALATE",
        reasons=("gate_error",),
        gate_available=False,
        policy_version=policy.version if policy is not None else 1,
    )


def _write_failure(
    args: argparse.Namespace | None,
    context: GateContext | None,
    policy: PolicyFile | None,
) -> None:
    if args is None or not getattr(args, "out", None) or not getattr(args, "stage", None):
        return
    record = _failure_record(args, context, policy)
    _write_record(_output_path(Path(args.out), record.stage, record.mr_iid, record.timestamp), record, args.note)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the gate CLI. Errors fail closed with exit 30 and no traceback on stdout."""
    args: argparse.Namespace | None = None
    context: GateContext | None = None
    policy: PolicyFile | None = None
    try:
        args = _build_parser().parse_args(list(argv) if argv is not None else None)
        if args.command == "policy-lint":
            return lint(args.policy, args.strict)
        if args.command == "verify":
            return verify_cli.run(args)
        if args.command == "approve":
            return approve_cli.run(args)
        context = _load_context(args.context)
        policy = load_policy(args.policy)
        return _decide_loaded(args, context, policy)
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        return EXIT_UNAVAILABLE
    except Exception:
        try:
            _write_failure(args, context, policy)
        except Exception:
            pass
        print("gate: fail closed", file=sys.stderr)
        return EXIT_UNAVAILABLE


def _load_provenance(args: argparse.Namespace) -> dict | None:
    """The collector's provenance JSON, or None (grounding then names fields without their source)."""
    ctx = Path(args.context)
    path = Path(args.provenance) if args.provenance else ctx.with_name(ctx.stem + ".provenance.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _ground(args: argparse.Namespace, api_key: str, context: GateContext, record: DecisionRecord,
            policy: PolicyFile) -> DecisionRecord:
    """Attach grounded receipts (gate/ground.py) to a non-ALLOW record. Never changes the decision."""
    if args.no_ground or os.environ.get("TURNIKE_GROUND", "1").strip() == "0":
        return record
    client = TurnikeClient(endpoint=args.endpoint, api_key=api_key, retries=0)
    scorer = lambda items: client.score_batch(items, timeout=GROUND_TIMEOUT_S)  # noqa: E731
    return ground_record(context, record, policy, args.stage, scorer, _load_provenance(args))


def _decide_loaded(args: argparse.Namespace, context: GateContext, policy: PolicyFile) -> int:
    api_key = args.api_key if args.api_key is not None else os.environ.get("TURNIKE_API_KEY", "")
    client = TurnikeClient(endpoint=args.endpoint, api_key=api_key)
    probs, model_meta = _query_server(client, context, args.stage)
    record = evaluate(context, probs, policy, stage=args.stage, model_meta=model_meta)
    path = _output_path(Path(args.out), record.stage, record.mr_iid, record.timestamp)
    # The decision is on disk before grounding starts (security review L5): a crash or a killed job
    # during grounding still leaves the record and note; the grounded record then replaces them.
    _write_record(path, record, args.note)
    if record.decision == "ALLOW":
        return _exit_code(record)
    try:
        grounded = _ground(args, api_key, context, record, policy)
    except Exception:  # noqa: BLE001 - grounding never changes or breaks a decision
        print("gate: grounding skipped (error)", file=sys.stderr)
        grounded = record
    if grounded is not record:
        _write_record(path, grounded, args.note)
    return _exit_code(grounded)


def _exit_code(record: DecisionRecord) -> int:
    if not record.gate_available:
        return EXIT_UNAVAILABLE
    return EXIT_CODES[record.decision]
