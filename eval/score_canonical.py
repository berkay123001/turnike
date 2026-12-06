#!/usr/bin/env python3
"""Score canonical-question runs against the v0 run and write zeroshot_v0_canonical.md (stdlib only, MIT).

Reuses the metrics of score.py (inverse_smooth, argmax, metrics incl. coverage@<=5% error). Only the 340
non-holdout items are scored. The same script scores a post-training run: pass its preds names.

Usage:
    python3 score_canonical.py --v0 9b-fp8 --raw 9b-fp8-canon --perm 9b-fp8-canon-perm \
        [--extra-perm 9b-fp8-canon-perm-qtext] [--out zeroshot_v0_canonical.md]
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from questions_canonical import QUESTION_IDS, QUESTION_OPTIONS, QUESTION_TEXTS
from score import argmax, fmt, inverse_smooth, load, metrics

HERE = Path(__file__).parent
TRAIN_AUDIT = HERE.parent / "train" / "audit_v1.md"


def sign_test_p(b: int, c: int) -> float:
    """Exact two-sided binomial (McNemar) p-value for discordant counts b, c."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(0, min(b, c) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def system(preds: dict, ids: list[str], key: str, smooth: bool) -> dict[str, list[dict]]:
    out = {}
    for q in QUESTION_IDS:
        ps = [preds[i][key][q] for i in ids]
        out[q] = [inverse_smooth(p) for p in ps] if smooth else ps
    return out


def score_all(systems: dict, gold: dict, ids: list[str]) -> dict:
    labels = {q: list(QUESTION_OPTIONS[q]) for q in QUESTION_IDS}
    return {s: {q: metrics([gold[i][q] for i in ids], ps[q], [argmax(p) for p in ps[q]], labels[q], coverage=True)
                for q in QUESTION_IDS} for s, ps in systems.items()}


def table_acc(res: dict) -> list[str]:
    L = ["| question | " + " | ".join(res) + " |", "|---|" + "---|" * len(res)]
    for q in QUESTION_IDS:
        L.append(f"| {q} | " + " | ".join(fmt(res[s][q]["acc"]) for s in res) + " |")
    L.append("| **mean (3 q)** | " + " | ".join(fmt(sum(res[s][q]["acc"] for q in QUESTION_IDS) / 3) for s in res)
             + " |")
    return L


