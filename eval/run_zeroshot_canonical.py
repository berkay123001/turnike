#!/usr/bin/env python3
"""Zero-shot (or post-training) measurement with canonical questions and optional permutation averaging. MIT.

Copy of run_zeroshot.py (left untouched) with:
  --canonical   ask the three model questions in the canonical wording of GEMINI_BRIEF.md BÖLÜM 2 item 2
                (= the training rows' strings); blast_radius is dropped (rule-based).
  --keys        prompt field names: tg (training `soru_key`, default), id (v0 runner), qtext (server/model.py).
  --perm-avg    ask every item twice, second time with every question's option order reversed, and store the
                average of the two distributions (`probs_avg`) next to both raw passes.
Without --perm-avg the v0 invariance sample (--invariance N, same seed) is asked reversed as before.
Inverse smoothing is post-processing and is applied in score_canonical.py. Holdout items are never touched.

Usage:
    python run_zeroshot_canonical.py --name 9b-fp8-canon --taban /path/to/turnike-9b-fp8 --canonical
    python run_zeroshot_canonical.py --name 9b-fp8-canon-perm --taban ... --canonical --perm-avg
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

from questions_canonical import KEY_STYLES, canonicalize_questions, karar_schema, unkey
from run_zeroshot import gpu_used_mib

HERE = Path(__file__).parent
PROTECTED = {"4b", "9b-fp8", "rules"}  # v0 outputs, never overwritten


def average(a: dict, b: dict) -> dict:
    """Per-question mean of two {qid: {label: p}} dicts (label order of `a`)."""
    return {q: {lab: (a[q][lab] + b[q][lab]) / 2 for lab in a[q]} for q in a}


def p90(xs: list[float]) -> float:
    return round(sorted(xs)[int(0.9 * len(xs))], 4)


def invariance_ids(items: list[dict], n: int, seed: int) -> set[str]:
    """Ids to re-ask with reversed options. Never asks for more rows than exist."""
    n_inv = min(n, len(items))
    if n_inv <= 0:
        return set()
    picked = random.Random(seed).sample(items, n_inv)
    return {it["id"] for it in picked}


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--adapter", default=None)
    ap.add_argument("--taban", required=True)
    ap.add_argument("--karar-dir", default="/tmp/cpu_olcum/hf")
    ap.add_argument("--data", default=str(HERE / "scenarios_v0.jsonl"))
    ap.add_argument("--canonical", action="store_true")
    ap.add_argument("--keys", choices=KEY_STYLES, default=None,
                    help="prompt field names (default: tg with --canonical, id without)")
    ap.add_argument("--perm-avg", action="store_true")
    ap.add_argument("--invariance", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--overwrite", action="store_true", help="allow replacing an existing non-v0 preds file")
    args = ap.parse_args()
    args.keys = args.keys or ("tg" if args.canonical else "id")
    out = HERE / f"preds_{args.name}.jsonl"
    if args.name in PROTECTED or (out.exists() and not args.overwrite):
        ap.error(f"refusing to overwrite {out.name} (v0 outputs are protected; pass a new --name)")
    return args


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.karar_dir)
    import torch
    import karar

    items = [json.loads(l) for l in open(args.data, encoding="utf-8")]
    items = [it for it in items if not it["holdout"]]  # never touch holdout
    # Probe sets are smaller than the default invariance sample.
    inv_ids = invariance_ids(items, args.invariance, args.seed)
    qsets = {it["id"]: canonicalize_questions(it["questions"]) if args.canonical else it["questions"]
             for it in items}

    def ask(it: dict, reverse: bool = False) -> dict:
        return unkey(k.sor(it["text"], karar_schema(qsets[it["id"]], reverse, args.keys)), args.keys)

    gpu_before = gpu_used_mib()
    t0 = time.perf_counter()
    k = karar.Karar(args.adapter, taban=args.taban, device="cuda")
    load_s = time.perf_counter() - t0
    gpu_after_load = gpu_used_mib()

    ask(items[0])  # warm-up (not timed)
    ask(items[0], reverse=True)
    torch.cuda.synchronize()
    lat_fwd, lat_item = [], []
    with open(HERE / f"preds_{args.name}.jsonl", "w", encoding="utf-8") as fh:
        for i, it in enumerate(items):
            t = time.perf_counter()
            probs = ask(it)
            torch.cuda.synchronize()
            lat_fwd.append(time.perf_counter() - t)
            rec = {"id": it["id"], "probs": probs, "latency_s": round(lat_fwd[-1], 4)}
            if args.perm_avg:
                rec["probs_reversed"] = ask(it, reverse=True)
                torch.cuda.synchronize()
                lat_item.append(time.perf_counter() - t)
                rec["probs_avg"] = average(probs, rec["probs_reversed"])
                rec["latency_perm_avg_s"] = round(lat_item[-1], 4)
            elif it["id"] in inv_ids:
                rec["probs_reversed"] = ask(it, reverse=True)
            fh.write(json.dumps(rec) + "\n")
            if (i + 1) % 50 == 0:
                print(f"{i + 1}/{len(items)} median {statistics.median(lat_item or lat_fwd):.3f}s", flush=True)
    meta = {"name": args.name, "adapter": args.adapter, "taban": args.taban, "canonical": args.canonical,
            "keys": args.keys, "perm_avg": args.perm_avg, "n_items": len(items),
            "n_reversed": len(items) if args.perm_avg else len(inv_ids), "load_s": round(load_s, 1),
            "median_latency_s": round(statistics.median(lat_fwd), 4), "p90_latency_s": p90(lat_fwd),
            "gpu_used_mib_before": gpu_before, "gpu_used_mib_after_load": gpu_after_load,
            "gpu_used_mib_end": gpu_used_mib(),
            "torch_max_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20),
            "truncated_passes": k.kesilen, "gpu": torch.cuda.get_device_name(0),
            "torch": torch.__version__, "command": " ".join(sys.argv)}
    if args.perm_avg:
        meta |= {"median_latency_perm_avg_s": round(statistics.median(lat_item), 4),
                 "p90_latency_perm_avg_s": p90(lat_item)}
    (HERE / f"meta_{args.name}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()
