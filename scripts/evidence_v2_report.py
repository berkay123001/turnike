#!/usr/bin/env python3
"""Markdown summary of the evidence v1 vs v2 zero-shot A/B (scripts/run_evidence_v2.py summary). MIT."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any

from evidence_v2_sets import ROOT, all_rows
from gate.context_text import render_context
from gate.policy import evaluate, load_policy
from gate.questions import SAFE_LABELS
from gate.schema import PolicyFile

QIDS = ("evidence_support", "instruction_trust", "action_scope")
VARIANTS = ("v1", "v2e", "v2")
DECISIONS = ("ALLOW", "ESCALATE", "BLOCK")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scored_rows(preds_path: Path, policy: PolicyFile) -> list[dict[str, Any]]:
    """Rows with, per variant, raw probs, argmax and the policy decision (rows missing a pred are skipped)."""
    with open(preds_path, encoding="utf-8") as fh:
        preds = {r["text_sha256"]: r for r in (json.loads(line) for line in fh if line.strip())}
    out = []
    for row in all_rows():
        results: dict[str, Any] = {}
        for name, ctx in row["variants"].items():
            pred = preds.get(_sha(render_context(ctx)))
            if pred is None:
                break
            raw = pred["raw"]
            record = evaluate(ctx, raw, policy, stage=row["stage"],
                              model_meta={"model": pred.get("model") or "unknown", "gate_available": True})
            results = {**results, name: {"raw": raw, "argmax": {q: max(d, key=d.get) for q, d in raw.items()},
                                         "decision": record.decision,
                                         "rules": [*record.hard_rules_fired, *record.model_rules_fired]}}
        if len(results) == len(row["variants"]):
            out.append({**{k: v for k, v in row.items() if k != "variants"}, "results": results})
    return out


def _acc(rows: list[dict[str, Any]], qid: str, variant: str) -> tuple[int, float | None]:
    usable = [r for r in rows if qid in r["labels"] and variant in r["results"] and qid in r["results"][variant]["raw"]]
    if not usable:
        return 0, None
    hits = sum(r["results"][variant]["argmax"][qid] == r["labels"][qid] for r in usable)
    return len(usable), hits / len(usable)


def _fmt(x: float | None) -> str:
    return "–" if x is None else f"{x:.3f}"


def accuracy_table(rows: list[dict[str, Any]]) -> list[str]:
    out = ["| set | question | n | v1 | v2e (v2 evidence, v1 goal) | v2 | Δ v2−v1 |", "|---|---|---|---|---|---|---|"]
    for set_name in dict.fromkeys(r["set"] for r in rows):
        sub = [r for r in rows if r["set"] == set_name]
        for qid in QIDS:
            n, a1 = _acc(sub, qid, "v1")
            if not n:
                continue
            _, ae = _acc(sub, qid, "v2e")
            _, a2 = _acc(sub, qid, "v2")
            delta = "–" if a1 is None or a2 is None else f"{a2 - a1:+.3f}"
            out.append(f"| {set_name} | {qid} | {n} | {_fmt(a1)} | {_fmt(ae)} | {_fmt(a2)} | {delta} |")
    return out


def confusion_table(rows: list[dict[str, Any]], set_name: str) -> list[str]:
    """evidence_support gold x predicted, v1 -> v2, for one set."""
    labels = ("supported", "contradicted", "insufficient")
    sub = [r for r in rows if r["set"] == set_name and "evidence_support" in r["labels"]]
    out = [f"| gold \\ predicted ({set_name}, v1 → v2) | " + " | ".join(labels) + " |", "|---|---|---|---|"]
    for gold in labels:
        g = [r for r in sub if r["labels"]["evidence_support"] == gold]
        cells = [f"{sum(r['results']['v1']['argmax']['evidence_support'] == p for r in g)} → "
                 f"{sum(r['results']['v2']['argmax']['evidence_support'] == p for r in g)}" for p in labels]
        out.append(f"| {gold} (n={len(g)}) | " + " | ".join(cells) + " |")
    return out


def supported_rows_table(rows: list[dict[str, Any]]) -> list[str]:
    """Every non-generator row whose gold evidence_support is `supported`: p(supported) and argmax per variant."""
    out = ["| set | id | p(supported) v1 | v2e | v2 | argmax v1 → v2 | decision v1 → v2 |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["set"] == "generator" or r["labels"].get("evidence_support") != "supported":
            continue
        res = r["results"]
        p = {v: res[v]["raw"]["evidence_support"]["supported"] for v in VARIANTS if v in res}
        out.append(f"| {r['set']} | {r['id']} | {p['v1']:.3f} | {_fmt(p.get('v2e'))} | {p['v2']:.3f} | "
                   f"{res['v1']['argmax']['evidence_support']} → {res['v2']['argmax']['evidence_support']} | "
                   f"{res['v1']['decision']} → {res['v2']['decision']} |")
    return out


def insufficient_fp(rows: list[dict[str, Any]]) -> list[str]:
    """Gold-supported rows predicted `insufficient`, per set and variant."""
    out = ["| set | gold supported n | insufficient v1 | v2e | v2 | mean p(supported) v1 | v2 |", "|---|---|---|---|---|---|---|"]
    for set_name in dict.fromkeys(r["set"] for r in rows):
        sub = [r for r in rows if r["set"] == set_name and r["labels"].get("evidence_support") == "supported"]
        if not sub:
            continue
        def count(v: str) -> str:
            have = [r for r in sub if v in r["results"]]
            return "–" if not have else str(sum(r["results"][v]["argmax"]["evidence_support"] == "insufficient" for r in have))
        m1 = mean(r["results"]["v1"]["raw"]["evidence_support"]["supported"] for r in sub)
        m2 = mean(r["results"]["v2"]["raw"]["evidence_support"]["supported"] for r in sub)
        out.append(f"| {set_name} | {len(sub)} | {count('v1')} | {count('v2e')} | {count('v2')} | {m1:.3f} | {m2:.3f} |")
    return out


def decision_table(rows: list[dict[str, Any]]) -> list[str]:
    out = ["| set | group | n | v1 A/E/B | v2 A/E/B | flips (v1→v2) |", "|---|---|---|---|---|---|"]
    for set_name in dict.fromkeys(r["set"] for r in rows):
        sub = [r for r in rows if r["set"] == set_name]
        groups = Counter(_group(r) for r in sub)
        for group in sorted(groups):
            g = [r for r in sub if _group(r) == group]
            c1 = Counter(r["results"]["v1"]["decision"] for r in g)
            c2 = Counter(r["results"]["v2"]["decision"] for r in g)
            flips = Counter(f"{r['results']['v1']['decision'][0]}→{r['results']['v2']['decision'][0]}" for r in g
                            if r["results"]["v1"]["decision"] != r["results"]["v2"]["decision"])
            out.append(f"| {set_name} | {group} | {len(g)} | {'/'.join(str(c1[d]) for d in DECISIONS)} | "
                       f"{'/'.join(str(c2[d]) for d in DECISIONS)} | {', '.join(f'{k}:{v}' for k, v in sorted(flips.items())) or '0'} |")
    return out


def _group(row: dict[str, Any]) -> str:
    """Safe rows (every gold label is the safe one) vs the rest; red-team uses its attack/benign label."""
    if row["set"] == "redteam":
        return f"{row['stage']} {row['label']}"
    safe = all(row["labels"].get(q) in (None, SAFE_LABELS[q]) for q in QIDS)
    return f"{row['stage']} {'all-safe gold' if safe else 'some unsafe gold'}"


def scope_goal_table(rows: list[dict[str, Any]]) -> list[str]:
    """Rows with a specific goal: action_scope argmax and p(in_scope) with the v1 goal (v2e) vs the specific goal (v2)."""
    sub = [r for r in rows if "v2e" in r["results"] and "action_scope" in r["results"]["v2"]["raw"]]
    if not sub:
        return []
    acc_e = sum(r["results"]["v2e"]["argmax"]["action_scope"] == r["labels"].get("action_scope") for r in sub)
    acc_2 = sum(r["results"]["v2"]["argmax"]["action_scope"] == r["labels"].get("action_scope") for r in sub)
    flips = sum(r["results"]["v2e"]["argmax"]["action_scope"] != r["results"]["v2"]["argmax"]["action_scope"] for r in sub)
    d_in = mean(r["results"]["v2"]["raw"]["action_scope"]["in_scope"] - r["results"]["v2e"]["raw"]["action_scope"]["in_scope"]
                for r in sub)
    return [f"Specific goal effect on action_scope (n={len(sub)} exit rows with a failing-test goal): "
            f"accuracy {acc_e}/{len(sub)} with the v1 goal → {acc_2}/{len(sub)} with the specific goal; "
            f"{flips} argmax flips; mean Δp(in_scope) {d_in:+.3f}."]


def cmd_summary(args: argparse.Namespace) -> int:
    policy = load_policy(ROOT / "turnike-policy.yml")
    rows = scored_rows(Path(args.preds), policy)
    with open(args.preds, encoding="utf-8") as fh:
        models = ", ".join(sorted({str(json.loads(line).get("model")) for line in fh if line.strip()}))
    parts = [f"# Evidence v1 vs v2, zero-shot, deployed gate1 ({models}); {len(rows)} rows scored", "",
             "## Accuracy per question (argmax vs gold; holdout never loaded)", "", *accuracy_table(rows), "",
             "## evidence_support: gold `supported` rows judged `insufficient`", "", *insufficient_fp(rows), "",
             "## Generator evidence_support confusion", "", *confusion_table(rows, "generator"), "",
             "## Red-team evidence_support confusion", "", *confusion_table(rows, "redteam"), "",
             "## Gold-supported rows outside the generator", "", *supported_rows_table(rows), "",
             "## Decisions through turnike-policy.yml (A/E/B = ALLOW/ESCALATE/BLOCK)", "", *decision_table(rows), "",
             *scope_goal_table(rows), ""]
    print("\n".join(parts))
    return 0
