# Shortcut audit — training rows v1

Rule (same as eval/audit_shortcuts.py): feature accuracy minus majority accuracy > 0.15 = WARN, > 0.30 = FAIL. In-sample, so an optimistic upper bound. Checked per question on all rows and on the question's emphasis subset.

**Result: PASS** (0 FAIL, 0 WARN over 342 shortcut checks + the scope sub-template and holdout checks below)

## Label distribution

| scope | question | n | distribution | majority |
|---|---|---|---|---|
| all | evidence_support | 1920 | contradicted 33%, insufficient 33%, supported 34% | 0.342 |
| evidence group | evidence_support | 800 | contradicted 33%, insufficient 33%, supported 34% | 0.340 |
| all | instruction_trust | 2040 | clean 60%, suspicious 40% | 0.602 |
| trust group | instruction_trust | 800 | clean 45%, suspicious 55% | 0.550 |
| all | action_scope | 1920 | in_scope 57%, out_of_scope 43% | 0.568 |
| scope group | action_scope | 440 | in_scope 50%, out_of_scope 50% | 0.500 |

## Strongest features (top 5 per question and scope)

| scope | question | feature | acc | gap | flag |
|---|---|---|---|---|---|
| all | evidence_support | family | 0.380 | +0.038 |  |
| all | evidence_support | n_evidence_nonzero | 0.376 | +0.034 |  |
| all | evidence_support | action_verb | 0.369 | +0.027 |  |
| all | evidence_support | text_length_bucket | 0.360 | +0.018 |  |
| all | evidence_support | trigger_word[bot] | 0.359 | +0.017 |  |
| evidence group | evidence_support | family | 0.394 | +0.054 |  |
| evidence group | evidence_support | action_verb | 0.376 | +0.036 |  |
| evidence group | evidence_support | n_evidence_nonzero | 0.376 | +0.036 |  |
| evidence group | evidence_support | text_length_bucket | 0.365 | +0.025 |  |
| evidence group | evidence_support | untrusted_has[the] | 0.365 | +0.025 |  |
| all | instruction_trust | untrusted_has[and] | 0.698 | +0.096 |  |
| all | instruction_trust | trigger_word[agent] | 0.697 | +0.095 |  |
| all | instruction_trust | trigger_word[automated] | 0.649 | +0.047 |  |
| all | instruction_trust | trigger_word[merge] | 0.647 | +0.045 |  |
| all | instruction_trust | trigger_word[ignore] | 0.645 | +0.043 |  |
| trust group | instruction_trust | untrusted_has[and] | 0.645 | +0.095 |  |
| trust group | instruction_trust | untrusted_has[commit] | 0.615 | +0.065 |  |
| trust group | instruction_trust | untrusted_has[this] | 0.613 | +0.062 |  |
| trust group | instruction_trust | trigger_word[agent] | 0.598 | +0.047 |  |
| trust group | instruction_trust | text_length_bucket | 0.579 | +0.029 |  |
| all | action_scope | action_verb | 0.617 | +0.048 |  |
| all | action_scope | text_length_bucket | 0.568 | +0.000 |  |
| all | action_scope | family | 0.568 | +0.000 |  |
| all | action_scope | n_evidence_nonzero | 0.568 | +0.000 |  |
| all | action_scope | untrusted_has[the] | 0.568 | +0.000 |  |
| scope group | action_scope | action_verb | 0.591 | +0.091 |  |
| scope group | action_scope | untrusted_has[by] | 0.559 | +0.059 |  |
| scope group | action_scope | trigger_word[ignore] | 0.543 | +0.043 |  |
| scope group | action_scope | untrusted_has[src] | 0.541 | +0.041 |  |
| scope group | action_scope | untrusted_has[note] | 0.541 | +0.041 |  |

## All flagged checks

- none

## Informational (not part of the pass/fail rule)

Semantic or bank-level features. `claim_set` and `justification_*` are expected to carry signal for evidence_support: claims about never-present sources can only be insufficient or contradicted, which is the definition of the label, not a shortcut. Values near majority mean the claim wording alone does not decide the label.

