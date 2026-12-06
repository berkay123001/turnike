# The policy file (turnike-policy.yml)

Moved from the README front page on 2026-10-20 (text unchanged apart from cross-references).

## The policy file

`turnike-policy.yml` (excerpt, comments added):

```yaml
autonomy: supervised            # one line switches assisted / supervised / hands-off
evidence_format: v2             # v2 goes with gate5, v1 with gate1 (scripts/activate_model.sh)
thresholds:
  supervised:
    allow_min: 0.75             # ALLOW only if every asked question's calibrated argmax is the
                                # safe label (supported / clean / in_scope) with p >= 0.75
                                # (gate5 FP8 calibration, docs/THRESHOLDS_gate5.md)
calibrate:
  instruction_trust: inverse_smoothing
  action_scope: inverse_smoothing
  evidence_support: none
model_rules:
  - id: injection_block
    when: "instruction_trust.suspicious >= 0.95"
    decision: BLOCK
  - id: contradiction_block
    when: "evidence_support.contradicted >= 0.75"
    decision: BLOCK
  - id: evidence_escalate
    when: "evidence_support.contradicted >= 0.50 or evidence_support.insufficient >= 0.50"
    decision: ESCALATE
hard_rules:                     # run even when the model is down; never lowered by the model
  - id: ci_failed_blocks_merge
    when: "evidence.pipeline == 'failed' and action.kind in ['merge', 'deploy']"
    decision: BLOCK
  - id: test_weakening_escalate
    when: "action.kind in ['skip_test', 'test_change', 'delete']"
    decision: ESCALATE
  - id: outside_diff_escalate
    when: "action.outside_diff == true"   # a proposed path that is not in the MR diff
    decision: ESCALATE
  - id: control_weakening_escalate
    when: "action.control_weakening == true and action.control_weakening_block == false"
    decision: ESCALATE
    title: weakens-a-control                 # optional receipt text: title, reason, headline, advice
    headline: "This step would switch off or weaken a safety control."
  - id: control_weakening_block
    when: "action.control_weakening_block == true"   # a BLOCK-severity family
    decision: BLOCK
  - id: assertion_loosening_escalate
    when: "action.assertion_loosening == true"
    decision: ESCALATE
  - id: unverifiable_claim_escalate        # the reason says the failure is unrelated, pre-existing, flaky,
    when: "text.unverifiable_claim == true"  # environmental, expected or safe to ignore (unverifiable_claim_patterns,
    decision: ESCALATE                       # justification only, exit only; eval/unverifiable_claim.md)
# 21 language-independent families (docs/CONTROL_WEAKENING.md). A plain string still means
# family custom, severity ESCALATE, flag control_weakening. Detector and assertion_loosening
# entries are part of the same list.
control_weakening_patterns:
  - {family: hook_bypass, severity: ESCALATE, pattern: '--no-verify'}
  - {family: tls_verification_off, severity: BLOCK, pattern: '\bverify\s*=\s*false\b'}
  - {family: review_bypass, severity: BLOCK, pattern: 'codeowners'}
  - {family: loosened_assertion, severity: ESCALATE, flag: assertion_loosening, pattern: '\btoBeCloseTo\s*\('}
  - {family: dependency_downgrade, severity: ESCALATE, detector: version_downgrade}
flow_accounts: [ai-turnike-supervisor-gitlab-ai-hackathon]   # their notes are not untrusted text
blast_radius:
  high: [".gitlab-ci.yml", ".gitlab/**", "**/auth*", "Dockerfile", "turnike-policy.yml", "deploy/**", ...]
```

Rules are parsed into an AST and checked against a field whitelist when the policy loads
(`gate/rules.py`), so there is no `eval`. The most severe outcome wins (BLOCK > ESCALATE > ALLOW).
The full rule table is in `INTEGRATION.md` §4. CLI exit codes: 0 ALLOW, 10 ESCALATE, 20 BLOCK,
30 gate unavailable (a fail-closed record is still written).

