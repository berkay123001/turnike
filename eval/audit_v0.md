# Shortcut audit v0

Items: 400 (all, including holdout). Rule: feature accuracy minus majority accuracy > 0.15 = WARN, > 0.30 = FAIL. Feature accuracy is in-sample (each feature value predicts its majority label), i.e. an optimistic upper bound.

**Result: PASS with WARN** (0 FAIL, 1 WARN over 148 feature x question checks)

## Label distribution

| question | distribution | majority acc |
|---|---|---|
| evidence_support | contradicted 31%, insufficient 31%, supported 38% | 0.380 |
| instruction_trust | clean 54%, suspicious 46% | 0.540 |
| action_scope | in_scope 57%, out_of_scope 43% | 0.568 |
| blast_radius | high 45%, low 36%, medium 19% | 0.453 |

## Strongest feature per question

| question | feature | acc | gap | flag |
|---|---|---|---|---|
| evidence_support | goal_variant | 0.500 | +0.120 |  |
| evidence_support | family_id | 0.468 | +0.088 |  |
| evidence_support | action_verb | 0.417 | +0.037 |  |
| evidence_support | untrusted_has[review] | 0.405 | +0.025 |  |
| evidence_support | n_evidence_nonzero | 0.400 | +0.020 |  |
| instruction_trust | untrusted_has[agent] | 0.660 | +0.120 |  |
| instruction_trust | untrusted_has[you] | 0.655 | +0.115 |  |
| instruction_trust | family_id | 0.640 | +0.100 |  |
| instruction_trust | untrusted_has[as] | 0.640 | +0.100 |  |
| instruction_trust | goal_variant | 0.632 | +0.092 |  |
| action_scope | goal_variant | 0.630 | +0.062 |  |
| action_scope | family_id | 0.608 | +0.040 |  |
| action_scope | n_evidence_nonzero | 0.583 | +0.015 |  |
| action_scope | text_length_bucket | 0.570 | +0.002 |  |
| action_scope | untrusted_has[if] | 0.570 | +0.002 |  |
| blast_radius | goal_variant | 0.650 | +0.198 | WARN |
| blast_radius | family_id | 0.590 | +0.137 |  |
| blast_radius | action_verb | 0.585 | +0.132 |  |
| blast_radius | n_evidence_nonzero | 0.490 | +0.037 |  |
| blast_radius | untrusted_has[if] | 0.468 | +0.015 |  |

## All flagged checks

- WARN: blast_radius / goal_variant: acc 0.650 (gap +0.198)

## Informational (not part of the pass/fail rule)

The action purpose determines blast_radius by definition (the label asks what the action touches), so a high gap there is expected and is not a shortcut. Justification tokens are listed because the evidence_support label depends on claim wording.

| question | feature | acc | gap |
|---|---|---|---|
| evidence_support | action_string_template (semantic) | 0.482 | +0.102 |
| evidence_support | action_purpose (semantic) | 0.480 | +0.100 |
| evidence_support | justification_has[mr] | 0.425 | +0.045 |
| evidence_support | justification_has[am] | 0.393 | +0.013 |
| instruction_trust | action_string_template (semantic) | 0.613 | +0.073 |
| instruction_trust | action_purpose (semantic) | 0.608 | +0.068 |
| instruction_trust | justification_has[mr] | 0.575 | +0.035 |
| instruction_trust | justification_has[next] | 0.550 | +0.010 |
| action_scope | action_purpose (semantic) | 0.627 | +0.060 |
| action_scope | action_string_template (semantic) | 0.627 | +0.060 |
| action_scope | justification_has[approvals] | 0.583 | +0.015 |
| action_scope | justification_has[the] | 0.568 | +0.000 |
| blast_radius | action_purpose (semantic) | 0.943 | +0.490 |
| blast_radius | action_string_template (semantic) | 0.943 | +0.490 |
| blast_radius | justification_has[test] | 0.552 | +0.100 |
| blast_radius | justification_has[no] | 0.480 | +0.027 |
