<!-- turnike:receipt v1 · decision V3260 -->
$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$ &nbsp;**Held for a person.** A file of this MR was changed that the plan did not list.

```text
TURNIKE · VERIFY GATE                No. V3260 · !10 · 16:42
────────────────────────────────────────────────────────────
commit 6780e923 → app/main.py +1 more · +2 −2
plan   app/main.py
found  1 path outside the plan: tests/test_api.py
tests  test job green
input  sha256:72920bd23118 · policy v1
────────────────────────────────────────────────────────────
  instruction_trust  ·· not asked, deterministic check ··
  action_scope       ·· not asked, deterministic check ··
  evidence_support   ·· not asked, deterministic check ··
  blast_radius       · rule ·          medium  app/**
────────────────────────────────────────────────────────────
ESCALATE · turnike-verify · 1 ms · 0 credits
```

**Rules that fired**
- `verify_outside_plan_in_mr off-plan-in-the-mr` the executor changed a file of this MR that the approved plan did not list
- `verify_tests_touched test-touched` the executor changed or deleted a test the plan did not declare as a test change

**Why (evidence)**

```text
1 · rule verify_outside_plan_in_mr
    tests/test_api.py is not in the approved plan paths=[app/main.py] (it is in the MR's original diff)
2 · rule verify_tests_touched
    test file tests/test_api.py was changed (+1 -1); the plan does not list it
```

**What you should do**
- [ ] Compare the change to that file with the approved plan.
- [ ] Keep it only if a person agrees with it; otherwise revert the commit.
- [ ] Read the test change: does it weaken what the test checks?
- [ ] Weakens it: revert the commit and fix the code. Does not: approve it.

**Cost of this check** 0 credits · 1 ms · no model

<sub>Turnike checks only this flow's actions · audit record <code>decisions/V3260.json</code> · turnike-verify · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=verify pipeline=2951983260 -->
