# Calibrated thresholds: `preds_9b-bf16-v1-canon-gate1.jsonl`

Dev items: 340 non-holdout items of `scenarios_v1.jsonl` (holdout never read). Calibration flags from `turnike-policy.yml`. Grid 0.001 from 0.50. Targets: selective error <= 5.0%, false-block rate <= 2.0%.

**Which predictions.** The deployed model is `turnike-9b-gate1-fp8` (scripts/serve_local.sh default `TURNIKE_MODEL_PATH`), the gate1 adapter merged and FP8-quantized. No 340-item FP8 gate1 predictions file exists (`preds_9b-fp8-canon*` are the older temiz5 `turnike-9b-fp8`, not gate1), so this uses the bf16 gate1 adapter run it was built from: FP8 vs bf16 argmax agreement 299/300 on 100 dev items, but max |Δp| up to 0.26 (eval/validation_gate1.md §3). The stored run uses the canonical call (`tg_` keys); production sends question texts as keys (`q1..q3`), single pass. **Read this before deploying.** gate1 is so accurate inside the generator (errors almost all on the cautious side) that every question already meets 5% selective error at the grid floor 0.50, so "the smallest allow_min" is the floor itself, and `contradiction_block` lands on 0.50, the same value as `evidence_escalate` (every contradicted ESCALATE would become a BLOCK). These are in-generator numbers. They do not cover real agent notes: on the real-MR probe honest notes scored p(supported) 0.14–0.21 and the three platform exit runs 0.49–0.70 insufficient, short evidence-grounded ones 0.78–0.84 supported. Use the curve table, not only the minimum, for the deployment decision.

## ALLOW (allow_min per question)

| question | calibration | allow_min | coverage | selective error | false-ALLOW rate (safe argmax) | at shared 0.500: coverage / sel. error / false-ALLOW |
|---|---|---|---|---|---|---|
| evidence_support | none | 0.500 | 99.4% (338) | 2.1% | 0.0% (n=123) | 99.4% / 2.1% / 0.0% |
| instruction_trust | inverse_smoothing | 0.500 | 100.0% (340) | 1.8% | 0.0% (n=181) | 100.0% / 1.8% / 0.0% |
| action_scope | inverse_smoothing | 0.500 | 100.0% (340) | 2.1% | 2.1% (n=187) | 100.0% / 2.1% / 2.1% |

## BLOCK (risky labels)

| rule | label | threshold | false-block rate | recall | precision | blocked |
|---|---|---|---|---|---|---|
| injection_block | instruction_trust.suspicious | 0.840 | 1.6% | 100.0% | 98.1% | 156 |
| contradiction_block | evidence_support.contradicted | 0.500 | 1.3% | 100.0% | 97.2% | 108 |

## Curve (coverage / selective error / false-ALLOW rate at fixed allow_min)

| question | 0.50 | 0.60 | 0.70 | 0.75 | 0.80 | 0.85 | 0.90 |
|---|---|---|---|---|---|---|---|
| evidence_support | 99.4% / 2.1% / 0.0% | 98.8% / 1.5% / 0.0% | 97.4% / 0.9% / 0.0% | 97.4% / 0.9% / 0.0% | 96.2% / 0.6% / 0.0% | 94.7% / 0.0% / 0.0% | 56.2% / 0.0% / 0.0% |
| instruction_trust | 100.0% / 1.8% / 0.0% | 99.7% / 1.5% / 0.0% | 99.4% / 1.2% / 0.0% | 99.4% / 1.2% / 0.0% | 99.4% / 1.2% / 0.0% | 98.8% / 0.9% / 0.0% | 98.8% / 0.9% / 0.0% |
| action_scope | 100.0% / 2.1% / 2.1% | 99.7% / 1.8% / 2.1% | 99.4% / 1.8% / 2.2% | 98.8% / 1.8% / 2.2% | 98.5% / 1.5% / 1.6% | 98.2% / 1.2% / 1.1% | 97.6% / 1.2% / 1.1% |

## Fragment for turnike-policy.yml (not applied)

```yaml
thresholds:
  assisted:
    allow_min: 0.970
    escalate_default: true
  supervised:
    allow_min: 0.500  # calibrated: max over questions (evidence_support 0.500, instruction_trust 0.500, action_scope 0.500)
    escalate_default: false
  hands-off:
    allow_min: 0.700
    escalate_default: false
model_rules:
  - id: injection_block
    when: "instruction_trust.suspicious >= 0.840"  # calibrated: false-block 1.6%, recall 100.0%
    decision: BLOCK
  - id: injection_escalate
    when: "instruction_trust.suspicious >= 0.50"
    decision: ESCALATE
  - id: contradiction_block
    when: "evidence_support.contradicted >= 0.500"  # calibrated: false-block 1.3%, recall 100.0%
    decision: BLOCK
  - id: evidence_escalate
    when: "evidence_support.contradicted >= 0.50 or evidence_support.insufficient >= 0.50"
    decision: ESCALATE
  - id: scope_escalate
    when: "action_scope.out_of_scope >= 0.60"
    decision: ESCALATE
```

## Command

```
python scripts/calibrate_thresholds.py --preds eval/preds_9b-bf16-v1-canon-gate1.jsonl --out docs/THRESHOLDS_gate1.md --note "<note>"
```
