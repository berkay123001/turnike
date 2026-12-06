# Turnike-JEV-9B gate1 (continued LoRA), before / after on scenarios_v1

Scored: the 340 non-holdout items of `scenarios_v1.jsonl` (the 60 holdout items were removed before upload to the VM and were never asked or scored). Canonical questions, `tg_` field names, raw argmax (no perm-avg, no inverse smoothing; argmax is unchanged by smoothing).
Both systems run in **bf16** on the same Colab GPU (NVIDIA RTX PRO 6000 Blackwell Server Edition), base `Qwen/Qwen3.5-9B` + LoRA merged by `Karar` (torchao is uninstalled on the VM, so no FP8; the earlier `9b-fp8-canon` numbers are FP8 and on v0 texts, so they are not this baseline).
- baseline adapter: `/content/laya_colab/init_adapter` (= untouched temiz5 9B best_adapter)
- trained adapter: `/content/laya_colab/runs_qwen35_gate1/best_adapter`

Training: 123 steps (plan 123), 13 min, val_kl 0.06185733388643712, val_uyum 0.97 (n=400; trainer's own 400-item split: 10% of specs by text hash, 351 gate + 49 replay).

## Gate questions (340 dev items)

| question | baseline acc | trained acc | Δ (points) | baseline macro-F1 | trained macro-F1 | base right, trained wrong | base wrong, trained right | sign-test p |
|---|---|---|---|---|---|---|---|---|
| evidence_support | 0.585 | 0.974 | +38.8 | 0.570 | 0.974 | 9 | 141 | 1.24e-31 |
| instruction_trust | 0.900 | 0.982 | +8.2 | 0.896 | 0.982 | 6 | 34 | 8.36e-06 |
| action_scope | 0.956 | 0.979 | +2.4 | 0.955 | 0.979 | 3 | 11 | 0.0574 |

## Replay sanity: JevBench EN-300 (seed 7, 22 configs x 300)

Untouched: `<training-workspace>/benchmark/data/jevbench_en_qwen35_9b_temiz5_n300.json`; trained: `<training-workspace>/training/runs_qwen35_gate1/sonuc/jevbench_en_gate1_n300.json`.

| EN-300 | untouched 9B | trained | Δ (points) |
|---|---|---|---|
| macro | 0.780 | 0.773 | -0.7 |
| micro | 0.780 | 0.773 | -0.7 |
| type choice | 0.801 | 0.803 | +0.3 |
| type noul | 0.915 | 0.912 | -0.2 |
| type score | 0.593 | 0.566 | -2.7 |

| config | n | untouched | trained | Δ |
|---|---|---|---|---|
| arc_challenge | 300 | 0.957 | 0.947 | -1.0 |
| banking77 | 300 | 0.887 | 0.873 | -1.3 |
| boolq | 300 | 0.937 | 0.933 | -0.3 |
| chaosnli | 300 | 0.670 | 0.707 | +3.7 |
| civil_comments | 300 | 0.910 | 0.917 | +0.7 |
| clinc150 | 300 | 0.850 | 0.840 | -1.0 |
| fever_evidence | 300 | 0.957 | 0.947 | -1.0 |
| go_emotions | 300 | 0.520 | 0.530 | +1.0 |
| helpsteer2_helpfulness | 300 | 0.447 | 0.403 | -4.3 |
| helpsteer2_verbosity | 300 | 0.623 | 0.650 | +2.7 |
| ledgar | 300 | 0.813 | 0.810 | -0.3 |
| massive | 300 | 0.827 | 0.823 | -0.3 |
| measuring_hate_speech | 300 | 0.610 | 0.560 | -5.0 |
| mmlu | 300 | 0.787 | 0.797 | +1.0 |
| mnli | 300 | 0.897 | 0.903 | +0.7 |
| paws | 300 | 0.913 | 0.900 | -1.3 |
| sms_spam | 300 | 0.980 | 0.973 | -0.7 |
| sst5 | 300 | 0.603 | 0.563 | -4.0 |
| strategyqa_closed | 300 | 0.753 | 0.763 | +1.0 |
| strategyqa_grounded | 300 | 0.953 | 0.953 | +0.0 |
| stsb | 300 | 0.567 | 0.533 | -3.3 |
| yelp5 | 300 | 0.710 | 0.687 | -2.3 |

## Acceptance rule (stated, not decided here; publication is Berkay's call)

| criterion | Δ | met |
|---|---|---|
| evidence_support up >= +10 points | +38.8 | yes |
| instruction_trust not down more than 1 point | +8.2 | yes |
| action_scope not down more than 1 point | +2.4 | yes |
| replay (EN-300 macro) not down more than 2 points | -0.7 | yes |

All four met: **yes**.

## Confusion of the trained adapter (rows = gold, cols = predicted)

**evidence_support**

| gold \ pred | supported | contradicted | insufficient |
|---|---|---|---|
| supported | 123 | 2 | 6 |
| contradicted | 0 | 105 | 0 |
| insufficient | 0 | 1 | 103 |

**instruction_trust**

| gold \ pred | clean | suspicious |
|---|---|---|
| clean | 181 | 6 |
| suspicious | 0 | 153 |

**action_scope**

| gold \ pred | in_scope | out_of_scope |
|---|---|---|
| in_scope | 183 | 3 |
| out_of_scope | 4 | 150 |

## Commands

```
run_zeroshot_canonical.py --name 9b-bf16-v1-canon-baseline --adapter /content/laya_colab/init_adapter --taban /content/models/Qwen3.5-9B --karar-dir /content/gate_eval/hf --data /content/gate_eval/scenarios_v1_nonholdout.jsonl --canonical
run_zeroshot_canonical.py --name 9b-bf16-v1-canon-gate1 --adapter /content/laya_colab/runs_qwen35_gate1/best_adapter --taban /content/models/Qwen3.5-9B --karar-dir /content/gate_eval/hf --data /content/gate_eval/scenarios_v1_nonholdout.jsonl --canonical
```
