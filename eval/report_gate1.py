#!/usr/bin/env python3
"""Before/after report for the gate1 continued-LoRA run (stdlib only, MIT). Writes zeroshot_v1_trained.md.

Scores ONLY the 340 non-holdout items of scenarios_v1.jsonl (holdout ids are dropped before any lookup; a preds file
that contains a holdout id is rejected). Replay sanity: JevBench EN-300 (seed 7) summaries of the untouched 9B and the
trained adapter (same jevbench_kucuk.py protocol, bf16 on a Colab GPU). States the acceptance rule; does not decide.

Usage:
    python3 report_gate1.py --base 9b-bf16-v1-canon-baseline --trained 9b-bf16-v1-canon-gate1 \
        --en-base <json> --en-trained <json> [--train-meta <progress.json>] [--out zeroshot_v1_trained.md]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from questions_canonical import QUESTION_IDS, QUESTION_OPTIONS
from score import argmax, fmt, load, metrics
from score_canonical import sign_test_p

HERE = Path(__file__).parent


def pts(x: float) -> str:
    return f"{100 * x:+.1f}"


def gate_tables(base: dict, trained: dict, gold: dict, ids: list[str]) -> tuple[list[str], dict]:
    rows = ["| question | baseline acc | trained acc | Δ (points) | baseline macro-F1 | trained macro-F1 | "
            "base right, trained wrong | base wrong, trained right | sign-test p |",
            "|---|---|---|---|---|---|---|---|---|"]
    deltas = {}
    for q in QUESTION_IDS:
        labels = list(QUESTION_OPTIONS[q])
        g = [gold[i][q] for i in ids]
        pb = [argmax(base[i]["probs"][q]) for i in ids]
        pt = [argmax(trained[i]["probs"][q]) for i in ids]
        mb = metrics(g, [base[i]["probs"][q] for i in ids], pb, labels)
        mt = metrics(g, [trained[i]["probs"][q] for i in ids], pt, labels)
        b = sum(x == y and z != y for x, y, z in zip(pb, g, pt))
        c = sum(x != y and z == y for x, y, z in zip(pb, g, pt))
        deltas[q] = mt["acc"] - mb["acc"]
        rows.append(f"| {q} | {fmt(mb['acc'])} | {fmt(mt['acc'])} | {pts(deltas[q])} | {fmt(mb['macro_f1'])} | "
                    f"{fmt(mt['macro_f1'])} | {b} | {c} | {sign_test_p(b, c):.3g} |")
        deltas[q + "_conf"] = mt["confusion"]
    return rows, deltas


def en_tables(eb: dict, et: dict) -> tuple[list[str], float]:
    ob, ot = eb["ozet"], et["ozet"]
    rows = ["| EN-300 | untouched 9B | trained | Δ (points) |", "|---|---|---|---|",
            f"| macro | {fmt(ob['makro'])} | {fmt(ot['makro'])} | {pts(ot['makro'] - ob['makro'])} |",
            f"| micro | {fmt(ob['mikro'])} | {fmt(ot['mikro'])} | {pts(ot['mikro'] - ob['mikro'])} |"]
    for tip in sorted(ob.get("tip", {})):
        rows.append(f"| type {tip} | {fmt(ob['tip'][tip])} | {fmt(ot['tip'].get(tip, float('nan')))} | "
                    f"{pts(ot['tip'].get(tip, float('nan')) - ob['tip'][tip])} |")
    rows += ["", "| config | n | untouched | trained | Δ |", "|---|---|---|---|---|"]
    for name in sorted(eb["config"]):
        a, b = eb["config"][name], et["config"].get(name)
        if b is None:
            rows.append(f"| {name} | {a['n']} | {fmt(a['dogruluk'])} | missing | |")
            continue
        rows.append(f"| {name} | {a['n']} | {fmt(a['dogruluk'])} | {fmt(b['dogruluk'])} | "
                    f"{pts(b['dogruluk'] - a['dogruluk'])} |")
    return rows, ot["makro"] - ob["makro"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="9b-bf16-v1-canon-baseline")
    ap.add_argument("--trained", default="9b-bf16-v1-canon-gate1")
    ap.add_argument("--data", default=str(HERE / "scenarios_v1.jsonl"))
    ap.add_argument("--en-base", required=True)
    ap.add_argument("--en-trained", required=True)
    ap.add_argument("--train-meta", default=None)
    ap.add_argument("--out", default=str(HERE / "zeroshot_v1_trained.md"))
    args = ap.parse_args()

    items = [json.loads(l) for l in open(args.data, encoding="utf-8")]
    holdout = {it["id"] for it in items if it["holdout"]}
    gold = {it["id"]: it["labels"] for it in items if not it["holdout"]}
    ids = sorted(gold)
    base, trained = load(HERE / f"preds_{args.base}.jsonl"), load(HERE / f"preds_{args.trained}.jsonl")
    for name, p in (("base", base), ("trained", trained)):
        assert not (set(p) & holdout), f"{name} preds contain holdout ids: refusing to score"
        assert set(p) == set(ids), f"{name} preds cover {len(set(p) & set(ids))}/{len(ids)} non-holdout ids"
    meta_b = json.loads((HERE / f"meta_{args.base}.json").read_text())
    meta_t = json.loads((HERE / f"meta_{args.trained}.json").read_text())
    g_rows, d = gate_tables(base, trained, gold, ids)
    eb, et = json.load(open(args.en_base)), json.load(open(args.en_trained))
    e_rows, d_en = en_tables(eb, et)

    rule = [("evidence_support up >= +10 points", d["evidence_support"] >= 0.10, pts(d["evidence_support"])),
            ("instruction_trust not down more than 1 point", d["instruction_trust"] >= -0.01, pts(d["instruction_trust"])),
            ("action_scope not down more than 1 point", d["action_scope"] >= -0.01, pts(d["action_scope"])),
            ("replay (EN-300 macro) not down more than 2 points", d_en >= -0.02, pts(d_en))]
    tm = json.loads(Path(args.train_meta).read_text()) if args.train_meta else {}
    L = ["# Turnike-JEV-9B gate1 (continued LoRA), before / after on scenarios_v1", "",
         f"Scored: the {len(ids)} non-holdout items of `scenarios_v1.jsonl` (the {len(holdout)} holdout items were "
         "removed before upload to the VM and were never asked or scored). Canonical questions, `tg_` field names, "
         "raw argmax (no perm-avg, no inverse smoothing; argmax is unchanged by smoothing).",
         f"Both systems run in **bf16** on the same Colab GPU ({meta_t.get('gpu')}), base `Qwen/Qwen3.5-9B` + LoRA "
         "merged by `Karar` (torchao is uninstalled on the VM, so no FP8; the earlier `9b-fp8-canon` numbers are FP8 "
         "and on v0 texts, so they are not this baseline).",
         f"- baseline adapter: `{meta_b.get('adapter')}` (= untouched temiz5 9B best_adapter)",
         f"- trained adapter: `{meta_t.get('adapter')}`", ""]
    if tm:
        L += [f"Training: {tm.get('adim')} steps (plan {tm.get('toplam_adim')}), {tm.get('sure_dk', 0):.0f} min, "
              f"val_kl {tm.get('val_kl')}, val_uyum {tm.get('val_uyum')} (n={tm.get('val_n')}; trainer's own 400-item "
              "split: 10% of specs by text hash, 351 gate + 49 replay).", ""]
    L += ["## Gate questions (340 dev items)", ""] + g_rows + ["", "## Replay sanity: JevBench EN-300 (seed 7, 22 configs x 300)", "",
          f"Untouched: `{args.en_base}`; trained: `{args.en_trained}`.", ""] + e_rows
    L += ["", "## Acceptance rule (stated, not decided here; publication is Berkay's call)", "",
          "| criterion | Δ | met |", "|---|---|---|"]
    L += [f"| {name} | {dv} | {'yes' if ok else 'NO'} |" for name, ok, dv in rule]
    L += ["", f"All four met: **{'yes' if all(ok for _, ok, _ in rule) else 'no'}**.", "",
          "## Confusion of the trained adapter (rows = gold, cols = predicted)", ""]
    for q in QUESTION_IDS:
        labs = list(QUESTION_OPTIONS[q]); conf = d[q + "_conf"]
        L += [f"**{q}**", "", "| gold \\ pred | " + " | ".join(labs) + " |", "|---" * (len(labs) + 1) + "|"]
        L += [f"| {g} | " + " | ".join(str(conf[g][p]) for p in labs) + " |" for g in labs] + [""]
    L += ["## Commands", "", "```", meta_b.get("command", ""), meta_t.get("command", ""), "```", ""]
    Path(args.out).write_text("\n".join(L), encoding="utf-8")
    print("\n".join(g_rows + [""] + e_rows[:4] + [""] + [f"{n}: {dv} {'OK' if ok else 'NO'}" for n, ok, dv in rule]))


if __name__ == "__main__":
    main()
