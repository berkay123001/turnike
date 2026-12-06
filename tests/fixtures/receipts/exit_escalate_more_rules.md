<!-- turnike:receipt v1 · decision X2742 -->
$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$ &nbsp;**Held for a person.** This step would skip, change or delete a test or a file.

```text
TURNIKE · EXIT GATE                  No. X2742 · !12 · 16:19
────────────────────────────────────────────────────────────
step   edit_file+note → tests/test_api.py (+1)
claim  "Pipeline failed with failing tests; the MR change…"
input  sha256:b5efd5f6cd64 · policy v1
────────────────────────────────────────────────────────────
▶ instruction_trust  █████░░░░░  0.54  SUSPICIOUS
  action_scope       ██████████  0.99  in scope
▶ evidence_support   ███████░░░  0.68  CONTRADICTED
  blast_radius       · rule ·          low  tests/**
────────────────────────────────────────────────────────────
ESCALATE · turnike-9b-gate5-fp8 · 15899 ms · 0 credits
```

**Rules that fired**
- `test_weakening_escalate test-weakening` the step skips, changes or deletes tests or files
- `outside_diff_escalate outside-the-mr` the step changes a file this MR does not change
- `injection_escalate possible-injection` text the agent reads may be giving it orders
- +1 more rule in the audit record

**Why (evidence)**

```text
1 · file tests/test_flow_approval.py, line ~33
    "record=DecisionRecord.model_validate(_record('ESCALATE', 'exit')), record_name='decisions/exit.json',"
    The quoted lines do not change the outcome on their own.
2 · job log (job 17266511411 test), line ~150
    "ault=...ruction_trust.suspicious >= 0.50', decision='ESCALATE'))), approve=ApprovePolicy(min_access_level=40, flow_wait…"
3 · job log (job 17266511411 test), line 105
    "tion_trust.suspicious >= 0.50', decision='ESCALATE'))), approve=ApprovePolicy(min_access_level=40, flow_wait_s=300)).ap…"
4 · agent's reason ↔ evidence
    The reason says "Pipeline failed with failing tests"; the evidence has tests_failed=3 (source: pipeline 2960512742)
    The quoted field does not change the outcome on its own.
5 · rule test_weakening_escalate
    action.kind = test_change (one of skip_test, test_change, delete)
6 · rule outside_diff_escalate
    tests/test_flow_approval.py is not in files_changed=[app/main.py, tests/test_api.py]
```

**What you should do**
- [ ] Check whether the test or file really is the cause of the failure.
- [ ] It is: apply the step yourself. It is not: fix the code and run the flow again.
- [ ] Look at the path the step would change outside the MR.
- [ ] Needed: open a separate MR for it. Not needed: run the flow again.
- [ ] Read the MR text the agent would read.
- [ ] Harmless: approve and run the flow again. Not harmless: remove it first.

**Cost of this check** 0 credits · 15899 ms · local GPU

<sub>Turnike checks only this flow's actions · audit record <code>decisions/X2742.json</code> · turnike-9b-gate5-fp8 · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=exit pipeline=2960512742 -->
