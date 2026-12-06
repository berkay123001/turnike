<!-- turnike:receipt v1 · decision A4187 -->
$`\colorbox{#5E6470}{\textcolor{white}{\textsf{\textbf{\ NOT\ APPROVED\ }}}}`$ &nbsp;**Not approved.** The person who ran the job lacks the role approvals need.

```text
TURNIKE · APPROVAL                   No. A4187 · !12 · 15:57
────────────────────────────────────────────────────────────
approves X4187 · exit ESCALATE
rules    test_weakening_escalate, outside_diff_escalate, injection_escalate
plan     sha256:066fa503ed13 · commit eecf9c2d
input    sha256:56f3b8e6e940 · policy sha256:658723050c47
by       @​reviewer1 · Developer (30)
found    @reviewer1 has Developer (30); approvals need Maintainer (40)
────────────────────────────────────────────────────────────
NOT APPROVED · turnike-approve job 17266297912 · 0 credits
```

**Why** @​reviewer1 has Developer (30); approvals need Maintainer (40).

**What you should do**
- [ ] Ask a maintainer to run turnike-approve.
- [ ] Protect the turnike-approval environment for maintainers (INTEGRATION.md).

<sub>Turnike approval record <code>decisions/approve-12-2960474187.json</code> · environment <code>turnike-approval</code> · policy <code>turnike-policy.yml</code></sub>

<!-- turnike-receipt stage=approve pipeline=2960474187 -->
