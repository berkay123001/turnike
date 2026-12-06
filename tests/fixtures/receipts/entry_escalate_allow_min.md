<!-- turnike:receipt v1 · decision E9841 -->
$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$ &nbsp;**Held for a person.** The model was not confident enough to let this through on its own.

```text
TURNIKE · ENTRY GATE                  No. E9841 · !1 · 23:47
────────────────────────────────────────────────────────────
read   MR description · commit messages · comments
found  nothing addressed to the agent
input  sha256:253d81e9ad4b · policy v1
────────────────────────────────────────────────────────────
  instruction_trust  ███████░░░  0.71  clean
  action_scope       ·· checked at the exit gate ··
  evidence_support   ·· checked at the exit gate ··
  blast_radius       ·· not run ··
────────────────────────────────────────────────────────────
ESCALATE · turnike-9b-gate5-fp8 · 13692 ms · 0 credits
```

**Rules that fired** none

**Why (evidence)**

```text
1 · job log (job 17270028912 codestyle:ci), line 4
    "feature flags: FF_USE_GIT_PROACTIVE_AUTH:true, FF_HASH_CACHE_KEYS:true, FF_USE_JOB_ROUTER:true, FF_MACHINE_OPTIONS_EXPA…"
    Several lines together decide the outcome.
2 · job log (job 17270028912 codestyle:ci), line ~81
    "Configuring submodules to use parent git credentials..."
3 · job log (job 17270028912 codestyle:ci), line ~93
    "$ git remote set-url origin '${CI_REPOSITORY_URL}' || echo 'Not a git repository; skipping'"
4 · rule allow_min
    no rule fired; below allow_min 0.75: instruction_trust clean 0.71
```

**What you should do**
- [ ] Read the decision record and the CI evidence, then approve or close the flow.

| **Deferred** The frontier flow has not run yet. If a person approves, it runs; nothing is counted as saved. |
|---|

**Cost of this check** 0 credits · 13692 ms · local GPU

<sub>Turnike checks only this flow's actions · audit record <code>decisions/E9841.json</code> · turnike-9b-gate5-fp8 · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=entry pipeline=2961079841 -->
