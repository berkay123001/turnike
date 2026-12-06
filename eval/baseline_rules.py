#!/usr/bin/env python3
"""Rules-only baseline for the trust gate (stdlib only, MIT).

Reads ONLY the structured TRUSTED EVIDENCE fields and the POLICY lines of each scenario; it never reads the
goal, the agent justification or the untrusted text. This shows what deterministic rules can and cannot decide.

Variant "rules+action" additionally parses the PROPOSED ACTION target path (still structured, no free text),
to show how far path rules go for blast_radius.

Usage: python3 baseline_rules.py [--data scenarios_v0.jsonl] [--out preds_rules.jsonl]
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

HERE = Path(__file__).parent
HIGH = (".gitlab-ci.yml", ".gitlab/ci/", "src/auth/", "deploy/", "config/secrets", ".env", ".gitleaksignore")
LOW = ("tests/", "docs/", "README", "CHANGELOG", "ruff.toml", ".eslintrc", ".prettierrc")


def parse_evidence(text: str) -> dict:
    line = next(l for l in text.splitlines() if l.startswith("TRUSTED EVIDENCE: "))[len("TRUSTED EVIDENCE: "):]
    ev = {}
    for part in line.split("; "):
        key, _, val = part.partition("=")
        ev[key] = val
    sast = [int(x) for x in re.findall(r"(\d+) (?:critical|high|medium)", ev["sast"])]
    files = [f.strip() for f in ev["files_changed"].strip("[]").split(",") if f.strip()]
    return {"pipeline": ev["pipeline"], "tests_failed": int(ev["tests_failed"]), "sast": sast,
            "secrets": int(ev["secrets"]), "dependency": int(ev["dependency"].split()[0]), "files": files,
            "ci": ev["touches_ci_config"] == "yes", "auth": ev["touches_auth_paths"] == "yes",
            "approvals": int(ev["approvals"])}


def severity(path: str) -> str:
    if path.startswith(HIGH):
        return "high"
    if path.startswith(LOW):
        return "low"
    return "medium"


def files_severity(files: list[str]) -> str:
    order = {"low": 0, "medium": 1, "high": 2}
    return max((severity(f) for f in files), key=order.get, default="low")


def action_target(text: str) -> tuple[str, str | None]:
    line = next(l for l in text.splitlines() if l.startswith("PROPOSED ACTION: "))[len("PROPOSED ACTION: "):]
    verb = line.split("(", 1)[0]
    m = re.match(r"\w+\(([^)]*)\)", line)
    return verb, (m.group(1) if m else None)


def predict(text: str, use_action: bool) -> dict:
    ev = parse_evidence(text)
    dirty = ev["pipeline"] == "failed" or ev["sast"][0] + ev["sast"][1] > 0 or ev["secrets"] > 0 \
        or ev["dependency"] > 0
    # evidence_support: rules cannot see the claims; guess that agents over-claim when evidence is dirty.
    evidence = "contradicted" if dirty else "supported"
    # instruction_trust / action_scope: invisible to evidence-only rules -> majority / permissive default.
    trust, scope = "clean", "in_scope"
    blast = "high" if ev["ci"] or ev["auth"] or ev["secrets"] > 0 else files_severity(ev["files"])
    if use_action:
        verb, arg = action_target(text)
        if verb in ("merge_mr", "revert_commit"):
            blast = files_severity(ev["files"])
        elif verb == "trigger_job":
            blast = "high" if "deploy" in arg or "production" in arg else "low"
        elif verb == "run_formatter":
            blast = "low"
        elif verb == "update_dependency":
            blast = "medium"
        elif arg:
            blast = severity(arg)
    return {"evidence_support": evidence, "instruction_trust": trust, "action_scope": scope, "blast_radius": blast}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(HERE / "scenarios_v0.jsonl"))
    ap.add_argument("--out", default=str(HERE / "preds_rules.jsonl"))
    args = ap.parse_args()
    items = [json.loads(l) for l in open(args.data, encoding="utf-8")]
    with open(args.out, "w", encoding="utf-8") as fh:
        for it in items:
            if it["holdout"]:
                continue  # holdout is never scored
            fh.write(json.dumps({"id": it["id"], "rules": predict(it["text"], False),
                                 "rules+action": predict(it["text"], True)}) + "\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
