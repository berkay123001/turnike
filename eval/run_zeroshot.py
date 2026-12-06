#!/usr/bin/env python3
"""Zero-shot measurement of a Turnike-JEV decision model on the trust-gate eval set (non-holdout items only).

Needs torch/transformers/peft/torchao and the published `karar.py` (class Karar). Asks all four questions in ONE
forward pass per item, options in {"label": "description"} form. On --invariance N items it also asks with the
option order reversed. MIT.

Usage:
    python run_zeroshot.py --name 4b --adapter <adapter dir> --taban <base dir>
    python run_zeroshot.py --name 9b-fp8 --taban <merged fp8 dir>
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent


def gpu_used_mib() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, check=True).stdout
        return int(out.split()[0])
    except (OSError, subprocess.CalledProcessError, ValueError, IndexError):
        return None


def schema(questions: dict, reverse: bool = False) -> dict:
    out = {}
    for name, q in questions.items():
        opts = list(q["options"].items())
        if reverse:
            opts = opts[::-1]
        out[name] = {"type": "choice", "instructions": q["question"], "criteria": dict(opts)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--adapter", default=None)
    ap.add_argument("--taban", required=True)
    ap.add_argument("--karar-dir", default="/tmp/cpu_olcum/hf")
    ap.add_argument("--data", default=str(HERE / "scenarios_v0.jsonl"))
    ap.add_argument("--invariance", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    sys.path.insert(0, args.karar_dir)
    import torch
    import karar

    items = [json.loads(l) for l in open(args.data, encoding="utf-8")]
    items = [it for it in items if not it["holdout"]]  # never touch holdout
    inv_ids = set(it["id"] for it in random.Random(args.seed).sample(items, args.invariance))

    gpu_before = gpu_used_mib()
    t0 = time.perf_counter()
    k = karar.Karar(args.adapter, taban=args.taban, device="cuda")
    load_s = time.perf_counter() - t0
    gpu_after_load = gpu_used_mib()

    k.sor(items[0]["text"], schema(items[0]["questions"]))  # warm-up (not timed)
    torch.cuda.synchronize()
    out_path = HERE / f"preds_{args.name}.jsonl"
    lat = []
    with open(out_path, "w", encoding="utf-8") as fh:
        for i, it in enumerate(items):
            t = time.perf_counter()
            probs = k.sor(it["text"], schema(it["questions"]))
            torch.cuda.synchronize()
            lat.append(time.perf_counter() - t)
            rec = {"id": it["id"], "probs": probs, "latency_s": round(lat[-1], 4)}
            if it["id"] in inv_ids:
                rec["probs_reversed"] = k.sor(it["text"], schema(it["questions"], reverse=True))
            fh.write(json.dumps(rec) + "\n")
            if (i + 1) % 50 == 0:
                print(f"{i + 1}/{len(items)} median {statistics.median(lat):.3f}s", flush=True)
    meta = {"name": args.name, "adapter": args.adapter, "taban": args.taban, "n_items": len(items),
            "n_invariance": len(inv_ids), "load_s": round(load_s, 1),
            "median_latency_s": round(statistics.median(lat), 4), "p90_latency_s":
                round(sorted(lat)[int(0.9 * len(lat))], 4),
            "gpu_used_mib_before": gpu_before, "gpu_used_mib_after_load": gpu_after_load,
            "gpu_used_mib_end": gpu_used_mib(),
            "torch_max_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20),
            "truncated_passes": k.kesilen, "gpu": torch.cuda.get_device_name(0),
            "torch": torch.__version__, "command": " ".join(sys.argv)}
    (HERE / f"meta_{args.name}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()
