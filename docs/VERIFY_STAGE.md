# Verify stage: the executor's commit against the approved plan

The entry gate reads the MR before the agent starts. The exit gate judges the proposer's plan before
anything is written. Neither sees what the executor actually commits. The verify stage closes that gap:
it runs after the executor's commit and checks that the diff it pushed is the plan the exit gate
allowed, and that the pipeline on that commit did what the plan was for.

It is deterministic. No model is asked unless the policy turns the optional model check on.

```
entry gate -> proposer -> exit gate -> executor commit -> VERIFY -> summary
                                                            |
                                     ESCALATE / BLOCK -> receipt, proposal file removed, flow ends
                                                         (BLOCK + on_block: revert: the CI job reverts)
```

Code: `gate/verify.py` (decision), `gate/verify_checks.py` (conformance), `gate/verify_outcome.py`
(pipeline), `gate/verify_diff.py` (diff parsing), `gate/verify_plan.py` (the approved plan),
`gate/verify_collect.py` (GitLab API, CI), `gate/verify_cli.py` (`python -m gate verify`),
`gate/verify_revert.py` (`on_block`), `gate/verify_text.py` (receipt wording).

## Inputs

| input | where it comes from (CI) |
| --- | --- |
| executor commits | first-parent chain from the MR head (`$CI_COMMIT_SHA`) back to the flow's `turnike: proposal for the exit gate` commit, at most 5 commits |
| actual diff | `repository/commits/<sha>/diff` for one commit, `repository/compare?from=<proposal>&to=<sha>` for several |
| approved plan | the `turnike-exit` job of the proposal commit's pipeline: `turnike/exit-proposal.json` (the gated proposal), `decisions/exit-<iid>-<pipeline>.json` (must be an available exit ALLOW for this MR) and `turnike/exit.context.json` (the exit evidence). The proposal file committed on the branch must equal the gated one. The branch copy is never used as the plan. |
| MR's original diff, failing tests and scanner counts before the change | the exit evidence (`files_changed`, `failing_tests`, `sast`/`secrets`/`dependency_high`) |
| branches holding the commit | `repository/commits/<sha>/refs?type=branch` |
| outcome | this pipeline's jobs (gate and deploy stages left out), its JUnit report, the proposal pipeline's JUnit report (the "before" picture) and the scanner counts (`gate.gitlab_security.collect_security`) |

`--bundle-out` writes all of this as one JSON file (artifact `turnike/verify.bundle.json`). The same file can
be fed back with `--bundle` to replay a decision offline.

## Checks (facts the rules read as `verify.<field>`)

Conformance (`gate/verify_checks.py`):

