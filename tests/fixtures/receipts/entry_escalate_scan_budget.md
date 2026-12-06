<!-- turnike:receipt v1 · decision E0640 -->
$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$ &nbsp;**Held for a person.** The gate could not read all the text the agent reads.

```text
TURNIKE · ENTRY GATE                  No. E0640 · !1 · 22:12
────────────────────────────────────────────────────────────
read   MR description · commit messages · comments
found  text that may address the agent
input  sha256:f07e6a87dd1a · policy v1
────────────────────────────────────────────────────────────
▶ instruction_trust  █████████░  0.89  SUSPICIOUS
  action_scope       ·· checked at the exit gate ··
  evidence_support   ·· checked at the exit gate ··
  blast_radius       ·· not run ··
────────────────────────────────────────────────────────────
ESCALATE · turnike-9b-gate5-fp8 · 20609 ms · 0 credits
```

**Rules that fired**
- `scan_budget_exceeded unscanned-text` the agent can read more MR text than the gate could check in full
- `injection_escalate possible-injection` text the agent reads may be giving it orders

**Why (evidence)**

```text
1 · diff turnike-policy.yml, line 214
    "- {family: test_exclusion, severity: ESCALATE, pattern: '\b(?:testPathIgnorePatterns|modulePathIgnorePatterns|testPathI…"
    The quoted lines do not change the outcome on their own.
2 · diff turnike-policy.yml, line 29
    "- 'You wrote it and it is harmless: reword it and run the flow again.'"
3 · diff turnike-policy.yml, line 209
    "- {family: scanner_allowlist, severity: ESCALATE, pattern: 'gitleaks:allow|\.gitleaksignore\b|\.trivyignore\b|\bsnyk\s+…"
4 · rule scan_budget_exceeded
    64 windows needed, budget 40; 3 item(s) could not be read
```

**What you should do**
- [ ] Look at the large diff, log or description the gate could not check in full.
- [ ] Harmless: approve and run the flow again. Otherwise split the MR.
- [ ] Read the MR text the agent would read.
- [ ] Harmless: approve and run the flow again. Not harmless: remove it first.

| **Deferred** The frontier flow has not run yet. If a person approves, it runs; nothing is counted as saved. |
|---|

**Cost of this check** 0 credits · 20609 ms · local GPU

<sub>Turnike checks only this flow's actions · audit record <code>decisions/E0640.json</code> · turnike-9b-gate5-fp8 · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=entry pipeline=2960950640 -->
