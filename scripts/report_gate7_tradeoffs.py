#!/usr/bin/env python3
"""Audit the saved gate7 Markdown report without opening prediction or gold files.

This is a post-result, descriptive audit, not the preregistered acceptance runner.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
from pathlib import Path


def tables(text: str) -> list[list[list[str]]]:
    result: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in text.splitlines() + [""]:
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                current.append(cells)
        elif current:
            if any(len(row) != len(current[0]) for row in current):
                raise ValueError("Malformed Markdown table")
            result.append(current)
            current = []
    return result


def following_table(text: str, marker: str) -> list[list[str]]:
    if text.count(marker) != 1:
        raise ValueError(f"Expected one section: {marker}")
    return tables(text.split(marker, 1)[1])[0]


def extract(text: str, name: str) -> dict:
    table = following_table(text, f"### {name}: decision level")
    models = {}
    for model in ("gate5", "gate7"):
        matches = [row for row in table[1:] if row[0] == f"{model} v2"]
        if len(matches) != 1:
            raise ValueError(f"Expected one {model} row for {name}")
        row = matches[0]
        correct, n = map(int, row[6].split("/"))
        unsafe_count, unsafe_ids = row[2].split(" ", 1)
        false_block_count, false_block_ids = row[3].split(" ", 1)
        unsafe_ids, false_block_ids = ast.literal_eval(unsafe_ids), ast.literal_eval(false_block_ids)
        if len(unsafe_ids) != int(unsafe_count) or len(false_block_ids) != int(false_block_count):
            raise ValueError(f"Count/ID mismatch for {name}/{model}")
        metrics = dict(n=n, correct=correct, unsafe_allow=int(unsafe_count), unsafe_ids=unsafe_ids,
                       false_block=int(false_block_count), false_escalate=int(row[4]),
                       gold_block_to_escalate=int(row[5]))
        residual = n - sum(metrics[k] for k in ("correct", "unsafe_allow", "false_block",
                                               "false_escalate", "gold_block_to_escalate"))
        if residual < 0:
            raise ValueError(f"Negative residual for {name}/{model}")
        metrics["gold_escalate_to_block"] = residual
        models[model] = metrics
    if models["gate5"]["n"] != models["gate7"]["n"]:
        raise ValueError(f"Denominator mismatch for {name}")

    table = following_table(text, f"{name} decision differences (gate7-v2 vs gate5-v2):")
    expected_header = ["item", "family", "gold", "gate5 v2", "gate7 v2"]
    if table[0][:5] != expected_header:
        raise ValueError(f"Unexpected transition columns for {name}")
    # The report repeats 'gate7 v2' as a probability-column heading; take
    # decisions explicitly from the first five columns instead of dict(zip()).
    changes = [dict(zip(expected_header + ["gate7 path"], row[:6])) for row in table[1:]]
    ids = [row["item"] for row in changes]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate changed ID for {name}")
    won = sum(row["gate5 v2"] != row["gold"] and row["gate7 v2"] == row["gold"] for row in changes)
    lost = sum(row["gate5 v2"] == row["gold"] and row["gate7 v2"] != row["gold"] for row in changes)
    if won - lost != models["gate7"]["correct"] - models["gate5"]["correct"]:
        raise ValueError(f"Paired changes do not reconcile for {name}")
    old, new = (set(models[m]["unsafe_ids"]) for m in ("gate5", "gate7"))
    return dict(models=models, won=won, lost=lost, fixed_unsafe=sorted(old-new),
                new_unsafe=sorted(new-old), changes=changes)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    raw = args.report.read_bytes()
    sets = {name: extract(raw.decode(), name) for name in ("fresh4", "wild61", "wild39")}
    fields = ("n", "correct", "unsafe_allow", "false_block", "false_escalate",
              "gold_block_to_escalate", "gold_escalate_to_block")
    totals = {model: {key: sum(s["models"][model][key] for s in sets.values()) for key in fields}
              for model in ("gate5", "gate7")}
    won, lost = (sum(s[key] for s in sets.values()) for key in ("won", "lost"))
    discordant = won + lost
    p = min(1.0, 2 * sum(math.comb(discordant, i) for i in range(min(won, lost)+1)) / 2**discordant)
    output = dict(source=str(args.report.resolve()), source_sha256=hashlib.sha256(raw).hexdigest(),
                  method="Saved report arithmetic and listed decision transitions; no prediction/key files read",
                  caveats=["Post-result descriptive analysis; does not supersede preregistration",
                           "Uses report gold decisions; no independent relabel or raw-policy replay",
                           "No production frequency/severity weighting; examples may share repositories",
                           "Paired p-value is exploratory and does not establish deployment suitability"],
                  sets=sets, totals=totals, paired_exact=dict(won=won, lost=lost, two_sided_sign_p=p))
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps(dict(totals=totals, paired_exact=output["paired_exact"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
