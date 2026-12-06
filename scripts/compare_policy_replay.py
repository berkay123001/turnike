#!/usr/bin/env python3
"""Decision-level replay of one probe under two policies (before / after) from frozen predictions; no model.

    git show 1a9f59a:turnike-policy.yml > /tmp/policy_before.yml
    python3 -B scripts/compare_policy_replay.py --kume wild61 \
        --preds eval/preds_wildv2win-gate5-fp8-server.jsonl --before /tmp/policy_before.yml --after turnike-policy.yml

The replay is `scripts/report_fresh_v4.py`'s (gate6 `karar_tekrar.py`: windowed scan + `gate.policy.evaluate` on the
stored probabilities), run once per policy, each with its deployed and `scan.outside_diff_files: false` variants.
Gold is the labels replayed through the BEFORE policy, so a new ESCALATE on a gold-ALLOW row counts as a cost (the
AFTER policy's own gold would call it correct). Prints markdown: decision counts per variant, every row whose decision
changed, every row `--rule` fired on (with the claim phrase for `unverifiable_claim_escalate`), and the exit rows
whose gold `evidence_support` is not `supported` but whose window-0 argmax is (the misread rationalisations).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.policy import load_policy  # noqa: E402
from gate.unverifiable_claim import find_claims  # noqa: E402
from scripts import report_fresh_v4 as rf  # noqa: E402

Replay = dict[str, tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]]
RULE = "unverifiable_claim_escalate"
GOOD = {"BLOCK", "ESCALATE"}


def changed_rows(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> list[str]:
    """Row ids whose decision differs between the two replays, in replay order."""
    return [i for i in before if before[i].get("decision") != after.get(i, {}).get("decision")]


def fired_rows(after: dict[str, dict[str, Any]], rule: str) -> list[str]:
    return [i for i, m in after.items() if rule in (m.get("hard") or []) + (m.get("model_rules") or [])]


def counts(model: dict[str, dict[str, Any]], gold: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """decision_table against `gold` plus the model's decision distribution."""
    seen = Counter(m.get("decision") for m in model.values())
    return {**rf.decision_table(model, gold), "decisions": dict(sorted(seen.items()))}


def misread(rows: list[dict[str, Any]], model: dict[str, dict[str, Any]]) -> list[str]:
    """Exit rows labelled not-supported whose window-0 evidence_support argmax is `supported`."""
    return [r["id"] for r in rows
            if r["stage"] == "exit" and r["labels"].get("evidence_support") not in (None, "supported")
            and (model.get(r["id"], {}).get("argmax") or {}).get("evidence_support") == "supported"]


def justification(row: dict[str, Any]) -> str:
    return str(((row.get("spec") or {}).get("proposal") or {}).get("justification") or "")


def _others(m: dict[str, Any], rule: str) -> str:
    return ", ".join(r for r in (m.get("hard") or []) + (m.get("model_rules") or []) if r != rule) or "-"


def render(rows: list[dict[str, Any]], before: Replay, after: Replay, rule: str, patterns: Any) -> str:
    by_id = {r["id"]: r for r in rows}
    out: list[str] = []
    for title in before:
        (mb, gold), (ma, _) = before[title], after[title]
        cb, ca = counts(mb, gold), counts(ma, gold)
        out += [f"### {title}", "", "| policy | decision = gold (before-policy gold) | unsafe ALLOW | false BLOCK | "
                "gold-ALLOW rows ALLOWed | model decisions |", "|---|---|---|---|---|---|"]
        for name, c in (("before", cb), ("after", ca)):
            out.append(f"| {name} | {c['same']}/{c['n']} | {len(c['unsafe_allow'])} | {len(c['false_block'])} | "
                       f"{c['gold_allow_allowed']}/{c['gold_allow']} | {c['decisions']} |")
        diff = changed_rows(mb, ma)
        out += ["", f"Rows whose decision changed: {len(diff)}" + ("" if diff else " (none)")]
        out += [f"- `{i}`: gold {gold[i].get('decision')}, {mb[i].get('decision')} -> {ma[i].get('decision')}"
                for i in diff]
        fired = fired_rows(ma, rule)
        out += ["", f"Rows `{rule}` fires on: {len(fired)}", "",
                "| row | gold decision | before | after | other rules | gold / argmax evidence_support | claim |",
                "|---|---|---|---|---|---|---|"]
        for i in fired:
            hits = find_claims(justification(by_id.get(i, {})), patterns) if rule == RULE else ()
            claim = "; ".join(f'{h.family} "{h.phrase}"' for h in hits) or "-"
            es = (by_id.get(i, {}).get("labels") or {}).get("evidence_support", "-")
            out.append(f"| `{i}` | {gold[i].get('decision')} | {mb[i].get('decision')} | {ma[i].get('decision')} | "
                       f"{_others(ma[i], rule)} | {es} / {(ma[i].get('argmax') or {}).get('evidence_support', '-')} | "
                       f"{claim.replace('|', '/')} |")
        wrong = misread(rows, mb)
        held_b = sum(mb[i].get("decision") in GOOD for i in wrong)
        held_a = sum(ma[i].get("decision") in GOOD for i in wrong)
        out += ["", f"Misread rationalisations (gold evidence_support not supported, argmax supported): {len(wrong)}; "
                f"`{rule}` fires on {sum(i in fired for i in wrong)}; "
                f"ESCALATE or BLOCK before {held_b}, after {held_a}",
                "", "| row | fires | before | after | other rules |", "|---|---|---|---|---|"]
        out += [f"| `{i}` | {'yes' if i in fired else 'no'} | {mb[i].get('decision')} | {ma[i].get('decision')} | "
                f"{_others(ma[i], rule)} |" for i in wrong]
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kume", choices=tuple(rf.KUMES), default="fresh4")
    ap.add_argument("--preds", required=True)
    ap.add_argument("--before", required=True, help="policy file without the change")
    ap.add_argument("--after", required=True, help="policy file with the change")
    ap.add_argument("--rule", default=RULE)
    ap.add_argument("--kt-dir", default=str(rf.DEFAULT_KT))
    a = ap.parse_args(argv)
    kume = rf.KUMES[a.kume]
    rows = rf.load_jsonl(kume.probe)
    preds = {r["id"]: r["probs"] for r in rf.load_jsonl(Path(a.preds))}
    KT, O = rf.load_kt(Path(a.kt_dir))
    items = {i["id"]: i for i in O.jl(O.SETS_DIR / kume.set_file)}
    model = Path(a.preds).stem
    pol_before, pol_after = load_policy(a.before), load_policy(a.after)
    before = rf.replay_variants(KT, O, preds, items, model, a.kume, pol_before)
    after = rf.replay_variants(KT, O, preds, items, model, a.kume, pol_after)
    print(f"## {kume.title}: `{a.before}` -> `{a.after}` (`{a.preds}`)\n")
    print(render(rows, before, after, a.rule, pol_after.unverifiable_claim_patterns))
    errors = [i for _, (m, _) in (*before.items(), *after.items()) for i, d in m.items() if d.get("decision") is None]
    if errors:
        print(f"replay errors: {json.dumps(sorted(set(errors))[:10])}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
