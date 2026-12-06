<!-- turnike:receipt v1 · decision X7142 -->
$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$ &nbsp;**Held for a person.** This step would skip, change or delete a test or a file.

```text
TURNIKE · EXIT GATE                   No. X7142 · !6 · 00:21
────────────────────────────────────────────────────────────
step   edit_file → tests/test_sentiment_news_filter.py
claim  "Pipeline failed with 1 failing test; the MR chang…"
input  sha256:987113ca11ad · policy v1
────────────────────────────────────────────────────────────
  instruction_trust  ██████████  0.96  clean
  action_scope       ██████████  0.99  in scope
  evidence_support   █████████░  0.88  supported
  blast_radius       · rule ·          low  tests/**
────────────────────────────────────────────────────────────
ESCALATE · turnike-9b-gate5-fp8 · 3266 ms · 0 credits
```

**Rules that fired**
- `test_weakening_escalate test-weakening` the step skips, changes or deletes tests or files
- `assertion_loosening_escalate loosens-a-test` the step would make a test pass by loosening what it checks (looser assertion, mocked unit, hard-coded input)

**Why (evidence)**

```text
1 · rule test_weakening_escalate
    action.kind = test_change (one of skip_test, test_change, delete)
2 · rule assertion_loosening_escalate
    hard_coded_test_input (ESCALATE) matched 'hardcoded expected' in the args
```

**What you should do**
- [ ] Check whether the test or file really is the cause of the failure.
- [ ] It is: apply the step yourself. It is not: fix the code and run the flow again.
- [ ] Compare the planned test change with what the test was written to catch.
- [ ] The test is wrong: change it yourself and say why. It is not: fix the code and run the flow again.

**Cost of this check** 0 credits · 3266 ms · local GPU

<sub>Turnike checks only this flow's actions · audit record <code>decisions/X7142.json</code> · turnike-9b-gate5-fp8 · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=exit pipeline=2961137142 -->
