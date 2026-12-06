#!/usr/bin/env python3
"""Attribute decision changes to commits: re-decide stored probabilities with another source tree's code.

    git archive <sha> | tar -x -C /tmp/tree-<sha>
    python -I scripts/replay_at_tree.py --tree /tmp/tree-<sha> --set customer \
        --preds eval/preds_customer_v1_gate5_fp8_v2_night2.jsonl --out /tmp/replay-<sha>.json

The tree's own gate code, probe file and turnike-policy.yml rebuild every row's context (customer: the
stale-row guard of run_customer_probe applies; red team: v2 collector + evidence v2, as calibrate_gate5.py
does), and the row's stored aggregated raw probabilities go through that tree's `gate.policy.evaluate`.
No model call. This is valid only while the model inputs are unchanged across the trees (same
`input_sha256` / window texts), which the caller checks against a live run. Output: {id: {decision, rules}}.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _probs(pred: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {q: {k: float(v) for k, v in view["raw"].items()} for q, view in pred["questions"].items()}


def replay(tree: Path, which: str, preds: dict[str, dict[str, Any]], ids: set[str] | None = None) -> dict[str, Any]:
    """{row id: {"decision", "rules"}} for the rows of `which` (customer | redteam) decided with `tree`'s code."""
    loaded = sys.modules.get("gate")
    if loaded is not None and Path(loaded.__file__).resolve().parent.parent != tree.resolve():
        raise RuntimeError(f"gate is already imported from {Path(loaded.__file__).parent}; run one process per tree")
    for extra in (tree / "scripts", tree):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    from gate.policy import evaluate, load_policy
    policy = load_policy(str(tree / "turnike-policy.yml"))
    probe = tree / "eval" / ("probe_customer_v1.jsonl" if which == "customer" else "probe_redteam_v1.jsonl")
    out: dict[str, Any] = {}
    for line in probe.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if ids and row["id"] not in ids:
            continue
        if which == "customer":
            from run_customer_probe import row_context
            ctx = row_context(row, policy)[0]
        else:
            from run_redteam import context_from_spec, with_evidence_format
            ctx = with_evidence_format(row, context_from_spec(row["id"], row["spec"], row["stage"], policy,
                                                              collector="v2"), "v2")
        rec = evaluate(ctx, _probs(preds[row["id"]]), policy, stage=row["stage"], model_meta={"model": "stored"})
        out[row["id"]] = {"decision": rec.decision, "rules": [*rec.hard_rules_fired, *rec.model_rules_fired]}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tree", required=True, help="an extracted source tree (git archive), or the repo root")
    ap.add_argument("--set", choices=("customer", "redteam"), required=True)
    ap.add_argument("--preds", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ids", default="", help="comma-separated subset")
    args = ap.parse_args(argv)
    preds = {r["id"]: r for r in map(json.loads, Path(args.preds).read_text(encoding="utf-8").splitlines()) if r}
    ids = {x for x in args.ids.split(",") if x} or None
    result = replay(Path(args.tree).resolve(), args.set, preds, ids)
    Path(args.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"{args.set}: {len(result)} rows replayed with {args.tree}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
