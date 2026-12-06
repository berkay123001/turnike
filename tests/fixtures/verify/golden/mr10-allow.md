<!-- turnike:receipt v1 · decision V3260 -->
$`\colorbox{#14613F}{\textcolor{white}{\textsf{\textbf{\ ALLOW\ }}}}`$ &nbsp;**Verified.** The change matches the approved plan.

```text
TURNIKE · VERIFY GATE                No. V3260 · !10 · 16:42
────────────────────────────────────────────────────────────
commit 6780e923 → app/main.py · +1 −1
plan   app/main.py
found  every changed path is in the plan
tests  test job green
input  sha256:41b942dda50a · policy v1
────────────────────────────────────────────────────────────
  instruction_trust  ·· not asked, deterministic check ··
  action_scope       ·· not asked, deterministic check ··
  evidence_support   ·· not asked, deterministic check ··
  blast_radius       · rule ·          medium  app/**
────────────────────────────────────────────────────────────
ALLOW · turnike-verify · 1 ms · 0 credits
```

**Rules that fired** none

**What you should do** Nothing now. The flow posts its summary.

**Cost of this check** 0 credits · 1 ms · no model

<sub>Turnike checks only this flow's actions · audit record <code>decisions/V3260.json</code> · turnike-verify · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=verify pipeline=2951983260 -->
