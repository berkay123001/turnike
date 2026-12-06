"""The approved plan the verify stage compares the executor's commit against.

The plan is the proposal the exit gate ALLOWed, never the copy on the MR branch (the executor could
have edited that file in its own commit). Sources, most trusted first:

* the `turnike-exit` job's artifacts (`turnike/exit-proposal.json`, the gated proposal;
  `decisions/exit-<iid>-<pipeline>.json`, the exit record; `turnike/exit.context.json`, the exit
  evidence), fetched by gate/verify_collect.py or given as a directory with that layout (or with the
  three files side by side);
* `turnike-flow/approved.json` / a proposal JSON (the caller vouches that it was approved).

The exit evidence adds the MR's original diff (`files_changed`), the failing tests before the change
and the scanner counts before the change; without it those checks fall back as documented in
docs/VERIFY_STAGE.md.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict

from gate.approval_schema import ApprovalCheck
from gate.proposal import Proposal
from gate.verify_diff import norm_path

APPROVED_EXTRA_KEYS = ("mr_source_branch",)
EXIT_PROPOSAL = Path("turnike") / "exit-proposal.json"
EXIT_CONTEXT = Path("turnike") / "exit.context.json"
EXIT_RECORD = re.compile(r"exit-\d+-\d+\.json")


class PlanError(ValueError):
    """No usable approved plan: the verify stage fails closed."""


class ApprovedPlan(BaseModel):
    """The gated proposal plus what the exit gate knew about the MR before the executor ran."""

    model_config = ConfigDict(frozen=True)

    proposal: Proposal
    source: str
    sha256: str
    source_branch: str = ""
    approved: bool = True
    exit_decision: str = ""
    exit_mr_iid: int | None = None
    files_changed: tuple[str, ...] | None = None
    failing_tests: tuple[str, ...] | None = None
    findings: dict[str, int] | None = None
    # The exit record was an ESCALATE: what the trusted re-check found about a person's approval of it
    # (gate/approval_check.py). Only `approved` makes the plan approved; skipped/void never do.
    approval: ApprovalCheck | None = None

    @property
    def person_approved(self) -> bool:
        """An exit ESCALATE that a person approved through turnike-approve (re-checked through the API)."""
        return self.exit_decision == "ESCALATE" and self.approval is not None and self.approval.status == "approved"

    @property
    def paths(self) -> tuple[str, ...]:
        """Every path the plan declares (normalised, ordered)."""
        return tuple(dict.fromkeys(norm_path(p) for a in self.proposal.actions for p in a.paths))

    def kinds_for(self, path: str) -> frozenset[str]:
        """The kinds of every action that declares `path`."""
        return frozenset(a.kind for a in self.proposal.actions if path in {norm_path(p) for p in a.paths})


def _sha256(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _proposal(raw: Mapping[str, Any]) -> tuple[Proposal, str]:
    """Validate the proposal part; `mr_source_branch` (approved.json) is split off."""
    if not isinstance(raw, Mapping):
        raise PlanError("plan is not a JSON object")
    body = {k: v for k, v in raw.items() if k not in APPROVED_EXTRA_KEYS}
    return Proposal.model_validate(body), str(raw.get("mr_source_branch") or "")


def findings_from_evidence(evidence: Mapping[str, Any]) -> dict[str, int]:
    """Scanner counts as the exit evidence rendered them (sast = critical + high + medium)."""
    sast = evidence.get("sast") or {}
    return {"sast": sum(int(sast.get(k) or 0) for k in ("critical", "high", "medium")),
            "secrets": int(evidence.get("secrets") or 0),
            "dependency_high": int(evidence.get("dependency_high") or 0)}


def _evidence_parts(context: Mapping[str, Any] | None) -> dict[str, Any]:
    evidence = (context or {}).get("evidence")
    if not isinstance(evidence, Mapping):
        return {}
    ids = tuple(str(t.get("id")) for t in evidence.get("failing_tests") or () if isinstance(t, Mapping) and t.get("id"))
    # Fewer ids than failed tests (v1 collector, or more failures than it stores): unknown, not "these".
    known = len(ids) >= int(evidence.get("tests_failed") or 0)
    return {
        "files_changed": tuple(norm_path(p) for p in evidence.get("files_changed") or ()),
        "failing_tests": ids if known else None,
        "findings": findings_from_evidence(evidence),
    }


def plan_from_artifacts(proposal: Mapping[str, Any], record: Mapping[str, Any] | None,
                        context: Mapping[str, Any] | None, source: str) -> ApprovedPlan:
    """Plan from the exit job's three artifacts; approved only for an available exit ALLOW record."""
    parsed, branch = _proposal(proposal)
    rec = record or {}
    approved = (record is not None and rec.get("stage") == "exit" and rec.get("decision") == "ALLOW"
                and rec.get("gate_available", True) is not False)
    iid = rec.get("mr_iid")
    return ApprovedPlan(proposal=parsed, source=source, sha256=_sha256(proposal), source_branch=branch,
                        approved=approved, exit_decision=str(rec.get("decision") or "missing"),
                        exit_mr_iid=int(iid) if isinstance(iid, int) else None, **_evidence_parts(context))


def plan_from_file(path: Path) -> ApprovedPlan:
    """approved.json or a bare proposal: the caller vouches that it is the approved plan."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed, branch = _proposal(raw)
    return ApprovedPlan(proposal=parsed, source=f"file {path.name}", sha256=_sha256(raw), source_branch=branch,
                        exit_decision="not checked")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _first(directory: Path, names: tuple[Path, ...]) -> Path:
    return next((directory / n for n in names if (directory / n).exists()), directory / names[0])


def plan_from_dir(directory: Path) -> ApprovedPlan:
    """A `turnike-exit` artifacts directory: turnike/exit-proposal.json + decisions/exit-<iid>-<pipeline>.json
    (+ turnike/exit.context.json), or the same three files side by side."""
    proposal = _read(_first(directory, (EXIT_PROPOSAL, Path(EXIT_PROPOSAL.name))))
    if proposal is None:
        raise PlanError(f"{directory.name}: no {EXIT_PROPOSAL}")
    records = [r for sub in (directory / "decisions", directory) if sub.is_dir()
               for r in sorted(sub.iterdir()) if EXIT_RECORD.fullmatch(r.name)]
    if len(records) != 1:
        raise PlanError(f"{directory.name}: expected one exit-<iid>-<pipeline>.json record, found {len(records)}")
    context = _read(_first(directory, (EXIT_CONTEXT, Path(EXIT_CONTEXT.name))))
    return plan_from_artifacts(proposal, _read(records[0]), context, f"exit artifacts {records[0].name}")


def load_plan(spec: str | Path) -> ApprovedPlan:
    """`--plan`: a directory of exit-job artifacts, or an approved.json / proposal file."""
    path = Path(spec)
    if path.is_dir():
        return plan_from_dir(path)
    if path.is_file():
        return plan_from_file(path)
    raise PlanError(f"plan {str(spec)[:80]!r} not found")
