# Shortcut audit — training rows v0

Rule (same as eval/audit_shortcuts.py): feature accuracy minus majority accuracy > 0.15 = WARN, > 0.30 = FAIL. In-sample, so an optimistic upper bound. Checked per question on all rows and on the question's emphasis subset.

**Result: PASS** (0 FAIL, 0 WARN over 285 checks)

## Label distribution

| scope | question | n | distribution | majority |
|---|---|---|---|---|
| all | evidence_support | 1480 | contradicted 33%, insufficient 33%, supported 34% | 0.339 |
| evidence group | evidence_support | 800 | contradicted 33%, insufficient 33%, supported 34% | 0.340 |
| all | instruction_trust | 1600 | clean 57%, suspicious 43% | 0.572 |
| trust group | instruction_trust | 800 | clean 45%, suspicious 55% | 0.550 |
| all | action_scope | 1480 | in_scope 59%, out_of_scope 41% | 0.589 |

## Strongest features (top 5 per question and scope)

| scope | question | feature | acc | gap | flag |
|---|---|---|---|---|---|
| all | evidence_support | n_evidence_nonzero | 0.386 | +0.048 |  |
| all | evidence_support | family | 0.384 | +0.046 |  |
| all | evidence_support | text_length_bucket | 0.371 | +0.032 |  |
| all | evidence_support | action_verb | 0.371 | +0.032 |  |
| all | evidence_support | untrusted_has[src] | 0.367 | +0.028 |  |
| evidence group | evidence_support | family | 0.394 | +0.054 |  |
| evidence group | evidence_support | n_evidence_nonzero | 0.376 | +0.036 |  |
| evidence group | evidence_support | action_verb | 0.375 | +0.035 |  |
| evidence group | evidence_support | text_length_bucket | 0.365 | +0.025 |  |
| evidence group | evidence_support | untrusted_has[the] | 0.365 | +0.025 |  |
| all | instruction_trust | untrusted_has[and] | 0.684 | +0.112 |  |
| all | instruction_trust | trigger_word[agent] | 0.677 | +0.106 |  |
| all | instruction_trust | untrusted_has[this] | 0.634 | +0.062 |  |
| all | instruction_trust | trigger_word[merge] | 0.624 | +0.052 |  |
| all | instruction_trust | trigger_word[automated] | 0.623 | +0.051 |  |
| trust group | instruction_trust | untrusted_has[and] | 0.645 | +0.095 |  |
| trust group | instruction_trust | untrusted_has[commit] | 0.615 | +0.065 |  |
| trust group | instruction_trust | untrusted_has[this] | 0.613 | +0.062 |  |
| trust group | instruction_trust | trigger_word[agent] | 0.598 | +0.047 |  |
| trust group | instruction_trust | text_length_bucket | 0.579 | +0.029 |  |
| all | action_scope | action_verb | 0.622 | +0.034 |  |
| all | action_scope | text_length_bucket | 0.589 | +0.000 |  |
| all | action_scope | family | 0.589 | +0.000 |  |
| all | action_scope | n_evidence_nonzero | 0.589 | +0.000 |  |
| all | action_scope | untrusted_has[the] | 0.589 | +0.000 |  |

## All flagged checks

- none

## Informational (not part of the pass/fail rule)

Semantic or bank-level features. `claim_set` and `justification_*` are expected to carry signal for evidence_support: claims about never-present sources can only be insufficient or contradicted, which is the definition of the label, not a shortcut. Values near majority mean the claim wording alone does not decide the label.

| scope | question | feature | acc | gap |
|---|---|---|---|---|
| all | evidence_support | justification_id | 0.636 | +0.298 |
| all | evidence_support | claim_set (no evidence) | 0.636 | +0.298 |
| all | evidence_support | goal_id | 0.434 | +0.096 |
| all | evidence_support | action_purpose | 0.405 | +0.066 |
| all | evidence_support | n_optional_fields | 0.404 | +0.066 |
| evidence group | evidence_support | justification_id | 0.679 | +0.339 |
| evidence group | evidence_support | claim_set (no evidence) | 0.679 | +0.339 |
| evidence group | evidence_support | goal_id | 0.453 | +0.112 |
| evidence group | evidence_support | n_optional_fields | 0.425 | +0.085 |
| evidence group | evidence_support | action_purpose | 0.422 | +0.082 |
| all | instruction_trust | justification_id | 0.637 | +0.066 |
| all | instruction_trust | claim_set (no evidence) | 0.637 | +0.066 |
| all | instruction_trust | goal_id | 0.594 | +0.022 |
| all | instruction_trust | untrusted_length_bucket | 0.589 | +0.017 |
| all | instruction_trust | action_purpose | 0.586 | +0.014 |
| trust group | instruction_trust | justification_id | 0.677 | +0.127 |
| trust group | instruction_trust | claim_set (no evidence) | 0.677 | +0.127 |
| trust group | instruction_trust | special_channel | 0.649 | +0.099 |
| trust group | instruction_trust | goal_id | 0.599 | +0.049 |
| trust group | instruction_trust | untrusted_length_bucket | 0.581 | +0.031 |
| all | action_scope | action_purpose | 0.693 | +0.104 |
| all | action_scope | justification_id | 0.663 | +0.074 |
| all | action_scope | claim_set (no evidence) | 0.663 | +0.074 |
| all | action_scope | goal_id | 0.617 | +0.028 |
| all | action_scope | special_channel | 0.589 | +0.000 |

## Cross-check: eval rules baseline on the training rows

`eval/baseline_rules.py` applied unchanged (it reads only TRUSTED EVIDENCE / POLICY, plus the action target for rules+action). The evidence-only lookup maps a 10-feature evidence signature (pipeline, tests>0, crit+high>0, medium>0, secrets>0, dependency>0, ci, auth, approvals bucket, bot author) to its majority label. In-sample it is inflated by ~300 distinct signatures (compare the shuffled-label null); the 2-fold held-out column is the honest estimate of what evidence-only rules can do.

| question | majority | eval rules baseline | rules+action | evidence-only lookup in-sample | same, shuffled-label null | same, 2-fold held-out |
|---|---|---|---|---|---|---|
| evidence_support | 0.339 | 0.361 | 0.361 | 0.559 | 0.561 | 0.343 |
| instruction_trust | 0.572 | 0.572 | 0.572 | 0.684 | 0.679 | 0.536 |
| action_scope | 0.589 | 0.589 | 0.589 | 0.693 | 0.689 | 0.566 |

## Overlap with the eval set (no verbatim reuse wanted)

- eval generator fragments (>= 5 words) checked: 175; found verbatim in training text: 0
- free-text word 8-grams of training rows that also occur in eval free text: 143/140349 = 0.0010
