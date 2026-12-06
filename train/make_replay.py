#!/usr/bin/env python3
"""Replay sample + combined trainer file (stdlib, seeded).

1. Samples 600 rows uniformly (seeded, without replacement) from Laya's egitim_temiz5.jsonl and writes them
   byte-for-byte unchanged to replay_600.jsonl. Laya data is only read. Replay rows must NOT be published.
2. Writes gate_train_v0_plus_replay.jsonl = gate_train_v0.jsonl + replay_600.jsonl (the trainer reads one file).

Usage: python3 make_replay.py [--n 600] [--seed 20261015]
       python3 make_replay.py --combine-only   # keep replay_600.jsonl as it is, only rebuild the combined file
"""
from __future__ import annotations

import argparse
import os
import random
from pathlib import Path

HERE = Path(__file__).parent
SOURCE = Path(os.environ.get("TURNIKE_REPLAY_SOURCE", "labeling/data/egitim_temiz5.jsonl"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=600)
    ap.add_argument("--seed", type=int, default=20261015)
    ap.add_argument("--source", default=str(SOURCE))
    ap.add_argument("--combine-only", action="store_true", help="do not resample; reuse replay_600.jsonl")
    args = ap.parse_args()
    replay = HERE / "replay_600.jsonl"
    combined = HERE / "gate_train_v0_plus_replay.jsonl"
    if args.combine_only:
        combined.write_bytes((HERE / "gate_train_v0.jsonl").read_bytes() + replay.read_bytes())
        print(f"reused {replay.name}; wrote {combined.name}")
        return
    with open(args.source, "rb") as fh:
        n_lines = sum(1 for _ in fh)
    chosen = set(random.Random(args.seed).sample(range(n_lines), args.n))
    with open(args.source, "rb") as fi, open(replay, "wb") as fo:
        for i, line in enumerate(fi):
            if i in chosen:
                fo.write(line if line.endswith(b"\n") else line + b"\n")
    combined.write_bytes((HERE / "gate_train_v0.jsonl").read_bytes() + replay.read_bytes())
    print(f"source lines {n_lines}; wrote {replay.name} ({args.n} rows) and {combined.name}")


if __name__ == "__main__":
    main()