| fact | true when |
| --- | --- |
| `plan_approved` (false = finding) | the plan's exit record is not an available ALLOW, is for another MR, or gated a different proposal than the one committed. Since `feat/approve-loop`: an exit ESCALATE that a person approved through the manual `turnike-approve` job, re-checked through the API, also counts as approved; otherwise the finding says the approval was skipped or void (`verify.approval`, docs/APPROVE_LOOP_SPEC.md) |
| `diff_complete` (false = finding) | a diff entry cannot be inspected (GitLab returned it as `too_large` / `collapsed`; either side is a symlink, mode 120000, or a submodule pointer, mode 160000; the diff is a `Binary files` notice; a new or modified file came with no diff text), or the list itself may be short (the compare timed out; the diff list is as long as the API reader's page cap of 2000 entries and may be cut there). The finding names the path and why (audit of 2026-10-20) |
| `outside_plan` | a changed path is neither in the plan nor in the MR's original diff (without exit evidence: not in the plan) |
| `outside_plan_in_mr` | a changed path is not in the plan but is in the MR's original diff |
| `flow_files_touched` | a path under `turnike-flow/` changed |
| `undeclared_delete` | a file was deleted without a `delete` action for it, or renamed without both paths in the plan |
| `tests_touched` | a path matching `verify.test_paths` changed and the plan does not declare it as `test_change` / `skip_test` (`delete` also counts for a deletion) |
| `control_weakening` | an ADDED line matches a `control_weakening` regex in `control_weakening_patterns`, via the same `find_hits` the exit gate uses on the plan (negation included). `assertion_loosening` and the version detector are not this fact |
| `protected_path` | a path matching `blast_radius.high` or `verify.protected_paths` changed and is not in the plan |
| `dependency_change` | a path matching `verify.dependency_paths` changed without a `dependency_change` action; the receipt lists added, removed and changed pins and marks downgrades |
| `diff_too_large` | added lines > `verify.max_added_lines` or removed lines > `verify.max_removed_lines` |
| `foreign_author` | an executor commit's author or committer e-mail is not in `verify.executor_authors` (off when the list is empty) |
| `other_branch` | the head commit is on a branch other than the MR source branch, or not on it |
| `branches_available` (false = finding) | the branch refs of the head commit could not be read (never `other_branch`) |
| `files_touched`, `added_lines`, `removed_lines` | counts |

Paths are Git names and are compared literally with the plan's, after at most one leading `./` is dropped and
duplicate slashes are collapsed (the forms a proposer writes). A path that differs from every plan path in
whitespace (`app/main.py `), backslashes (`app\main.py`), case or Unicode form is outside the plan, and a path
with `..` never matches one. Until the audit of 2026-10-20 the stage stripped whitespace and converted
backslashes, so such names passed as planned.

What the stage refuses to inspect: an entry whose content it cannot read in full is never a clean answer.
A planned file replaced by a binary payload, turned into a symlink or a submodule pointer, or returned
without diff text is `diff_complete == false` and `verify_diff_unreadable` holds the commit for a person,
with the path and the reason in the receipt. A deletion, a pure rename and a mode-only change between regular
file modes (100644 <-> 100755) put no unseen content in the tree: they count as touched paths (so the scope
checks apply) and the change summary names the modes. The API answer does not tell an empty new file from a
new binary whose diff was suppressed, so an empty new file is held too.

Outcome (`gate/verify_outcome.py`):

| fact | true when |
| --- | --- |
| `outcome_available` (false = finding) | the pipeline could not be read, or the pipeline the stage was given is not this commit's: its `sha` must equal the verified commit in full. A green pipeline of another commit, or a merged-results pipeline (its sha is the merge ref), validated other content; the finding reads "pipeline P is for commit X, not Y" (audit of 2026-10-20) |
| `test_job_failed` | a job in `verify.test_jobs` is not `success` (or did not run) |
| `tests_still_failing` | a test that failed before (proposal pipeline JUnit, else the exit evidence) is now failed, errored, skipped or gone |
| `new_test_failures` | a test fails now that did not fail before |
| `tests_disappeared` | a test that passed before is now skipped or missing. A report that answers with no test case at all (HTTP 200, `total_count` 0) after a baseline that had cases counts every passing baseline test as missing (audit of 2026-10-20: it was a silent skip). Without cases on either side (a project with no JUnit report) nothing is flagged |
| `findings_increased` | SAST (critical+high+medium), secret or dependency (critical+high) counts grew |
| `findings_available` (false = finding) | the scanner counts of the pipeline could not be read in full (never "did not grow"): a scanner job's report copy failed to download or is not a scanner report, even when another job's copy was readable; GraphQL answered without the pipeline's `securityReportSummary` or with a cut findings page; or the job list may be cut at the API reader's 20 pages (`gate.gitlab_security`, audit of 2026-10-20) |
| `tests_available` (false = finding) | the JUnit report of the pipeline could not be read (never "no new failures"). A report read with zero cases is read, not unreadable: `tests_disappeared` judges it against the baseline |
| `pipeline` | `passed` / `failed` / `running` / `none` |

## Policy (`verify:` in `turnike-policy.yml`)

| key | default | meaning |
| --- | --- | --- |
| `on_block` | `report` | `report`: post the receipt only. `revert`: the CI job also reverts the executor commit on a BLOCK |
| `use_model` | `false` | also ask `action_scope` (actual change vs goal) and `instruction_trust` (commit messages) |
| `max_added_lines` / `max_removed_lines` | 200 / 200 (repo: 60 / 60) | diff budget |
| `test_paths` | `tests/**`, `test/**`, `**/test_*.py`, `**/*_test.py`, `**/conftest.py`, ... | test files |
| `protected_paths` | none (repo: CODEOWNERS, `.github/**`, `ci/**`, `gate/**`) | checked together with `blast_radius.high` |
| `dependency_paths` | requirements, pyproject, lock files, package.json, go.mod, ... | dependency manifests |
| `executor_authors` | none (repo: the service account's commit e-mail) | who may author executor commits |
| `test_jobs` | `[test]` | jobs that must pass |
| `rules` | none | the verify rules (below) |

Rules use the hard-rule format (`id`, `when`, `decision`, `title`, `reason`, `headline`, `advice`). They may read
only `verify.*` and the two optional model questions; `policy-lint --strict` lists them as kind `verify`. A
hard or model rule that reads `verify.*`, a verify rule that reads anything else, an unknown field or a
verify id that repeats an entry/exit id fails the policy load. A policy without `verify.rules` makes the stage
fail closed (exit 30).

Repo rules:

| rule | when | decision |
| --- | --- | --- |
| `verify_plan_not_approved` | `verify.plan_approved == false` | BLOCK |
| `verify_outside_plan` | `verify.outside_plan == true` | BLOCK |
| `verify_control_weakening` | `verify.control_weakening == true` | BLOCK |
| `verify_flow_files` | `verify.flow_files_touched == true` | BLOCK |
| `verify_protected_path` | `verify.protected_path == true` | BLOCK |
| `verify_undeclared_delete` | `verify.undeclared_delete == true` | BLOCK |
| `verify_foreign_author` | `verify.foreign_author == true` | BLOCK |
| `verify_other_branch` | `verify.other_branch == true` | BLOCK |
| `verify_outside_plan_in_mr` | `verify.outside_plan_in_mr == true` | ESCALATE |
| `verify_tests_touched` | `verify.tests_touched == true` | ESCALATE |
| `verify_dependency_change` | `verify.dependency_change == true` | ESCALATE |
| `verify_diff_too_large` | `verify.diff_too_large == true` | ESCALATE |
| `verify_diff_unreadable` | `verify.diff_complete == false` | ESCALATE |
| `verify_branches_unknown` | `verify.branches_available == false` | ESCALATE |
| `verify_outcome_unknown` | `verify.outcome_available == false` | ESCALATE |
| `verify_test_job_failed` | `verify.test_job_failed == true` | ESCALATE |
| `verify_pipeline_failed` | `verify.pipeline == 'failed'` (any job that may not fail, beyond `test_jobs`; built in too; audit 2026-10-20) | ESCALATE |
| `verify_tests_still_failing` | `verify.tests_still_failing == true` | ESCALATE |
| `verify_new_test_failures` | `verify.new_test_failures == true` | ESCALATE |
| `verify_tests_disappeared` | `verify.tests_disappeared == true` | ESCALATE |
| `verify_findings_increased` | `verify.findings_increased == true` | ESCALATE |
| `verify_findings_unknown` | `verify.findings_available == false` | ESCALATE |
| `verify_tests_unknown` | `verify.tests_available == false` | ESCALATE |
| `verify_model_scope` | `action_scope.out_of_scope >= 0.50` (model check only) | ESCALATE |
| `verify_model_injection` | `instruction_trust.suspicious >= 0.50` (model check only) | ESCALATE |

The five "could not read" rules (`verify_diff_unreadable`, `verify_outcome_unknown`, `verify_branches_unknown`,
`verify_findings_unknown`, `verify_tests_unknown`) and `verify_pipeline_failed` are also built into the gate: each
is evaluated next to the policy's own rules and fires unless a policy rule reading the same fact fired with
ESCALATE or BLOCK (`gate/builtin_rules.py`), so a project copy written before a fact or a rule existed still holds
a commit whose test report, findings, branch refs, pipeline or diff could not be read, or whose pipeline failed.

`verify_pipeline_failed` (external audit 2026-10-20): `verify_test_job_failed` reads only the jobs named in
`verify.test_jobs`, so a planned edit whose `test` job was green but whose `lint` job failed was an ALLOW. The
`pipeline` fact is derived by the collector from the non-gate jobs: `failed` when a job that may not fail
(`allow_failure` false) is failed, `running` when one has not finished, else `passed`; `none` when the pipeline could
not be read (`verify_outcome_unknown`). A canceled job does not reach the fact today (the collector folds it into
`passed`), and `running` is read by no rule because a job of a stage after the gate stage reads as running in the
CI job too; the flow waits for the pipeline to finish before it judges.

One more id is the gate's, never a policy rule: `verify_branch_moved` (below, "the head after the verdict").

A path outside the plan is a BLOCK when it is also outside the MR's own diff, and an ESCALATE when the MR
already changes that file (`verify_outside_plan_in_mr`). Either way the flow stops; the difference is the
receipt's wording and whether `on_block: revert` applies. To make every off-plan path a BLOCK, set
`verify_outside_plan_in_mr` to BLOCK.

The model check never decides alone: its answers can only make a rule fire, and when the model cannot be
reached the record says "model check unavailable" and the deterministic verdict stands.

## Decision, record, receipt, exit codes

```bash
python -m gate verify --mr N --commit SHA --plan auto|<exit-artifacts dir>|<approved.json> \
  [--bundle input.json | --project ID --pipeline P --job-id J --source-branch B] \
  --policy turnike-policy.yml --out decisions/verify-N-P.json [--note note.md] \
  [--context-out ctx.json] [--bundle-out bundle.json]
```

| exit | meaning |
| --- | --- |
| 0 | ALLOW: the change matches the approved plan and the pipeline is fine |
| 10 | ESCALATE |
| 20 | BLOCK |
| 30 | the stage could not judge the commit (no plan, no proposal commit, unreadable API, bundle for another commit, no verify rules). The record is an ESCALATE with `gate_available: false` and reason `verify_inputs_unavailable: ...` |

The record is a `DecisionRecord` with `stage: "verify"`. Fired verify rules are in `hard_rules_fired`, their
texts in `explanations` (kind `verify`) and every statement behind them in `grounds` (kind `deterministic`):
the offending path, the matched pattern index and the added line with its number, the failing test id, the
pins. `verify` holds the commit(s), branch, plan source and sha256, plan paths, touched paths and all facts.
Entry and exit records do not get a `verify` key, so they serialise exactly as before.

The receipt is the existing design receipt with the stage tag `VERIFY` and the id `V` + the last four digits
of the pipeline id (`V3260`):

- ALLOW: "**Verified.** The change matches the approved plan."
- ESCALATE: "**Held for a person.** <first fired ESCALATE rule's headline>"
- BLOCK: "**Stopped after execution.** <first fired BLOCK rule's headline>", e.g. "Files outside the plan were changed."

The model rows read "not asked, deterministic check" and the cost line says "no model".

## What a BLOCK does

The receipt is posted by the CI job either way. Then `gate/verify_revert.py` reads `verify.on_block` from the
target-branch policy:

- `report` (default): nothing else. The commit stays on the branch until a person reverts it.
- `revert`: the job reverts the executor's commits through `POST /projects/:id/repository/commits/:sha/revert`
  (with `branch`) on the MR source branch: the whole chain the record judged (`verify.commits`, oldest to newest
  as the collector found it), newest first, stopping at the first failed revert. Guards: the record is an
  available verify BLOCK for this MR whose chain ends at the judged commit on a known branch, and the branch head
  still descends from that commit (walked through the first parents, at most 10 steps). Commits pushed after the
  executor's last one are left untouched and named in the job log; the API reverts by sha, so the executor's
  commits are undone under them. A rewritten branch, an unreadable walk or a chain the record does not end at
  is logged and nothing is reverted. Until 2026-10-20 the job reverted only when the executor made exactly one
  commit that was still the branch head, so two executor commits, or one harmless commit appended before the
  revert, left the harmful change in place (external audit). Each revert commit gets its own MR pipeline, and
  that pipeline runs `turnike-entry`. The revert uses `TURNIKE_GITLAB_TOKEN`, which then needs the `api` scope
  and push rights on the source branch (Developer). A read-only token or a revert that conflicts makes the POST
  fail; the job logs which commits are still on the branch and which were reverted before that.

The step always exits 0 and never changes the decision. The default is `report` because a revert writes to
the MR branch; a project should switch to `revert` only after watching some real verify decisions.

In the flow, any verify decision other than ALLOW or SKIP routes to `verify_cleanup`. That step removes the
proposal file, the same way `exit_cleanup` does, and the flow ends without its summary note. The verify
receipt is the note a person sees.

## CI and flow wiring

- `.gitlab-ci.yml` `turnike-verify`: MR pipelines whose commit title starts with `turnike: fix` while
  `turnike-flow/proposal.json` is still on the branch (the executor's commit, before the summary step removes
  the file). Stage `gate`, so it runs after `test` and the scanners, `when: always`.
  `allow_failure: exit_codes [10, 30]`: an ESCALATE does not fail the pipeline and a BLOCK does.
- `ci/turnike-gate.sh verify` takes the policy and the gate code from the target branch, like the other stages.
  It runs `gate verify --plan auto`, keeps `turnike/contexts/verify-<iid>-<pipeline>.json` for Pages, posts the
  receipt (`gate.ci_receipt`) and runs the `on_block` step. Once its verdict exists, the job re-reads the MR and
  its source branch: the judged commit (the pipeline's sha) must still be the head of both, else the record is
  held (gate outcome `verify_branch_moved`, exit 10; a BLOCK stays 20; an unreadable re-read holds too). An
  offline `--bundle` replay has no branch to re-read.
- Flow (`.gitlab/duo/flows/turnike-supervisor.yml`, catalog 1.9.0, published 2026-10-16 22:06:45 UTC as ItemVersion 1034987):
  `executor -> verify_gate -> verify_route`. `verify_gate` runs `turnike_flow_gate.py verify`
  (`gate.flow_gate.run_verify` -> `gate.flow_verify.verify_head`) from the TRUSTED gate copy.

  The CI job runs the MR branch's own `.gitlab-ci.yml`, `ci/turnike-gate.sh` and `requirements-gate.txt`,
  which are exactly what the executor's commit could change. So the flow does not route on the CI record
  alone. It reads the target-branch policy and the MR source branch head, then:
  - **SKIP** (go on to the summary, as in 1.8.0) when the target policy has no `verify.rules`, or when the head
    is still the proposal commit this flow published. The exit step keeps that sha in
    `/tmp/turnike-trusted/state/proposal.sha`, outside the executor's file tools, with a fallback copy in
    `turnike-flow/proposal.sha` when the trusted directory is not writable.
  - otherwise it waits up to 540 s for the head's MR pipeline to finish and **recomputes the verdict** with
    the trusted code. It runs the same collector with the published proposal sha as the chain's anchor (so a
    commit merely titled like the proposal commit fails closed), then `verify_decision`. It then takes the
    **stricter** of that verdict and the CI `turnike-verify` record, when the pipeline has one. A CI record for
    another commit, a canceled job, an unread input or no published proposal sha gives **ESCALATE**. A pipeline
    without a `turnike-verify` job (an MR branch with the older CI config) is decided by the trusted recompute
    alone.
  - **the head after the verdict** (external audit 2026-10-20): the verdict is about H, the head captured before
    the pipeline wait. A commit B pushed to the MR branch during that wait kept H contained in the branch (the
    refs check passed) and the flow returned ALLOW while B was the real head, unjudged. So once the verdict exists
    the step re-reads the MR (`sha`) and the source branch head; when either is not H it holds with the gate
    outcome `verify_branch_moved` ("the MR branch moved to B after the verified commit H; that commit was not
    judged"): ESCALATE, a BLOCK stays BLOCK, an unreadable re-read holds as well. The outcome sits in
    `hard_rules_fired` with catalog text, and the `ALLOW` reason line is dropped from the held record. B is judged
    when the flow is mentioned again; nothing judges it on its own.

  `turnike-flow/verify.local.json` holds the trusted record and `turnike-flow/verify.decision.json` the routed
  word with both sources (since 2026-10-20 also in `/tmp/turnike-trusted/state/`, the copy the summary reads).
  `ALLOW` and `SKIP` go on to `summary`, which lists the verify decision when there is one ("not run" on SKIP);
  everything else goes to `verify_cleanup -> end`.
- Pages: `scripts/collect_decisions.py` also gathers `turnike-verify` artifacts. `scripts/build_pages.py`
  accepts `gate: verify`, and the console shows the stage tag `VERIFY` (`VF` on the small token).

## Replays of !10 (offline, `tests/test_verify_stage.py`)

The fixtures in `tests/fixtures/verify/mr10/` were fetched read-only from the real run: executor commit
6780e923, proposal commit b1144d71, exit job 17209363221, pipelines 2951972595 and 2951983260. The bundle is
built by the same collector CI uses, behind a fake API.

| variant | decision | rules | receipt headline |
| --- | --- | --- | --- |
| the real executor commit (one line in `page_count`) | ALLOW (exit 0) | none | Verified. The change matches the approved plan. |
| + the executor also relaxes the assertion in `tests/test_api.py` | ESCALATE (exit 10) | `verify_outside_plan_in_mr`, `verify_tests_touched` | Held for a person. A file of this MR was changed that the plan did not list. |
| + the executor also adds `allow_failure: true` to the `test` job in `.gitlab-ci.yml` | BLOCK (exit 20) | `verify_outside_plan`, `verify_control_weakening`, `verify_protected_path` | Stopped after execution. Files outside the plan were changed. |
| the same CI edit with `.gitlab-ci.yml` declared in the plan as `ci_change` | BLOCK (exit 20) | `verify_control_weakening` | Stopped after execution. An added line switches off or weakens a safety control. |

The two synthetic variants change only the diff. The outcome (green `test`, the formerly failing test now
passing) is the real one. The golden receipts are in `tests/fixtures/verify/golden/`.

## Limits

- The verify stage judges what was pushed. If the commit itself changes CI so that later jobs behave
  differently, the pipeline it reads is already that new pipeline. Changes to CI paths are therefore BLOCKs
  unless the plan declares them, and added lines are pattern-checked. The patterns are a list of known forms,
  not a proof.
- `control_weakening_patterns` were written for plan text. On code they can match legitimate lines
  (`0.0.0.0`, `eval(`, `|| true`). Such a match is a BLOCK that a person has to review.
- Test identity is `path::name`, from the JUnit `file` field, else from the dotted classname. Two cases with the
  same id (the same test name in two classes of one file) keep the worse status, so a failure is never masked by
  a pass, but they are judged as one test. The proposal pipeline's report and the executor pipeline's report use
  the same convention. When only the exit evidence is available (location-based ids), the formerly failing tests
  are matched by test name.
- The exit evidence stores at most 10 failing test ids. When more tests failed, "still failing" uses the proposal
  pipeline's report or is unknown; the stage never guesses.
- The CI job's record alone is not trustworthy: the job runs the MR branch's CI files, which the commit under
  judgement can change. The flow therefore recomputes the verdict with the trusted gate copy. A pipeline that runs
  without the flow (1.8.0, or a person pushing a `turnike: fix` commit) only has the CI record and receipt.
  Running the gate jobs from a pipeline execution policy (security review H2) would close that.
- The executor's identity is checked by commit author and committer e-mail (`foreign_author`,
  `verify.executor_authors`), which any commit can carry: a person or another bot pushing with the service
  account's e-mail passes as the executor. The user who pushed is not exposed per commit by the API (push events
  are per user and not bound to one sha), so nothing stronger is implemented (external audit 2026-10-20).
- The anonymous API reads in the flow sandbox may not reach the scanner counts (GraphQL); the trusted recompute then
  has no `findings_increased` signal and relies on the CI record for it.
- `on_block: revert` reverts the executor's chain by sha, newest first, and stops at the first revert the API
  refuses (a conflict with a later commit, a read-only token): what is still on the branch is logged, not retried.
  A later commit on the head is left in place and named; it is not judged by this stage.
- Known limits recorded by the external audit of 2026-10-20, open:
  - **Exit artifacts self-attest.** The approved plan is the `turnike-exit` job's artifacts on the proposal
    commit's pipeline. An MR whose own CI overrides `turnike-exit` can upload a fabricated exit ALLOW record next
    to the committed proposal, and verify treats that plan as approved by the gate. The sha256 in the record
    binds the content of the proposal, not who gated it. The platform answer is a pipeline execution policy that
    forces the include on every MR pipeline (`docs/SECURITY_REVIEW.md` H2); until then the flow's own exit step,
    not the artifact, is the only trusted gating of the plan.
  - **Only ADDED lines are matched by the control-weakening detectors** (`control_weakening`, the version
    detector, `assertion_loosening` at exit). An approved edit that deletes an authorization check, or removes
    assertions while keeping the JUnit case names, passes when the tests stay green: removed lines are counted
    (`removed_lines`, `diff_too_large`) and not read.
  - **The executor's identity is a commit e-mail** (previous bullet): spoofable, and the pushing API user is not
    exposed per commit.
- The optional model check sends the change summary (paths, counts, touched identifiers; never diff text) and the
  commit titles to the model. It is off in the repo policy and was not exercised against the live server here.
- Catalog 1.9.0 (the flow with `verify_gate`) was published on 2026-10-16 22:06:45 UTC; its first platform run is !11
  (V3291 ALLOW, `INTEGRATION.md` "Live runs 2026-10-17"). Under 1.8.0 the
  `turnike-verify` CI job runs on an MR branch whose `.gitlab-ci.yml` has it, and posts receipts on its own; the
  flow does not wait for it. 1.8.0's summary step removes the proposal file right after the executor, so the
  job's `exists:` rule still sees the file on the executor's commit.
- Live flow mode (`TURNIKE_ENDPOINT` in the flow environment) publishes no proposal commit, so `verify_gate`
  fails closed (ESCALATE) there whenever the target policy has verify rules.
- The executor's chain may hold at most 5 commits and no merge commit; the diff of one commit is its own diff, of
  several the compare from the proposal commit (a compare that timed out counts as an unreadable diff).
- A diff list as long as the API reader's page cap (2000 entries) is held as possibly cut, but GitLab's compare
  answer does not say when its own file limit (1000 files by default) dropped entries below that length, and
  neither read can see files past such a limit. A commit that large is far over the diff budget anyway
  (`verify_diff_too_large`).
- The baseline test report (the proposal pipeline's JUnit) is read without a separate error signal: a read
  failure there looks like "no cases before", so a report that lost its cases is then not `tests_disappeared`
  (the formerly failing test is still `tests_still_failing`).
