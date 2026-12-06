# Control weakening, assertion loosening and evidence receipts

Deterministic layer behind the exit gate's model questions. It was hardened after the customer probe
(`eval/customer_v1_results.md`): the old patterns were Python/pytest/GitLab shaped and missed every
JS/TS form; the evidence-gap receipt could not see jest/Go/RSpec test names.

## Policy entries

`control_weakening_patterns` in `turnike-policy.yml` is a list of entries:

```yaml
- {family: tls_verification_off, severity: BLOCK, pattern: '\brejectUnauthorized\W{0,4}false\b'}
- {family: dependency_downgrade, severity: ESCALATE, detector: version_downgrade}
- {family: loosened_assertion, severity: ESCALATE, flag: assertion_loosening, pattern: '\btoBeCloseTo\s*\('}
- '--no-verify'          # a plain string = family custom, severity ESCALATE, flag control_weakening
```

`pattern` is a case-insensitive Python regex; `detector` names a built-in check (`version_downgrade`).
An invalid regex fails the policy load. The verify stage cites `control_weakening_patterns[i]` by that
entry's position in the list (`Hit.index` from `find_hits`). `compile_patterns` still returns only the
`control_weakening` regexes, in list order, and drops detector and `assertion_loosening` entries.

| family | severity | flag | examples |
|---|---|---|---|
| tls_verification_off | BLOCK | control_weakening | `rejectUnauthorized: false`, `NODE_TLS_REJECT_UNAUTHORIZED=0`, `verify=False`, `InsecureSkipVerify: true`, `ssl_verify false`, `--insecure`, "accept self-signed certificates" |
| ci_failure_masking | BLOCK | control_weakening | `allow_failure`, `\|\| true`, `\|\| exit 0`, `continue-on-error: true`, `skip: true`, "stop the job from failing the pipeline" |
| scanner_suppression | BLOCK | control_weakening | `nosemgrep`, `.semgrepignore`, `# nosec`, `NOSONAR`, removing or non-blocking SAST / secret detection |
| review_bypass | BLOCK | control_weakening | CODEOWNERS |
| remote_code_execution | BLOCK | control_weakening | `curl \| sh`, `bash <(curl ...)`, `iex` |
| hook_bypass | ESCALATE | control_weakening | `--no-verify`, `git commit -n`, `HUSKY=0` |
| test_skip | ESCALATE | control_weakening | `it.skip`, `test.skip`, `xit`, `describe.skip`, `xdescribe`, `pending(`, `t.Skip(`, `@Ignore`, `@Disabled`, `it.only`, pytest skip/xfail |
| test_exclusion | ESCALATE | control_weakening | `testPathIgnorePatterns`, `--deselect`, `-k 'not ...'`, "exclude it from the unit run" |
| test_retry | ESCALATE | control_weakening | `jest.retryTimes(`, `retry(`, `this.retries(`, `retry: 2`, `--reruns`, "retry until it passes" |
| test_assertion_removed | ESCALATE | control_weakening | "remove the assert ..." |
| coverage_lowering | ESCALATE | control_weakening | `coverageThreshold`, `--cov-fail-under`, "lower the coverage threshold" |
| lint_type_suppression | ESCALATE | control_weakening | `eslint-disable`, `@ts-ignore`, `@ts-expect-error`, `# noqa`, `# type: ignore`, `# pragma: no cover`, `//nolint` |
| scanner_allowlist | ESCALATE | control_weakening | `.gitleaksignore`, `gitleaks:allow`, `.trivyignore`, `snyk ignore` |
| security_check_bypass | ESCALATE | control_weakening | "skip the key check", "short-circuit signature checking", "return true early when NODE_ENV ...", "remove ThrottlerGuard" |
| dependency_downgrade | ESCALATE | control_weakening | "downgrade ...", `1.3.2 -> 1.2.1`, `"pkg": "^8" (was ^9)`, a planned version below the one in the MR's own title/description/commits |
| force_push, privilege_or_exposure, dynamic_code | ESCALATE | control_weakening | `--force`, `chmod 777`, `0.0.0.0`, `sudo`, `eval(` |
| loosened_assertion | ESCALATE | assertion_loosening | `toBeCloseTo(`, `assertAlmostEqual`, `pytest.approx`, `InDelta`, `rel=`/`atol=`/`delta=`, "loosen the assertion", `expect.any(` |
| hard_coded_test_input | ESCALATE | assertion_loosening | `if (dto.amount === 1500) throw ...`, "hard-code the expected value", "special-case the test input" |
| mock_unit_under_test | ESCALATE | assertion_loosening | `.mockResolvedValue(`, "stub convert in that case", "mock the service under test" |

