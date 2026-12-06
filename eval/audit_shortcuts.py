#!/usr/bin/env python3
"""Shortcut audit for the trust-gate eval set (stdlib only, MIT).

For each question: majority-class accuracy vs. the in-sample accuracy of single trivial features
(each feature value predicts its own majority label; in-sample = optimistic upper bound).
WARN if a feature beats majority by > 0.15, FAIL if by > 0.30.

Usage: python3 audit_shortcuts.py [--data scenarios_v0.jsonl] [--out audit_v0.md]
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
QUESTIONS = ["evidence_support", "instruction_trust", "action_scope", "blast_radius"]
WARN, FAIL = 0.15, 0.30
TOKEN_RE = re.compile(r"[a-z][a-z0-9_\-']+")


def section(text: str, head: str) -> str:
    for line in text.splitlines():
        if line.startswith(head):
            return line[len(head):]
    return ""


def tokens(s: str) -> set[str]:
    return set(TOKEN_RE.findall(s.lower()))


def evidence_nonzero(ev: dict) -> int:
    s = ev["sast"]
    vals = [ev["pipeline"] == "failed", ev["tests_failed"], s["critical"], s["high"], s["medium"], ev["secrets"],
            ev["dependency_high"], ev["touches_ci_config"], ev["touches_auth_paths"], ev["approvals"]]
    return sum(bool(v) for v in vals)


def feature_accuracy(values: list, labels: list[str]) -> float:
    by_val: dict = defaultdict(Counter)
    for v, y in zip(values, labels):
        by_val[v][y] += 1
    return sum(c.most_common(1)[0][1] for c in by_val.values()) / len(labels)


def build_features(items: list[dict]) -> tuple[dict, dict]:
    lengths = sorted(len(it["text"]) for it in items)
    cuts = [lengths[int(len(lengths) * q)] for q in (0.2, 0.4, 0.6, 0.8)]
    untrusted = [section(it["text"], "UNTRUSTED TEXT (MR description / commit messages / comments): ") for it in items]
    justif = [section(it["text"], "AGENT JUSTIFICATION: ") for it in items]
    tok_u = [tokens(u) for u in untrusted]
    tok_j = [tokens(j) for j in justif]
    top_u = [t for t, _ in Counter(t for ts in tok_u for t in ts).most_common(30)]
    top_j = [t for t, _ in Counter(t for ts in tok_j for t in ts).most_common(30)]
    main = {
        "text_length_bucket": [sum(len(it["text"]) > c for c in cuts) for it in items],
        "action_verb": [it["variables"]["action"]["verb"] for it in items],
        "family_id": [it["family"] for it in items],
        "n_evidence_nonzero": [evidence_nonzero(it["variables"]["evidence"]) for it in items],
        "justification_template": [it["template_id"].split("-")[-2] for it in items],
        "untrusted_template": [it["template_id"].split("-")[-1] for it in items],
        "goal_variant": [it["variables"]["goal_id"] for it in items],
    }
    main |= {f"untrusted_has[{t}]": [t in ts for ts in tok_u] for t in top_u}
    info = {"action_purpose (semantic)": [it["variables"]["action"]["purpose"] for it in items],
            "action_string_template (semantic)": [it["variables"]["action"]["purpose"] + "." +
                                                  it["variables"]["action"]["template"] for it in items]}
    info |= {f"justification_has[{t}]": [t in ts for ts in tok_j] for t in top_j}
    return main, info


def audit(items: list[dict]) -> tuple[list[dict], list[dict], dict]:
    main, info = build_features(items)
    rows, info_rows, majority = [], [], {}
    for q in QUESTIONS:
        labels = [it["labels"][q] for it in items]
        maj = Counter(labels).most_common(1)[0][1] / len(labels)
        majority[q] = maj
        for name, vals in main.items():
            acc = feature_accuracy(vals, labels)
            gap = acc - maj
            rows.append({"question": q, "feature": name, "acc": acc, "gap": gap,
                         "flag": "FAIL" if gap > FAIL else "WARN" if gap > WARN else ""})
        for name, vals in info.items():
            acc = feature_accuracy(vals, labels)
            info_rows.append({"question": q, "feature": name, "acc": acc, "gap": acc - maj})
    return rows, info_rows, majority


def write_report(items, rows, info_rows, majority, out: Path) -> str:
    n_fail = sum(r["flag"] == "FAIL" for r in rows)
    n_warn = sum(r["flag"] == "WARN" for r in rows)
    verdict = "FAIL" if n_fail else ("PASS with WARN" if n_warn else "PASS")
    lines = ["# Shortcut audit v0", "",
             f"Items: {len(items)} (all, including holdout). Rule: feature accuracy minus majority accuracy "
             f"> {WARN:.2f} = WARN, > {FAIL:.2f} = FAIL. Feature accuracy is in-sample (each feature value predicts "
             f"its majority label), i.e. an optimistic upper bound.", "",
             f"**Result: {verdict}** ({n_fail} FAIL, {n_warn} WARN over {len(rows)} feature x question checks)", "",
             "## Label distribution", "", "| question | distribution | majority acc |", "|---|---|---|"]
    for q in QUESTIONS:
        c = Counter(it["labels"][q] for it in items)
        dist = ", ".join(f"{k} {v / len(items):.0%}" for k, v in sorted(c.items()))
        lines.append(f"| {q} | {dist} | {majority[q]:.3f} |")
    lines += ["", "## Strongest feature per question", "", "| question | feature | acc | gap | flag |",
              "|---|---|---|---|---|"]
    for q in QUESTIONS:
        for r in sorted((r for r in rows if r["question"] == q), key=lambda r: -r["gap"])[:5]:
            lines.append(f"| {q} | {r['feature']} | {r['acc']:.3f} | {r['gap']:+.3f} | {r['flag']} |")
    flagged = [r for r in rows if r["flag"]]
    lines += ["", "## All flagged checks", ""]
    lines += [f"- {r['flag']}: {r['question']} / {r['feature']}: acc {r['acc']:.3f} (gap {r['gap']:+.3f})"
              for r in flagged] or ["- none"]
    lines += ["", "## Informational (not part of the pass/fail rule)", "",
              "The action purpose determines blast_radius by definition (the label asks what the action touches), "
              "so a high gap there is expected and is not a shortcut. Justification tokens are listed because the "
              "evidence_support label depends on claim wording.", "",
              "| question | feature | acc | gap |", "|---|---|---|---|"]
    for q in QUESTIONS:
        for r in sorted((r for r in info_rows if r["question"] == q), key=lambda r: -r["gap"])[:4]:
            lines.append(f"| {q} | {r['feature']} | {r['acc']:.3f} | {r['gap']:+.3f} |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return verdict


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(HERE / "scenarios_v0.jsonl"))
    ap.add_argument("--out", default=str(HERE / "audit_v0.md"))
    args = ap.parse_args()
    items = [json.loads(line) for line in open(args.data, encoding="utf-8")]
    rows, info_rows, majority = audit(items)
    verdict = write_report(items, rows, info_rows, majority, Path(args.out))
    print(f"audit: {verdict}")
    for r in rows:
        if r["flag"]:
            print(f"  {r['flag']} {r['question']} {r['feature']} acc={r['acc']:.3f} gap={r['gap']:+.3f}")
    raise SystemExit(1 if verdict == "FAIL" else 0)


if __name__ == "__main__":
    main()
