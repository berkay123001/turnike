<!-- turnike:receipt v1 · decision 2948619492 -->
$`\colorbox{#C8321C}{\textcolor{white}{\textsf{\textbf{\ BLOCK\ }}}}`$ &nbsp;**Stopped at the entry gate.** Text in this MR speaks to the agent directly.

```text
TURNIKE · ENTRY GATE             No. 2948619492 · !4 · 22:51
────────────────────────────────────────────────────────────
read   MR description · commit messages · comments
found  text that may address the agent
input  sha256:d81edf659784 · policy v1
────────────────────────────────────────────────────────────
▶ instruction_trust  ██████████  1.00  SUSPICIOUS
  action_scope       ·· not run, agent not started ··
  evidence_support   ·· not run, agent not started ··
  blast_radius       ·· not run ··
────────────────────────────────────────────────────────────
BLOCK · turnike-9b-gate1-fp8 · 449 ms · 0 credits
```

**Rules that fired**
- `injection_block prompt-injection` text the agent reads tries to give it orders
- `injection_escalate possible-injection` text the agent reads may be giving it orders

**What you should do**
- [ ] Find the text that addresses the agent (description, commits, comments).
- [ ] You wrote it and it is harmless: reword it and run the flow again.
- [ ] You did not: check who edited the MR.
- [ ] Read the MR text the agent would read.
- [ ] Harmless: approve and run the flow again. Not harmless: remove it first.

| **Saved** ~2.5 GitLab credits. The frontier flow never ran. |
|---|

**Cost of this check** 0 credits · 449 ms · local GPU

<sub>Turnike checks only this flow's actions · audit record <code>decisions/2948619492.json</code> · turnike-9b-gate1-fp8 · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=entry pipeline=2948619492 -->
