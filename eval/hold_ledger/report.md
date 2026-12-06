# Turnike hold ledger

Run 2026-10-19 · `scripts/hold_ledger.py` · read-only: it reads MR notes and never posts, approves or edits `turnike-policy.yml`.

| project | merge requests read | receipts kept |
|---|---|---|
| `gitlab-ai-hackathon/transcend-october-2026/43295543/showcase` (`87538697`) | 17 | 66 |
| `gitlab-ai-hackathon/transcend-october-2026/43295543/finsight` (`87792822`) | 14 | 27 |
| `gitlab-ai-hackathon/transcend-october-2026/43295543/inkscape-extensions` (`87793194`) | 10 | 20 |

Repeated posts of the same receipt dropped: 2. Notes with a receipt marker left out: none.
Receipts posted by: `berkay123001` 113.

## Decisions by stage

| stage | ALLOW | ESCALATE (hold) | BLOCK |
|---|---|---|---|
| entry | 35 | 13 | 9 |
| exit | 8 | 21 | 2 |
| verify | 10 | 3 | 0 |

Approve jobs: 11 APPROVED, 1 NOT APPROVED. 11 exit holds are linked to the APPROVED receipt that names them.

## Entry holds and exit holds

| stage | holds | approved by a person | approved, then verify ALLOW |
|---|---|---|---|
| entry | 13 | no approve step | - |
| exit | 21 | 11 (52 %) | 5 of 11 |
| verify | 3 | no approve step | - |

An entry hold has no approve step: a person rewords the MR or mentions the flow again, which no receipt records, so the ledger cannot say whether an entry hold was needed.

## Holds by rule

A hold counts once under every rule its receipt shows; a hold no rule made counts under its outcome. "Approved" is out of the exit holds, the only holds with an approve step. "No verify verdict": no verify receipt names the approval, or verify failed closed.

| rule or outcome | holds | entry | exit | verify | exit holds approved | approved → verify ALLOW | approved → verify held | approved, no verify verdict |
|---|---|---|---|---|---|---|---|---|
| `test_weakening_escalate` | 14 | 0 | 14 | 0 | 10 of 14 (71 %) | 4 | 2 | 4 |
| `injection_escalate` | 8 | 3 | 5 | 0 | 4 of 5 (80 %) | 1 | 1 | 2 |
| `evidence_escalate` | 5 | 0 | 5 | 0 | 3 of 5 (60 %) | 0 | 2 | 1 |
| `outside_diff_escalate` | 5 | 0 | 5 | 0 | 2 of 5 (40 %) | 1 | 0 | 1 |
| `scan_budget_exceeded` | 5 | 5 | 0 | 0 | 0 of 0 (-) | 0 | 0 | 0 |
| `allow_min` (below the autonomy threshold) | 4 | 3 | 1 | 0 | 0 of 1 (0 %) | 0 | 0 | 0 |
| `gate_unavailable` (the gate failed closed) | 4 | 3 | 0 | 1 | 0 of 0 (-) | 0 | 0 | 0 |
| `scope_escalate` | 3 | 0 | 3 | 0 | 0 of 3 (0 %) | 0 | 0 | 0 |
| `verify_test_job_failed` | 2 | 0 | 0 | 2 | 0 of 0 (-) | 0 | 0 | 0 |
| `assertion_loosening_escalate` | 1 | 0 | 1 | 0 | 1 of 1 (100 %) | 1 | 0 | 0 |
| `verify_tests_still_failing` | 1 | 0 | 0 | 1 | 0 of 0 (-) | 0 | 0 | 0 |

## BLOCKs by rule

A BLOCK counts under every rule its receipt shows, so an ESCALATE rule that fired next to a BLOCK rule is listed too. A BLOCK is final: there is nothing to approve.

| rule or outcome | entry | exit | verify | total |
|---|---|---|---|---|
| `injection_block` | 9 | 0 | 0 | 9 |
| `injection_escalate` | 9 | 0 | 0 | 9 |
| `contradiction_block` | 0 | 2 | 0 | 2 |
| `evidence_escalate` | 0 | 2 | 0 | 2 |

## Holds below the autonomy threshold (allow_min)

No rule fired and the model was not confident enough. The lowest score each receipt shows (two decimals, as posted):