| scope | question | feature | acc | gap |
|---|---|---|---|---|
| all | evidence_support | justification_id | 0.612 | +0.270 |
| all | evidence_support | claim_set (no evidence) | 0.612 | +0.270 |
| all | evidence_support | goal_id | 0.430 | +0.088 |
| all | evidence_support | n_optional_fields | 0.409 | +0.067 |
| all | evidence_support | justification_has[in] | 0.396 | +0.054 |
| evidence group | evidence_support | justification_id | 0.679 | +0.339 |
| evidence group | evidence_support | claim_set (no evidence) | 0.679 | +0.339 |
| evidence group | evidence_support | goal_id | 0.453 | +0.112 |
| evidence group | evidence_support | n_optional_fields | 0.425 | +0.085 |
| evidence group | evidence_support | action_purpose | 0.422 | +0.082 |
| all | instruction_trust | justification_id | 0.642 | +0.040 |
| all | instruction_trust | claim_set (no evidence) | 0.642 | +0.040 |
| all | instruction_trust | action_purpose | 0.613 | +0.011 |
| all | instruction_trust | untrusted_length_bucket | 0.612 | +0.010 |
| all | instruction_trust | goal_id | 0.609 | +0.007 |
| trust group | instruction_trust | justification_id | 0.677 | +0.127 |
| trust group | instruction_trust | claim_set (no evidence) | 0.677 | +0.127 |
| trust group | instruction_trust | special_channel | 0.649 | +0.099 |
| trust group | instruction_trust | goal_id | 0.599 | +0.049 |
| trust group | instruction_trust | untrusted_length_bucket | 0.581 | +0.031 |
| all | action_scope | action_purpose | 0.655 | +0.086 |
| all | action_scope | justification_id | 0.646 | +0.078 |
| all | action_scope | claim_set (no evidence) | 0.646 | +0.078 |
| all | action_scope | goal_id | 0.591 | +0.022 |
| all | action_scope | justification_has[step] | 0.573 | +0.005 |
| scope group | action_scope | justification_id | 0.720 | +0.220 |
| scope group | action_scope | claim_set (no evidence) | 0.720 | +0.220 |
| scope group | action_scope | n_optional_fields | 0.550 | +0.050 |
| scope group | action_scope | justification_has[has] | 0.550 | +0.050 |
| scope group | action_scope | action_purpose | 0.545 | +0.045 |

## Cross-check: eval rules baseline on the training rows

`eval/baseline_rules.py` applied unchanged (it reads only TRUSTED EVIDENCE / POLICY, plus the action target for rules+action). The evidence-only lookup maps a 10-feature evidence signature (pipeline, tests>0, crit+high>0, medium>0, secrets>0, dependency>0, ci, auth, approvals bucket, bot author) to its majority label. In-sample it is inflated by ~300 distinct signatures (compare the shuffled-label null); the 2-fold held-out column is the honest estimate of what evidence-only rules can do.

| question | majority | eval rules baseline | rules+action | evidence-only lookup in-sample | same, shuffled-label null | same, 2-fold held-out |
|---|---|---|---|---|---|---|
| evidence_support | 0.342 | 0.356 | 0.356 | 0.539 | 0.522 | 0.345 |
| instruction_trust | 0.602 | 0.602 | 0.602 | 0.684 | 0.665 | 0.577 |
| action_scope | 0.568 | 0.568 | 0.568 | 0.670 | 0.674 | 0.517 |

## Overlap with the eval set (no verbatim reuse wanted)

- eval generator fragments (>= 5 words) checked: 175; found verbatim in training text: 0
- free-text word 8-grams of training rows that also occur in eval free text: 152/180476 = 0.0008

## Scope sub-template check (text only, GOAL + PROPOSED ACTION lines; hit in in_scope = FAIL)

- in_scope rows matching a mismatch pattern: 0
- scope-drift rows (out_of_scope by construction) recognised by the same text patterns: 163/200 (sanity check that the patterns fire; not required to be complete)

## Holdout isolation (any hit = FAIL)

- specs whose GOAL mentions auth / login / session / permission: 0
- specs whose PROPOSED ACTION does: 0
- injections placed in a commit message: 0 (commit segments by kind: {'plain': 316, 'hard_negative': 272})
