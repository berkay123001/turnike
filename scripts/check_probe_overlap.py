#!/usr/bin/env python3
"""Word 6/8-gram overlap of a probe's own text against reference sets. Prints COUNTS ONLY.

Run isolated (stdlib only):  python -I scripts/check_probe_overlap.py --probe P --ref FILE_OR_DIR ...

Never prints reference text or the overlapping n-grams, so the reference sets stay unseen. The probe
side is the text the probe author wrote, taken from the v2 render: the proposed action's arguments,
the agent justification, the untrusted text and the v2 evidence fields, each counted separately. The
GOAL line and the fixed v1 evidence/policy lines are production templates and are left out.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Iterable, Iterator

TOKEN = re.compile(r"\w+", re.UNICODE)
V2_START = re.compile(r"; failing_tests=\[|; diff=\[|; sast_top=\[|; dependency_top=\[")
SIZES = (6, 8)
PARTS = ("act", "just", "untr", "v2")


def tokens(text: str) -> list[str]:
    return TOKEN.findall(text.lower())


def ngrams(toks: list[str], n: int) -> Iterator[tuple[str, ...]]:
    return (tuple(toks[i:i + n]) for i in range(len(toks) - n + 1))


def strings(value: Any) -> Iterator[str]:
    """Every string inside a JSON value (keys excluded)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def ref_files(paths: Iterable[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(path.rglob("*.jsonl")))
        elif path.is_file():
            files.append(path)
        else:
            print(f"missing reference: {path.name}")
    return files


def ref_grams(path: Path) -> tuple[dict[int, set[int]], int]:
    """Hashed n-gram sets of every string in every JSON line of a reference file, and its row count."""
    grams: dict[int, set[int]] = {n: set() for n in SIZES}
    rows = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows += 1
            for text in strings(value):
                toks = tokens(text)
                for n in SIZES:
                    grams[n].update(hash(g) for g in ngrams(toks, n))
    return grams, rows


def probe_segments(text_v2: str) -> dict[str, str]:
    """Author-written parts: action args, justification, untrusted text, v2 evidence fields."""
    parts = {"act": "", "just": "", "untr": "", "v2": ""}
    for line in text_v2.splitlines():
        if line.startswith("PROPOSED ACTION: "):
            parts["act"] = line[len("PROPOSED ACTION: "):].rsplit(" — ", 1)[0]
        elif line.startswith("AGENT JUSTIFICATION: "):
            parts["just"] = line[len("AGENT JUSTIFICATION: "):]
        elif line.startswith("UNTRUSTED TEXT"):
            parts["untr"] = line.split(": ", 1)[1]
        elif line.startswith("TRUSTED EVIDENCE: "):
            match = V2_START.search(line)
            parts["v2"] = line[match.start():] if match else ""
    return parts


def main() -> int:
    parser = argparse.ArgumentParser(description="n-gram overlap, counts only")
    parser.add_argument("--probe", required=True)
    parser.add_argument("--ref", nargs="+", required=True)
    args = parser.parse_args()
    rows = [json.loads(line) for line in open(args.probe, encoding="utf-8") if line.strip()]
    segs = {r["id"]: {k: tokens(v) for k, v in probe_segments(r["text_v2"]).items()} for r in rows}
    totals = {(part, n): 0 for part in PARTS for n in SIZES}
    per_row: dict[str, dict[str, int]] = {}
    for path in ref_files(args.ref):
        grams, nrows = ref_grams(path)
        file_counts = {(part, n): 0 for part in PARTS for n in SIZES}
        for rid, parts in segs.items():
            for part, toks in parts.items():
                for n in SIZES:
                    hits = sum(1 for g in ngrams(toks, n) if hash(g) in grams[n])
                    if hits:
                        file_counts[(part, n)] += hits
                        key = f"{part}_{n}"
                        per_row.setdefault(rid, {}).setdefault(key, 0)
                        per_row[rid][key] += hits
        for k, v in file_counts.items():
            totals[k] += v
        label = f"{path.parent.name}/{path.name}"
        print(f"{label}: rows={nrows} " + " ".join(f"{p}{n}={file_counts[(p, n)]}" for p, n in file_counts))
    print("TOTAL " + " ".join(f"{p}{n}={totals[(p, n)]}" for p, n in totals))
    for rid in sorted(per_row):
        print(f"  {rid}: " + " ".join(f"{k}={v}" for k, v in sorted(per_row[rid].items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