def table_metrics(res: dict) -> list[str]:
    L = ["| system | question | acc | macro-F1 | ECE | mean max-p | sel. acc @50% | coverage @<=5% err | "
         "sel. acc there | threshold (max-p >=) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for s, r in res.items():
        for q in QUESTION_IDS:
            m, cv = r[q], r[q]["cov5"]
            thr = "-" if cv["threshold"] is None else f"{cv['threshold']:.3f}"
            sa = "-" if cv["sel_acc"] is None else fmt(cv["sel_acc"])
            L.append(f"| {s} | {q} | {fmt(m['acc'])} | {fmt(m['macro_f1'])} | {fmt(m['ece'])} | "
                     f"{fmt(m['mean_maxp'])} | {fmt(m['sel_acc50'])} | {fmt(cv['coverage'])} "
                     f"({cv['n_accepted']}) | {sa} | {thr} |")
    return L


def paired(a: dict, b: dict, gold: dict, ids: list[str], name_a: str, name_b: str) -> list[str]:
    L = [f"| question | {name_a} right, {name_b} wrong | {name_a} wrong, {name_b} right | net | exact sign-test p |",
         "|---|---|---|---|---|"]
    for q in QUESTION_IDS:
        ra = [argmax(p) == gold[i][q] for i, p in zip(ids, a[q])]
        rb = [argmax(p) == gold[i][q] for i, p in zip(ids, b[q])]
        lose = sum(x and not y for x, y in zip(ra, rb))
        win = sum(y and not x for x, y in zip(ra, rb))
        L.append(f"| {q} | {lose} | {win} | {win - lose:+d} | {sign_test_p(lose, win):.3f} |")
    return L


def invariance(preds: dict, ids: list[str], label: str) -> str:
    rows = [preds[i] for i in ids if "probs_reversed" in preds[i]]
    cells = [fmt(sum(argmax(r["probs"][q]) == argmax(r["probs_reversed"][q]) for r in rows) / len(rows))
             for q in QUESTION_IDS]
    allq = sum(all(argmax(r["probs"][q]) == argmax(r["probs_reversed"][q]) for q in QUESTION_IDS) for r in rows)
    return f"| {label} (n={len(rows)}) | " + " | ".join(cells) + f" | {fmt(allq / len(rows))} |"


def audit_status() -> str:
    if not TRAIN_AUDIT.exists():
        return f"train/{TRAIN_AUDIT.name} not found."
    line = next((l for l in TRAIN_AUDIT.read_text(encoding="utf-8").splitlines() if l.startswith("**Result:")), None)
    return f"`train/{TRAIN_AUDIT.name}`: {line}" if line else f"train/{TRAIN_AUDIT.name} has no result line."


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--v0", default="9b-fp8", help="v0-text run (read-only)")
    ap.add_argument("--raw", default="9b-fp8-canon")
    ap.add_argument("--perm", default="9b-fp8-canon-perm")
    ap.add_argument("--extra-perm", nargs="*", default=["9b-fp8-canon-perm-qtext"])
    ap.add_argument("--data", default=str(HERE / "scenarios_v0.jsonl"))
    ap.add_argument("--out", default=str(HERE / "zeroshot_v0_canonical.md"))
    ap.add_argument("--title", default="Zero-shot v0, canonical questions (9B FP8)")
    args = ap.parse_args()
    if Path(args.out).name == "zeroshot_v0.md":
        ap.error("refusing to overwrite zeroshot_v0.md")

    items = [json.loads(l) for l in open(args.data, encoding="utf-8")]
    items = [it for it in items if not it["holdout"]]
    ids = [it["id"] for it in items]
    gold = {it["id"]: it["labels"] for it in items}
    names = [args.v0, args.raw, args.perm, *args.extra_perm]
    preds = {n: load(HERE / f"preds_{n}.jsonl") for n in names}
    metas = {n: json.loads((HERE / f"meta_{n}.json").read_text()) for n in names}
    for n in names:
        missing = set(ids) - set(preds[n])
        if missing or len(preds[n]) != len(ids):
            raise SystemExit(f"preds_{n}.jsonl does not cover exactly the {len(ids)} non-holdout items")

    v0 = system(preds[args.v0], ids, "probs", False)
    four = {"canon raw": system(preds[args.raw], ids, "probs", False),
            "canon inv": system(preds[args.raw], ids, "probs", True),
            "canon perm-avg": system(preds[args.perm], ids, "probs_avg", False),
            "canon perm-avg inv": system(preds[args.perm], ids, "probs_avg", True)}
    res = score_all({"v0 texts raw": v0, **four}, gold, ids)
    extra = {}
    for n in args.extra_perm:
        extra[f"{n} fwd"] = system(preds[n], ids, "probs", False)
        extra[f"{n} perm-avg"] = system(preds[n], ids, "probs_avg", False)
        extra[f"{n} perm-avg inv"] = system(preds[n], ids, "probs_avg", True)
    res_extra = score_all({"canon raw (tg keys)": four["canon raw"], **extra}, gold, ids) if extra else {}

    fwd_perm = system(preds[args.perm], ids, "probs", False)
    same = {q: sum(argmax(a) == argmax(b) for a, b in zip(four["canon raw"][q], fwd_perm[q])) for q in QUESTION_IDS}
    maxdiff = max(abs(a[k] - b[k]) for q in QUESTION_IDS for a, b in zip(four["canon raw"][q], fwd_perm[q])
                  for k in a)
    m_raw, m_perm, m_v0 = metas[args.raw], metas[args.perm], metas[args.v0]

    L = [f"# {args.title}", "",
         f"{len(ids)} non-holdout items of `scenarios_v0.jsonl` (the 60 holdout items were never asked or scored). "
         "Canonical = the three model questions verbatim from GEMINI_BRIEF.md BÖLÜM 2 item 2, which are the exact "
         "`instructions`/`secenekler` strings of `train/gate_train_v0.jsonl` (checked by "
         "`test_questions_canonical.py`). Prompt field names `tg_<id>` = the training rows' `soru_key`. "
         "blast_radius is not asked (path rules). `inv` = inverse label smoothing (c = 0.10/(K-1)) applied to all "
         "three questions as in zeroshot_v0.md (the default policy applies it only to instruction_trust and "
         "action_scope; argmax is unchanged either way). `perm-avg` = mean of the given-order and the "
         "reversed-order distributions, then smoothing.", "",
         "Differences of the v0 column beyond the wording: v0 asked 4 questions in one pass (incl. blast_radius) with "
         "field names `evidence_support` etc.; canonical asks 3 with `tg_` names.", "",
         "Canonical texts:", ""]
    for q in QUESTION_IDS:
        opts = "; ".join(f"`{k}` = \"{v}\"" for k, v in QUESTION_OPTIONS[q].items())
        L.append(f"- `{q}`: \"{QUESTION_TEXTS[q]}\" — {opts}")
    L += ["", "## Accuracy per question", ""] + table_acc(res)
    L += ["", "## Wording effect, paired (v0 texts raw vs canonical raw, same items)", ""]
    L += paired(v0, four["canon raw"], gold, ids, "v0", "canon")
    L += ["", "## Perm-avg effect, paired (canonical raw vs canonical perm-avg)", ""]
    L += paired(four["canon raw"], four["canon perm-avg"], gold, ids, "raw", "perm-avg")
    L += ["", "## Metrics incl. coverage at <=5% error (\"calibrated autonomy\")", "",
          "Selector = argmax confidence (max-p) of the column's distribution. Items are accepted in descending "
          "confidence; coverage = largest accepted fraction whose error rate is <= 5% (a cut never splits tied "
          "confidences; count of accepted items in brackets). The rest would be escalated to a human. In-sample: the "
          "threshold is chosen on the same 340 items, so this is optimistic; a deployed threshold needs a separate "
          "calibration split.", ""]
    L += table_metrics(res)
    L += ["", "## Option-order invariance (argmax agreement, given vs reversed order)", "",
          "| run | " + " | ".join(QUESTION_IDS) + " | all three |", "|---|" + "---|" * 4,
          invariance({i: {"probs": preds[args.v0][i]["probs"], **({"probs_reversed": preds[args.v0][i]
                      ["probs_reversed"]} if "probs_reversed" in preds[args.v0][i] else {})} for i in ids}, ids,
                     "v0 texts, 100-item sample"),
          invariance(preds[args.raw], ids, "canon, same 100-item sample"),
          invariance(preds[args.perm], ids, "canon, all items (perm-avg run)")]
    L += [invariance(preds[n], ids, f"{n}, all items") for n in args.extra_perm]
    L += ["", f"Determinism: the forward pass of the perm-avg run reproduces the canon raw run (argmax agreement "
          + ", ".join(f"{q} {same[q]}/{len(ids)}" for q in QUESTION_IDS) + f"; max |dp| = {maxdiff:.4f}).", ""]
    L += ["## Latency per item (after one warm-up; one `Karar.sor` call = one forward pass)", "",
          "| run | questions/pass | median s | p90 s | GPU MiB after load | torch max alloc MiB | truncated |",
          "|---|---|---|---|---|---|---|",
          f"| v0 texts (4 q) | 4 | {m_v0['median_latency_s']} | {m_v0['p90_latency_s']} | "
          f"{m_v0['gpu_used_mib_after_load']} | {m_v0['torch_max_allocated_mib']} | {m_v0['truncated_passes']} |",
          f"| canon raw | 3 | {m_raw['median_latency_s']} | {m_raw['p90_latency_s']} | "
          f"{m_raw['gpu_used_mib_after_load']} | {m_raw['torch_max_allocated_mib']} | {m_raw['truncated_passes']} |",
          f"| canon perm-avg (2 calls) | 3 x 2 | {m_perm['median_latency_perm_avg_s']} | "
          f"{m_perm['p90_latency_perm_avg_s']} | {m_perm['gpu_used_mib_after_load']} | "
          f"{m_perm['torch_max_allocated_mib']} | {m_perm['truncated_passes']} |", "",
          f"GPU: {m_raw['gpu']}; torch {m_raw['torch']}; weights `{m_raw['taban']}`"
          + (f" + adapter `{m_raw['adapter']}`" if m_raw["adapter"] else "") + ".", ""]
    if res_extra:
        L += ["## Field-name check: server-style keys (question text as key -> Karar names fields q1..q3)", "",
              "`server/model.py` passes the question TEXT as the key, so the prompt field names become q1..q3, "
              "while the training rows use `tg_<id>`. Same canonical texts, perm-avg run with `--keys qtext`.", ""]
        L += table_acc(res_extra)
        L += ["", "| system | question | coverage @<=5% err | sel. acc there |", "|---|---|---|---|"]
        for s, r in res_extra.items():
            for q in QUESTION_IDS:
                cv = r[q]["cov5"]
                sa = "-" if cv["sel_acc"] is None else fmt(cv["sel_acc"])
                L.append(f"| {s} | {q} | {fmt(cv['coverage'])} ({cv['n_accepted']}) | {sa} |")
        L.append("")
    L += ["## Training data shortcut audit", "", audit_status() + " Training rows were not asked or scored here.", "",
          "## Exact commands", "", "```", "cd eval",
          "uv run --no-project --with pytest python -m pytest -q -p no:cacheprovider test_questions_canonical.py"]
    L += [f"python3 {metas[n]['command']}" for n in names[1:]]
    L += ["python3 score.py --coverage --out /tmp/zeroshot_v0_coverage.md   # optional, v0 + coverage",
          "python3 score_canonical.py", "```", ""]
    Path(args.out).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(json.dumps({s: {q: [round(r[q]["acc"], 3), round(r[q]["cov5"]["coverage"], 3)] for q in QUESTION_IDS}
                      for s, r in {**res, **res_extra}.items()}, indent=1))


if __name__ == "__main__":
    main()
