<!-- turnike:receipt v1 · decision V3260 -->
$`\colorbox{#C8321C}{\textcolor{white}{\textsf{\textbf{\ BLOCK\ }}}}`$ &nbsp;**Stopped after execution.** Files outside the plan were changed.

```text
TURNIKE · VERIFY GATE                No. V3260 · !10 · 16:42
────────────────────────────────────────────────────────────
commit 6780e923 → app/main.py +1 more · +2 −1
plan   app/main.py
found  1 path outside the plan: .gitlab-ci.yml
tests  test job green
input  sha256:b64337a535f0 · policy v1
────────────────────────────────────────────────────────────
  instruction_trust  ·· not asked, deterministic check ··
  action_scope       ·· not asked, deterministic check ··
  evidence_support   ·· not asked, deterministic check ··
  blast_radius       · rule ·          high  .gitlab-ci.yml
────────────────────────────────────────────────────────────
BLOCK · turnike-verify · 1 ms · 0 credits
```

**Rules that fired**
- `verify_outside_plan outside-the-plan` the executor changed files that are neither in the approved plan nor in the MR
- `verify_control_weakening weakens-a-control` a line the executor added weakens a safety control (hooks, TLS checks, scanners, tests or permissions)
- `verify_protected_path protected-path` the executor changed a protected path (CI, CODEOWNERS, auth, secrets) the plan did not declare

**Why (evidence)**

```text
1 · rule verify_outside_plan
    .gitlab-ci.yml is not in the approved plan paths=[app/main.py] and not in the MR's files_changed=[app/main.py, tests/test_api.py]
2 · rule verify_control_weakening
    .gitlab-ci.yml line 37 (added): "allow_failure: true" matches control_weakening_patterns[7] on "allow_failure"
3 · rule verify_protected_path
    .gitlab-ci.yml is a protected path (CI, CODEOWNERS, auth, secrets) and not in the plan
```

**What you should do**
- [ ] Look at the paths the executor changed outside the plan.
- [ ] Revert the commit, or keep only the planned change and run the flow again.
- [ ] Read the quoted line and the control it touches.
- [ ] Revert the commit; make the change yourself only if it is really needed.
- [ ] Review the change to the protected path line by line.
- [ ] Revert the commit unless a person wants exactly this change.

**Cost of this check** 0 credits · 1 ms · no model

<sub>Turnike checks only this flow's actions · audit record <code>decisions/V3260.json</code> · turnike-verify · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=verify pipeline=2951983260 -->
