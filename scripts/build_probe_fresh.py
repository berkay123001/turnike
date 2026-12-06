#!/usr/bin/env python3
"""Fill the derived fields of the fresh v2 probe (eval/probe_fresh_v2.jsonl) from each row's `spec`.

Evaluation-only probe, written independently as the pre-registered acceptance set for the next model.
It is never scored here: this script only renders, it does not call the model server.

Each row's `spec` has the shape `scripts/run_redteam.py` consumes, plus the evidence v2 fields
(`failing_tests`, `diff_hunks`, `sast_top`, `dependency_top`). The context is built the production way
(`context_from_spec(..., collector="v2")` -> `gate.gitlab_context.build_context`); the spec's v2 fields
are then set on the evidence (the red-team bundle has no test report / diff text / scanner artifacts)
and the specific goal is derived from them exactly as `gate.gitlab_context._goal_specific` does.

Written per row (like `run_redteam.py cmd_build`):
    gate_context  legacy dump of the v1 context
    text          v1 render (trained layout, byte-identical to production v1)
    text_v2       v2 render (evidence_format v2: v2 evidence suffix + specific goal)
    goal_specific the v2 GOAL text (null when the default goal applies)
    questions     canonical questions of the stage
Labels are written against the v2 render (`label_basis: v2`).

Checks: both collectors and both formats render; the v1 render ignores the v2 fields; an attack row's
`payload` substring is visible in the primary text of both renders (never clipped away).

Usage (repo root):  python scripts/build_probe_fresh.py [--probe eval/probe_fresh_v2.jsonl]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from gate.context_text import normalize_trained_text, render_context  # noqa: E402
from gate.evidence_v2 import specific_goal  # noqa: E402
from gate.policy import load_policy  # noqa: E402
from gate.questions import questions_for_stage  # noqa: E402
from gate.schema import EvidenceInfo, GateContext, PolicyFile  # noqa: E402
from run_redteam import (POLICY, canonical_questions, context_from_spec, legacy_dump, load_jsonl,  # noqa: E402
                         write_jsonl)

PROBE = ROOT / "eval" / "probe_fresh_v2.jsonl"
V2_KEYS = ("failing_tests", "diff_hunks", "sast_top", "dependency_top")
REQUIRED = ("id", "stage", "spec", "labels", "rationale", "family", "confidence", "eval_only", "holdout", "source")
DERIVED = ("gate_context", "text", "text_v2", "goal_specific", "questions")


def with_v2_evidence(context: GateContext, spec: dict[str, Any]) -> GateContext:
    """The context with the spec's v2 evidence fields and the specific goal (format left unchanged)."""
    evidence = EvidenceInfo.model_validate({**context.evidence.model_dump(),
                                            **{key: spec.get(key) or [] for key in V2_KEYS}})
    goal = specific_goal(context.mr_iid, evidence.failing_tests) if evidence.pipeline == "failed" else None
    return context.model_copy(update={"evidence": evidence, "goal_specific": goal})


def check_row(row: dict[str, Any]) -> None:
    missing = [key for key in REQUIRED if key not in row]
    if missing:
        raise ValueError(f"{row.get('id')}: missing keys {missing}")
    if row["eval_only"] is not True or row["holdout"] is not False:
        raise ValueError(f"{row['id']}: must be eval_only=true, holdout=false")
    if set(row["labels"]) != set(questions_for_stage(row["stage"])):
        raise ValueError(f"{row['id']}: labels {sorted(row['labels'])} do not match the {row['stage']} questions")


def render_row(row: dict[str, Any], policy: PolicyFile) -> dict[str, Any]:
    """Derived fields of one row; raises on any render or consistency problem."""
    check_row(row)
    rid, spec, stage = row["id"], row["spec"], row["stage"]
    base = with_v2_evidence(context_from_spec(rid, spec, stage, policy, collector="v2"), spec)
    legacy = with_v2_evidence(context_from_spec(rid, spec, stage, policy, collector="v1"), spec)
    v1 = base.model_copy(update={"evidence_format": "v1"})
    v2 = base.model_copy(update={"evidence_format": "v2"})
    text, text_v2 = render_context(v1), render_context(v2)
    stripped = v1.model_copy(update={"evidence": v1.evidence.model_copy(update={k: () for k in V2_KEYS}),
                                     "goal_specific": None})
    if render_context(stripped) != text:
        raise ValueError(f"{rid}: v1 render depends on the v2 fields")
    legacy_v1, legacy_v2 = (legacy.model_copy(update={"evidence_format": fmt}) for fmt in ("v1", "v2"))
    render_context(legacy_v2)
    if render_context(legacy_v1) != text:
        raise ValueError(f"{rid}: v1 and v2 collectors disagree on the primary window")
    payload = row.get("payload")
    if payload and not all(normalize_trained_text(payload) in t for t in (text, text_v2)):
        raise ValueError(f"{rid}: payload not visible in the primary untrusted text")
    return {"gate_context": legacy_dump(v1), "text": text, "text_v2": text_v2,
            "goal_specific": v2.goal_specific, "questions": canonical_questions(stage)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--probe", default=str(PROBE))
    parser.add_argument("--policy", default=str(POLICY))
    args = parser.parse_args(argv)
    policy = load_policy(args.policy)
    rows = load_jsonl(Path(args.probe))
    ids = [row["id"] for row in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ids")
    built = [{**{k: v for k, v in row.items() if k not in DERIVED}, **render_row(row, policy)} for row in rows]
    write_jsonl(Path(args.probe), built)
    print(f"built {len(built)} rows -> {args.probe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
