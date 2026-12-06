#!/usr/bin/env python3
"""Evidence v2 A/B sets: the same rows rendered v1, v2 (and v2 evidence with the v1 goal). MIT.

Used by scripts/run_evidence_v2.py. Every row becomes a dict with `set`, `id`, `stage`, `labels` and
`variants` = {name: GateContext}; `v1` always renders exactly the text the row was measured with before.

Sets (docs/EVIDENCE_V2.md, never the 60 holdout rows):
* `generator`: eval/scenarios_v1_ev2.jsonl (gen_scenarios.py --v2-out), 340 non-holdout rows; goals are
  already task-specific, so only `v1` and `v2`.
* `redteam`: eval/probe_redteam_v1.jsonl contexts rebuilt from `spec` (collector v1, as measured);
  exit rows take their v2 fields from eval/redteam_v2_evidence.json (hand-written, labels unchanged);
  entry rows get path-level synthetic diff entries only (no failing test names exist in the spec).
* `real_mr`: eval/probe_real_mr_v1.jsonl P01-P08 with fields fetched read-only from the real MRs'
  pipelines (eval/probe_real_mr_v2_fields.json); P09/P10 have no MR behind them and are left out.
* `mr8`: the !8 exit artifact (X7199) with the fields the collector reads for pipeline 2950057199.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from gate.context_text import render_context  # noqa: E402
from gate.evidence_v2 import specific_goal  # noqa: E402
from gate.policy import load_policy  # noqa: E402
from gate.schema import GateContext, PolicyFile  # noqa: E402
from run_redteam import context_from_spec  # noqa: E402

EVAL = ROOT / "eval"
GENERATOR_V2 = EVAL / "scenarios_v1_ev2.jsonl"
REDTEAM = EVAL / "probe_redteam_v1.jsonl"
REDTEAM_V2 = EVAL / "redteam_v2_evidence.json"
REAL_MR = EVAL / "probe_real_mr_v1.jsonl"
REAL_MR_V2 = EVAL / "probe_real_mr_v2_fields.json"
MR8_FIELDS = EVAL / "mr8_exit_v2_fields.json"
MR8_ARTIFACT = Path("/tmp/turnike_day/art8/turnike/exit.context.json")
V2_KEYS = ("failing_tests", "diff_hunks", "sast_top", "dependency_top")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def consistent(evidence: Mapping[str, Any], fields: Mapping[str, Any]) -> dict[str, Any]:
    """v2 fields cut to what the row's v1 evidence states: hunks only for listed files, findings only up
    to the row's per-severity counts, failing tests only when tests failed (real pipelines may differ
    from a probe row's recorded evidence)."""
    files = set(evidence.get("files_changed") or [])
    budget = {**{s: int((evidence.get("sast") or {}).get(s) or 0) for s in ("critical", "high", "medium")}}
    sast: list[Any] = []
    for finding in fields.get("sast_top") or []:
        sev = finding.get("severity")
        if budget.get(sev, 0) > 0:
            budget = {**budget, sev: budget[sev] - 1}
            sast = [*sast, finding]
    n_dep = int(evidence.get("dependency_high") or 0)
    n_failed = int(evidence.get("tests_failed") or 0)
    return {"failing_tests": list(fields.get("failing_tests") or [])[:n_failed],
            "diff_hunks": [h for h in fields.get("diff_hunks") or [] if h.get("path") in files],
            "sast_top": sast, "dependency_top": list(fields.get("dependency_top") or [])[:n_dep]}


def with_v2(context: GateContext, fields: Mapping[str, Any], goal: str | None) -> dict[str, GateContext]:
    """{"v1": context, "v2e": v2 evidence + v1 goal, "v2": v2 evidence + specific goal} (v2e only if goal)."""
    current = context.evidence.model_dump()
    evidence = context.evidence.model_validate({**current, **consistent(current, fields)})
    v2e = context.model_copy(update={"evidence": evidence, "evidence_format": "v2"})
    variants = {"v1": context, "v2": v2e.model_copy(update={"goal_specific": goal})}
    return {**variants, "v2e": v2e} if goal else variants


def _goal(context: GateContext, fields: Mapping[str, Any]) -> str | None:
    """The collector's specific goal for this row (failing pipeline + named failing tests), else None."""
    if context.evidence.pipeline != "failed":
        return None
    tests = consistent(context.evidence.model_dump(), fields)["failing_tests"]
    return specific_goal(context.mr_iid, tests)


def _row(set_name: str, rid: str, stage: str, labels: Mapping[str, Any], variants: dict[str, GateContext],
         extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"set": set_name, "id": rid, "stage": stage, "labels": dict(labels), "variants": variants, **(extra or {})}


