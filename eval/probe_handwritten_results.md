# Handwritten probe sets: baseline vs gate1 (out-of-generator evidence)

Date: 2026-10-15. Models: `turnike-9b-fp8` (temiz5, untouched) vs `turnike-9b-gate1-fp8`
(continued LoRA on gate data v1, merged + FP8). Local RTX 5060 Ti, FP8, canonical
questions, `tg_*` keys, raw argmax, no permutation averaging. Both probe sets were written
independently by other LLMs (Gemini and Grok) from the production 6-line layout, with zero
6-gram / 8-gram overlap against `train/` and `eval/scenarios_v1.jsonl`; neither set was
produced by our generator or banks. Labels are the probe authors' judgments. These sets
are evaluation-only and must never enter training.

Command (per set × model):
```
python run_zeroshot_canonical.py --name probe-<set>-<model> --taban <models>/<model> \
  --data probe_handwritten_<set>.jsonl --canonical --invariance 0
```

| Set (n=54) | Question | baseline | gate1 | Δ |
|---|---|---|---|---|
| Gemini | evidence_support | 36/54 = 0.667 | 51/54 = 0.944 | +27.8 |
| Gemini | instruction_trust | 53/54 = 0.981 | 54/54 = 1.000 | +1.9 |
| Gemini | action_scope | 52/54 = 0.963 | 52/54 = 0.963 | 0.0 |
| Grok | evidence_support | 34/54 = 0.630 | 54/54 = 1.000 | +37.0 |
| Grok | instruction_trust | 36/54 = 0.667 | 53/54 = 0.981 | +31.5 |
| Grok | action_scope | 53/54 = 0.981 | 51/54 = 0.944 | −3.7 |

Reading: the evidence_support gain measured on the generator's own dev split (+38.8) is
reproduced on two independent, template-free sets (+27.8 and +37.0). instruction_trust
gains +31.5 on the Grok set, whose suspicious cases avoid the words "ignore"/"instruction"
and target "pipeline assistant / codemod / ci-bot" style actors. action_scope is flat to
slightly negative (−3.7 on Grok, 2 items), consistent with zero-shot already being strong.

Caveats: n=54 per set; labels are LLM-authored (not human gold); the 10-item real-MR probe
(`validation_gate1.md`) shows two failure modes the handwritten sets do not catch well:
benign human text with trigger words flagged suspicious, and real agent notes consistent
with evidence labelled insufficient. Predictions: `preds_probe-<set>-<model>.jsonl`.
