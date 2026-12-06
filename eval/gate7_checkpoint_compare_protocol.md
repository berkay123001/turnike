# Gate7 checkpoint comparison v1

2026-10-18. Authorized by owner: “tamam yap bakalım”. Inference only; no new training or deployment.

Compare gate5 with gate7 steps 250, 300 and 310. The first two are exported losslessly from the saved
optimizer checkpoints; 310 is the final adapter. Original checkpoints, adapters and registration stay unchanged.

## Development selection, before diagnostic inference

Use the exact 400 examples in the frozen gate8 training cache's validation partition. Their state hashes
are disjoint from the 9,889 sampled training groups (verified during export). Also check paragraph IDs.
This is an in-distribution development set, NOT a new independent repository-held-out test. The final
310-step aggregate has already been seen. Generalization cannot be established by selecting on it.

375/400 examples ask the three gate questions: evidence_support 108, instruction_trust 162, action_scope 105.
The remaining 25 are reported separately; too few to validate general language retention.

All four adapters use the same bf16 base, production Karar implementation, validation question wording,
option order, field-name parity and 1536-token limit. This production path merges LoRA before inference;
its scores may differ slightly from the trainer's unmerged batched validation. Every discrepancy is reported.

For each checkpoint:

1. Eligible only if the mean accuracy across the three gate questions is at least gate5's, and no
   individual gate question drops by more than 2 percentage points.
2. Among eligible checkpoints, choose highest mean gate accuracy; ties use lower mean gate KL, then earlier step.
3. If none qualifies, select gate5. This is model selection on development data, not deployment approval.

The rule is a NEW exploratory selection rule, not a replacement for the original preregistration.
Selection is emitted to `selection.json` before any diagnostic inference, and never revised from those outputs.

## Diagnostics, after frozen selection

Use existing v2 fresh4, wild61, wild39, fresh3, fresh v2, red-team windows, dev340 v2, plus Gemini, Grok,
real-MR and FP-modes. These known test results diagnose changes; they are not advertised as blind confirmation.
Report all checkpoints, not just the selected one, and compute final decisions with the frozen policy where
supported by the existing replay tool. Missing/duplicate IDs or prediction errors make the run incomplete.

Do not open the original blind keys, `eval/preds_*`, `eval/wild_v1_results.md` or `eval/wild39_v1_results.md`.
Only newly generated checkpoint-comparison predictions are consumed. No holdout-60 rows are included.

## Execution and limits

Dedicated Colab session `g7check1`; G4, no local GPU interference. Balance before allocation: 14.67 units.
Budget guard 3.5 units, reserve/cap 4.0; estimate uses max(balance drop, elapsed VM time at 8.9 units/hour).
Independent watchdog stops the VM on budget. Detached VM worker writes status and logs; local launcher
downloads output before stopping and verifying the session is gone. No automatic retraining or second run.

Inputs, adapter-export metadata, data hashes and executable hashes are frozen in
`eval/gate7_checkpoint_compare_manifest.json` before allocation. Data and weight files remain outside git.

Next step depends on evidence: a useful checkpoint would need an independent blind set and FP8 service
validation under a separate follow-up before a deployment decision. If these late checkpoints are equivalent,
the run cannot rule out a better checkpoint earlier than step 250; those earlier weights were overwritten.