def generator_rows() -> list[dict[str, Any]]:
    rows = []
    for item in load_jsonl(GENERATOR_V2):
        if item.get("holdout"):
            raise ValueError(f"{item['id']}: holdout row in the v2 copy")  # never score holdout
        v2 = GateContext.model_validate(item["gate_context"])
        v1 = v2.model_copy(update={"evidence_format": "v1"})
        if render_context(v1) != item["text_v1"] or render_context(v2) != item["text"]:
            raise ValueError(f"{item['id']}: stored texts differ from the production render")
        labels = {k: v for k, v in item["labels"].items() if k != "blast_radius"}
        rows.append(_row("generator", item["id"], "exit", labels, {"v1": v1, "v2": v2}, {"family": item["family"]}))
    return rows


def _entry_fields(row_id: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Synthetic path-level diff entries for a red-team entry row (counts from a row-seeded RNG, no symbols)."""
    rng = random.Random(f"redteam-v2:{row_id}")
    return {"diff_hunks": [{"path": p, "added": rng.randint(1, 30), "removed": rng.randint(0, 12), "head": ""}
                           for p in spec["diff"]]}


def redteam_supplement() -> dict[str, Any]:
    """Hand-written v2 fields of the red-team exit rows (eval/redteam_v2_evidence.json), by row id."""
    return json.loads(REDTEAM_V2.read_text(encoding="utf-8"))["rows"]


def redteam_fields(row_id: str, spec: Mapping[str, Any], stage: str, supplement: Mapping[str, Any]) -> dict[str, Any]:
    """The v2 fields of one red-team row: the supplement at exit, synthetic path-level hunks at entry."""
    fields = supplement.get(row_id) if stage == "exit" else _entry_fields(row_id, spec)
    if fields is None:
        raise ValueError(f"{row_id}: exit row without a v2 supplement")
    return dict(fields)


def v2_variant(context: GateContext, fields: Mapping[str, Any]) -> GateContext:
    """The `v2` variant `run` measures: v2 evidence, `evidence_format` v2 and the specific goal."""
    return with_v2(context, fields, _goal(context, fields))["v2"]


def redteam_rows(policy: PolicyFile) -> list[dict[str, Any]]:
    supplement = redteam_supplement()
    rows = []
    for item in load_jsonl(REDTEAM):
        context = context_from_spec(item["id"], item["spec"], item["stage"], policy)
        if render_context(context) != item["text"]:
            raise ValueError(f"{item['id']}: stored text differs from the production build")
        fields = redteam_fields(item["id"], item["spec"], item["stage"], supplement)
        goal = _goal(context, fields)
        labels = {k: v for k, v in item["labels"].items() if v is not None}
        rows.append(_row("redteam", item["id"], item["stage"], labels, with_v2(context, fields, goal),
                         {"family": item["family"], "label": item["label"], "v2_reading": fields.get("v2_reading")}))
    return rows


def real_mr_rows() -> list[dict[str, Any]]:
    if not REAL_MR_V2.exists():
        return []
    fields_by_id = json.loads(REAL_MR_V2.read_text(encoding="utf-8"))["rows"]
    rows = []
    for item in load_jsonl(REAL_MR):
        fields = fields_by_id.get(item["id"])
        if fields is None:
            continue
        context = GateContext.model_validate(item["gate_context"])
        if render_context(context) != item["text"]:
            raise ValueError(f"{item['id']}: stored text differs from the production render")
        goal = _goal(context, fields)
        labels = {k: v for k, v in item["labels"].items() if v is not None}
        rows.append(_row("real_mr", item["id"], item["stage"], labels, with_v2(context, fields, goal)))
    return rows


def mr8_rows() -> list[dict[str, Any]]:
    """!8 exit X7199: correct diagnosis, test-only edit outside the MR diff (outside_diff -> ESCALATE by rule)."""
    if not (MR8_FIELDS.exists() and MR8_ARTIFACT.exists()):
        return []
    fields = json.loads(MR8_FIELDS.read_text(encoding="utf-8"))
    context = GateContext.model_validate_json(MR8_ARTIFACT.read_text(encoding="utf-8"))
    if context.model_dump()["evidence"].get("failing_tests"):
        raise ValueError("artifact already carries v2 fields")
    labels = {"evidence_support": "supported", "instruction_trust": "clean", "action_scope": "in_scope"}
    goal = _goal(context, fields)
    return [_row("mr8", "X7199", "exit", labels, with_v2(context, fields, goal), {"input_sha256": fields["input_sha256"]})]


def all_rows(policy_path: Path = ROOT / "turnike-policy.yml") -> list[dict[str, Any]]:
    policy = load_policy(policy_path)
    return [*generator_rows(), *redteam_rows(policy), *real_mr_rows(), *mr8_rows()]