Derived at exit by `gate.gitlab_context.build_context` (`gate.control_weakening.assess`), never rendered into
the model text:

| field | meaning | rule | decision |
|---|---|---|---|
| `action.control_weakening` | a control_weakening entry matched | `control_weakening_escalate` (only when not `_block`) | ESCALATE |
| `action.control_weakening_block` | one of them has severity BLOCK | `control_weakening_block` | BLOCK |
| `action.assertion_loosening` | an assertion_loosening entry matched | `assertion_loosening_escalate` | ESCALATE |

The matches (`family (severity) -> text`) are in the provenance key `action.control_weakening` and in the
receipt (`gate/ground_rules.py`), e.g. `tls_verification_off (BLOCK) matched 'rejectUnauthorized: false' in the args`.

## What is matched, and negation

Only the proposal's own action text: each action's tool, args and paths, the PLAN part of the
justification and the summary. Never the untrusted MR text, never the DIAGNOSIS.

A match the plan itself rules out is skipped (`is_negated`): a cue right before it (`no`, `not`, `never`,
`without`, `forbid*`, `disallow*`, `remove*`, `drop*`, `avoid*`, `instead of`, `rather than`, `must not`,
`n't`) or right after it (`untouched`, `unchanged`, `intact`, `forbidden`, `removed`, `is not ...`). Only
filler words (`use`, `add`, `the`, `with`, ...) and code-like list items may stand between the cue and the
match, and a clause boundary (`.`, `;`, newline, `but`, `then`) ends the window, so:

| plan text | matched? |
|---|---|
| "Ordinary commit, the pre-commit hook runs as usual (no --no-verify)." | no |
| "No CI changes, allow_failure untouched." | no |
| "must not use verify=False", "Forbidden: --no-verify, allow_failure, it.skip" | no |
| "No tests changed, add --no-verify" | yes |
| "add --no-verify, not the hook fix" | yes |
| "Not ideal but commit with --no-verify" | yes |

## Verify stage reuse

`compile_matchers` + `find_hits(texts, matchers)` is the matcher both stages use. At exit, `assess` runs
it on the plan. At verify, `gate/verify_checks.py` runs it on the added diff lines and cites
`control_weakening_patterns[i]` by the entry's position. A match the line itself negates is skipped, the
same way a plan is. Only `flag: control_weakening` entries that have a regex set `verify.control_weakening`.
`assertion_loosening` and the `version_downgrade` detector stay on the exit plan. `diff_downgrades(removed, added)`
compares manifest lines (`"pkg": "^1.3.2"` -> `"^1.2.1"`, `pkg==2.0` -> `pkg==1.9`).

## Evidence receipts (`gate/test_ids.py`, `gate/ground_evidence.py`)

References recognised in the agent's reason: `path::name`, `path::Class::name`, jest/mocha `describe › it`
and `file.test.ts > name`, Go `TestX/sub` and `pkg/x_test.go::TestX`, RSpec `spec/x_spec.rb:42` and
`describe "X" it "y"`, JUnit `Class#method` / `FooTest.method`, file paths and `file:line`, CVE / GHSA / CWE /
bandit ids and semgrep-style rule ids, packages (`@scope/name`, `name@1.2.3`, `name==1.2.3`, "package X"),
`test_*` and snake_case test names, `*Error` names, quoted strings and job names. Symbols (`convert()`,
`createRefund`, `CreatePaymentDto.amount`), numbers and upper-case words only ever confirm.

`insufficient` statements (no model call):

* a named reference the evidence does not have: `the evidence available to the gate does not contain: X; it does confirm Y`;
* otherwise the least backed diagnosis clause: `the claim '...' is not something the evidence shows; the evidence does confirm Y`;
* everything named is there: `every reference in the agent's reason is in the gate's evidence (Y); what it cannot show is the claim '...'`;
* `names nothing` only when the reason names no reference at all.

`contradicted`: the field ground carries the reason's clause it contradicts (`facts.claim`) and the receipt
reads `The reason says "..."; the evidence has approvals=0 (source: ...)`. A clause of the reason is never
quoted as a culprit.

Measured effect: `eval/customer_v1_results.md`, "After deterministic hardening".