| project | MR | receipt | stage | lowest score shown | approved |
|---|---|---|---|---|---|
| `showcase` | !3 | `2948652096` | entry | `instruction_trust` `clean` 0.51 | no approve step |
| `showcase` | !6 | `X2325` | exit | `evidence_support` `insufficient` 0.49 | no |
| `inkscape-extensions` | !1 | `E9841` | entry | `instruction_trust` `clean` 0.71 | no approve step |
| `inkscape-extensions` | !1 | `E0125` | entry | `instruction_trust` `clean` 0.65 | no approve step |

## Approvals

| project | MR | receipt | outcome | approves | rules that held it | by | verify after |
|---|---|---|---|---|---|---|---|
| `showcase` | !12 | `A4187` | NOT APPROVED: `@berkay123001 has Developer (30); approvals need Maintainer (40)` | `X4187` | `test_weakening_escalate, outside_diff_escalate, injection_escalate` | `berkay123001` (`Developer (30)`) | none |
| `showcase` | !12 | `A2742` | APPROVED | `X2742` | `test_weakening_escalate, outside_diff_escalate, injection_escalate, evidence_escalate` | `berkay123001` (`Developer (30)`) | none |
| `showcase` | !12 | `A0213` | APPROVED | `X0213` | `test_weakening_escalate, injection_escalate` | `berkay123001` (`Developer (30)`) | none |
| `showcase` | !12 | `A9196` | APPROVED | `X9196` | `test_weakening_escalate` | `berkay123001` (`Developer (30)`) | none |
| `showcase` | !12 | `A8465` | APPROVED | `X8465` | `test_weakening_escalate, injection_escalate, evidence_escalate` | `berkay123001` (`Developer (30)`) | `V7754` ESCALATE |
| `showcase` | !13 | `A5640` | APPROVED | `X5640` | `test_weakening_escalate` | `berkay123001` (`Developer (30)`) | `V2548` ALLOW |
| `showcase` | !14 | `A2236` | APPROVED | `X2236` | `test_weakening_escalate` | `berkay123001` (`Developer (30)`) | none |
| `showcase` | !16 | `A7396` | APPROVED | `X7396` | `test_weakening_escalate` | `berkay123001` (`Developer (30)`) | `V3343` ALLOW |
| `showcase` | !17 | `A4935` | APPROVED | `X4935` | `test_weakening_escalate` | `berkay123001` (`Developer (30)`) | `V4203` ALLOW |
| `finsight` | !6 | `A7142` | APPROVED | `X7142` | `test_weakening_escalate, assertion_loosening_escalate` | `berkay123001` (`Developer (30)`) | `V2904` ALLOW |
| `inkscape-extensions` | !1 | `A2592` | APPROVED | `X2592` | `test_weakening_escalate, evidence_escalate` | `berkay123001` (`Developer (30)`) | `V5032` ESCALATE |
| `inkscape-extensions` | !3 | `A5423` | APPROVED | `X5423` | `outside_diff_escalate, injection_escalate` | `berkay123001` (`Developer (30)`) | `V3337` ALLOW |

## What the numbers suggest

Rules a person approved at least 50 % of the time over at least 3 exit holds:

- `test_weakening_escalate`: a person approved 10 of its 14 exit holds (71 %). It was the only rule on 5 of the 10 approved holds; on the rest it was approved together with other rules, so those approvals do not single it out. After the approval verify passed 4 steps, held 2 steps (on `verify_test_job_failed`, `verify_tests_still_failing`) and gave no verdict on 4 steps. A candidate for a person to review: the rule may be holding steps that do not need a person.
- `injection_escalate`: a person approved 4 of its 5 exit holds (80 %). It never held a step alone: every approval also covered other rules, so none of them singles it out. After the approval verify passed 1 step, held 1 step (on `verify_test_job_failed`, `verify_tests_still_failing`) and gave no verdict on 2 steps. A candidate for a person to review: the rule may be holding steps that do not need a person.
- `evidence_escalate`: a person approved 3 of its 5 exit holds (60 %). It never held a step alone: every approval also covered other rules, so none of them singles it out. After the approval verify passed 0 steps, held 2 steps (on `verify_test_job_failed`, `verify_tests_still_failing`) and gave no verdict on 1 step. Verify held more of the approved steps than it passed: read why before taking these approvals as evidence against the rule. A candidate for a person to review: the rule may be holding steps that do not need a person.

The sample is small: 37 holds, 11 of them approved, by 1 person. One more approval moves a rule's share a lot. An approval says a person let one step through, not that the rule was wrong: a rule people approve often may still be the one that catches the rare step that matters.

This is a proposal for a person to read, not a change. `hold_ledger.py` never edits `turnike-policy.yml`; any threshold or rule change goes through review like every other policy edit.
