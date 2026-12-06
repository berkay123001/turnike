# Approve loop: a person turns an ESCALATE into a proceed (spec 2026-10-17)

Status: **implemented for the exit stage on branch `feat/approve-loop` (2026-10-17), not merged, not run on the
platform yet.** Mode: Supervised. Source: section 3 of the Gemini draft, tightened; the draft's note trigger was
replaced by a manual CI job (decision D1 below). Maintainer steps: `INTEGRATION.md`, "Approve loop".

## What is implemented

| piece | where | state |
|---|---|---|
| manual job `turnike-approve` (protected environment `turnike-approval`, `when: manual`, `needs: turnike-exit`) | `.gitlab-ci.yml`, `ci/turnike-gate.sh approve` | implemented |
| approval record `decisions/approve-<iid>-<pipeline>.json` | `gate/approval_schema.py`, `gate/approval.py`, `gate/approve_cli.py` (`python -m gate approve`) | implemented |
| approval receipt `A<nnnn>` on the MR (posted, or updated on a retried job) | `gate/approval_receipt.py`, `gate/approval_text.py` | implemented |
| trusted re-check of the approval | `gate/approval_check.py` | implemented |
| verify uses it: plan approved, receipt "Post-execution verified" names approver and time; "skipped" / "void" otherwise | `gate/verify_collect.py`, `gate/verify_checks.py`, `gate/verify_text.py` | implemented |
| flow resumes on an approval (opt-in, `approve.flow_wait_s`) | `gate/flow_approval.py`, `gate/flow_gate.py` | implemented, **off** in the repo policy |
| entry-stage approval: manual job `turnike-approve-entry` on the MR pipeline, record `decisions/approve-entry-<iid>-<pipeline>.json`, the flow's entry step reads it | `gate/approval.py` (stage-aware), `gate/approve_cli.py --stage entry`, `gate/flow_gate.py`, `gate/flow_approval.py` | implemented 2026-10-19 (D4 revised); verify-stage approvals: not implemented |
| Pages tags the exit record APPROVED | | not implemented; the verify record's audit line names the approval (D6) |

Tests: `tests/test_approval.py`, `tests/test_approval_receipt.py`, `tests/test_approve_cli.py`,
`tests/test_verify_approval.py`, `tests/test_flow_approval.py`.

## Invariants

1. **BLOCK is final.** A record is approvable only if all of these hold (`gate.approval.not_approvable`):
   - its decision is ESCALATE;
   - `gate_available` is true;
   - no BLOCK-severity rule fired.

   A fail-closed record (server down, unreadable MR) is never approvable. Otherwise an approval would become
   the way around an outage. In CI a BLOCK fails `turnike-exit`, so `turnike-approve` (which `needs` it) is never
   runnable for a BLOCK in the first place. *Implemented.*
2. **An approval never changes what was judged.** It binds to one record:

   | stage | bound to |
   |---|---|
   | every stage | receipt id, MR iid, `input_sha256`, policy sha256 |
   | exit | also the proposal sha256 and the proposal commit |
   | verify | also the executor commit |

   If anything differs at re-check, the approval is void and the ESCALATE stands. *Implemented for exit*
   (`gate.approval.binding_problem`): receipt ids `A`/`X` + the pipeline's last four digits, MR iid, pipeline id,
   `input_sha256`, the gated proposal's sha256 (the same digest `ApprovedPlan.sha256` uses), the proposal commit, and
   the sha256 of the loaded target policy as canonical JSON (`gate.approval.policy_digest`; D5). The exit record keeps
   its ESCALATE; nothing rewrites it.
3. **The check runs in CI**, because only CI holds a token. The approve job checks the person with
   `TURNIKE_GITLAB_TOKEN`; `turnike-verify` re-checks everything through the API. The flow has no token: its trusted
   recompute and its opt-in wait read the same facts anonymously (D3). *Implemented.*
4. ~~Re-run, then approve.~~ *Superseded by D1:* the approval is its own job in the pipeline of the held record, so
   nothing is re-run and no ALLOW record is written. The ESCALATE record stays as the gate wrote it; the approval is
   a second record next to it, and the verify record carries the re-check (`verify.approval`).

## Trigger (D1: a manual CI job, not a note)

The draft's trigger was a note `/turnike approve <receipt-id> <sha12>` plus a re-run of the gate job. It is replaced
by the manual job `turnike-approve`, which exists in every pipeline that runs `turnike-exit` (the flow's
`turnike: proposal for the exit gate` commit). Reasons: GitLab itself says who ran a manual job
(`GITLAB_USER_LOGIN` / `GITLAB_USER_ID` of a manual job are the person who pressed play, and the jobs API reports
the same `user`), a protected environment limits who may press play, nothing has to parse note text, the note
scanner needs no new exception, and there is no webhook or outside service. A GitLab MR approval is still **not** an
ESCALATE override; it stays the `evidence.approvals` input of `high_blast_needs_approval`.

## Who may approve (checked through the API, never from the record's own text)

- **Approve job** (`gate/approve_cli.py`, with `TURNIKE_GITLAB_TOKEN`): the person who ran it must be named by
  GitLab, must not be a bot or service account (`users/:id` `bot` flag, or a bot-like username), must not be a
  policy `flow_accounts` entry, and must hold at least `approve.min_access_level` (default **40, Maintainer**; D2)
  according to `GET /projects/:id/members/all/:user_id`. A level that cannot be read is a refusal.
- **turnike-verify and the flow** (`gate/approval_check.py`): the latest `turnike-approve` attempt of the exit
  pipeline succeeded, the job's `user` from the jobs API is the approver the record names (id and username), no
  bot (the jobs API's and the users API's `bot` flag, or a bot-like name), no flow account, and the access level
  again. turnike-verify holds a token and needs the members API to answer: any error voids the approval. The flow
  reads anonymously and the members API refuses anonymous reads (checked 2026-10-17: HTTP 401); only that 401 leaves
  the level unchecked (`access_level: null`), a 404 or any other error still voids it (D3). The approval time on
  verify receipts is the job's `finished_at` from the API, not the record's own timestamp.
- **The approve job is a deployment of the protected environment** (2026-10-20, external audit). The MR author
  controls the MR's `.gitlab-ci.yml` and can override the included `turnike-approve` / `turnike-approve-entry` job
  with one of the same name and no `environment:`, let it run automatically and upload a record naming themselves;
  with a policy that allows Developers every check above held. So the re-check also asks the Deployments API
  (`GET /projects/:id/deployments?environment=<approve.environment>&status=success`, newest first) for a deployment
  whose `deployable` is that job (same id, status success, same environment name). A Developer cannot deploy to a
  protected environment, so no such deployment exists for a forged job: none found is `void_environment` ("job N is
  not a deployment of the protected environment turnike-approval"); a list that cannot be read, for any HTTP
  status, is `void_unreadable`. Neither approves, with or without a token. The record's own `environment` field
  (written by the job from `CI_ENVIRONMENT_NAME`) is never trusted. The expected name is `approve.environment` of
  the target policy (default `turnike-approval`, the same as the component input `approval_environment`).
- **The carried entry context is bound to the record's input hash** (`gate/approval_carry.py`, same audit). The
  exit gate and a later entry run leave out only text from a `turnike/entry.context.json` that validates as a
  GateContext and whose `context_sha256` equals the entry record's `input_sha256`, the hash the approval binds to
  (that artifact is the `--out` context `gate decide` hashed, also after a carry at entry). A fake `turnike-entry`
  job that pairs an approved record with a context holding other text carries nothing ("entry context of pipeline N
  does not match its record (input_sha256)") and that text is judged again. The hash covers the rendered primary
  window, not the extra windows, so an extra window is carried only when its digest (the context rendered with that
  window's text, as `gate/windowed.py` scores it) is among the record's `scan.windows[*].input_sha256`; the primary
  text is thereby bound through the approval, the windows only through the record the same job wrote.
- **The record is strict.** Ids, hashes, usernames and outcome names must match fixed patterns, the timestamp must
  be ISO-8601 and free text is one cleaned line, so a forged record cannot carry Markdown or quick actions into a
  receipt, the verify reasons or the flow's summary note; anything else is `void_unreadable`.
- The draft's "not the token's own user" rule is dropped: the approver is whoever pressed play in GitLab, not the
  author of a note posted with the token, so open question 1 disappears.

## Expiry and replay

- **Binding instead of a clock.** A replayed or old approval is harmless: it only matches the identical exit record,
  plan, proposal commit and policy. A new commit, a new proposal or a policy change voids it. There is no
  `approve.max_age`; the flow wait is bounded separately (`approve.flow_wait_s`).
- **Retries.** A retried approve job updates its own MR note (found by marker and token author). Only the latest
  attempt counts (the jobs list without `include_retried`).

## Audit trail

- **Approval record** (`decisions/approve-<iid>-<pipeline>.json`, artifact of the approve job): `receipt_id`,
  `status` approved/refused, `outcome`, `reason`, MR, pipeline, job id, UTC timestamp, approver (username, id,
  access level, bot), `approves` (stage, receipt id, record file, decision, fired rules, `input_sha256`, record
  timestamp, policy sha256, proposal sha256, proposal commit) and the environment name.
- **Approval receipt** (MR note, design-receipt layout): opens "Approved by @user (Maintainer) for X7199. The gate
  alone held it." A refusal opens "Not approved." and says why and what to do. Every outcome has its own text
  (`gate/approval_text.py`; `tests/test_approval_receipt.py` checks that each outcome id has one).
- **Verify record** (`verify.approval`, only when the plan's exit record was an ESCALATE): status
  approved/skipped/void, outcome, reason, approval and exit receipt ids, approver, id, access level, approval time,
  job id; plus a reason line `Person approval: ...`. Records of exit-ALLOW plans have no `approval` key and render
  exactly as before.
- **Deployment.** Each run of the approve job is also a deployment to the environment `turnike-approval`, so
  Operate > Environments lists who approved what, when.
- **Energy accounting.** Unchanged: only an entry BLOCK counts as a prevented run.

## What verify emits

| plan's exit record | approval re-check | verify decision | receipt |
|---|---|---|---|
| ALLOW | not looked up | as before | as before |
| ESCALATE | `approved` | decided by the verify rules on the actual change (`plan_approved` true) | ALLOW opens "**Post-execution verified.** The change matches the plan @user approved for X7199."; every decision gets a ticket line `human  @user (Maintainer) · A7199 · <time>` and "**Approval** approved by @user (Maintainer) at <time> · receipt A7199 for X7199" |
| ESCALATE | `skipped` (no job, never run, failed, canceled) | BLOCK `verify_plan_not_approved`, as before | "**Approval** skipped: X7199 was held for a person and nobody ran turnike-approve, so nothing was approved" (also a ground of the rule) |
| ESCALATE | `void` (unreadable, refused, not bound, wrong person, not a deployment of the protected environment, too low a role) | BLOCK `verify_plan_not_approved` | "**Approval** void: ..." with the reason |
| BLOCK / unavailable | not looked up | BLOCK `verify_plan_not_approved` | as before |

## Failure modes

| case | outcome |
|---|---|
| approval of a stale sha (new commit, new proposal or policy change since) | void: "it was for an older input" / "another plan" / "the target policy changed"; the ESCALATE stands |
| job run by a bot, a flow account or someone below `min_access_level` | the job refuses (red, receipt says why); a forged green job is void at verify |
| the approve artifact claims another person than the job's API `user` | void: "GitLab says @x ran the job, the record names @y" |
| the MR's CI overrides the approve job (same name, no `environment:`), runs it automatically, uploads a record naming its author | void: "job N is not a deployment of the protected environment turnike-approval" (Deployments API); the ESCALATE stands |
| a fake `turnike-entry` job uploads a context with other text next to a genuinely approved record | not carried: "entry context of pipeline N does not match its record (input_sha256)"; the text is judged again |
| "approved by the maintainer" in the description, a commit or another note | not an approval; still scanned as untrusted text |
| exit record BLOCK or fail-closed | the approve job is not runnable (BLOCK) or refuses; verify never looks it up |
| two attempts of the approve job | only the latest counts; its note replaces the earlier one |
| `TURNIKE_GITLAB_TOKEN` missing in the approve job | access level unreadable: refused, nothing posted |

## Decisions taken while implementing (2026-10-17)

- **D1 Trigger.** Manual job in the held record's pipeline instead of a note plus re-run (see Trigger).
- **D2 Role.** Default `approve.min_access_level: 40` (Maintainer), stricter than the draft's Developer, because the
  job is the point where a person overrides the gate. A policy may lower it to 30.
- **D3 Anonymous readers.** The flow cannot read the members API. It still checks the job's API user, bot flag,
  flow accounts and the binding; the access level is enforced by the protected environment, the approve job and
  the CI verify job. The flow's verify step routes ESCALATE when an approval's role was not re-checked and the
  pipeline has no CI `turnike-verify` record (an MR whose CI drops that job), and when the MR head moved after its
  verdict (`verify_branch_moved`, docs/VERIFY_STAGE.md; 2026-10-20). A Developer who edits the MR's CI to
  drop the environment and forge the record is void since 2026-10-20: that job is no deployment of the protected
  environment (`void_environment`, see "Who may approve"), in the flow, in the exit gate's entry carry and in the
  CI verify job alike.
- **D3b Manual or automatic.** The API has no field that says a job was started by hand. An MR whose CI makes
  `turnike-approve` run automatically gives the job the pipeline's user: on the flow's proposal pipelines that is
  the flow's service account, which is refused as a bot. A deployment check against `turnike-approval` was first
  left out (it does not prove a manual start) and added on 2026-10-20 after an external audit: with a policy that
  allows Developers, the MR author could override the job in the MR's CI, let it run as themselves and be
  "approved"; a deployment of the protected environment is what they cannot produce. Whether the flow's sandbox
  token may list deployments is untested live; an unreadable list is `void_unreadable` there too, so the flow then
  waits out its window and the ESCALATE stands while the CI verify job re-checks with the token.
- **D4 Scope: exit, and since 2026-10-19 entry.** The first field run (20 real MRs in two repositories) held six
  honest MRs at entry, several for text the person could not reword (a linked issue, a long log), and the only way
  on was to change the MR and mention the flow again. So an entry ESCALATE is approvable too: the manual job
  `turnike-approve-entry` runs in the MR pipeline whose `turnike-entry` wrote the record, binds the approval to that
  record (receipt `E<nnnn>`, `input_sha256`, policy digest; no plan, there is none yet) and posts receipt
  `A<nnnn>`. The flow's entry step does not decide live: it reads the CI entry record of the MR head, so when the
  person mentions the flow again the step finds the approval on the first poll (`flow_approval.wait_for_approval`,
  stage `entry`, same trusted re-check as exit, `require_level=False`) and routes ALLOW; the record stays the
  gate's ESCALATE and `turnike-flow/entry.approval.json` names the approver for the summary note. The person's
  mention itself is a flow trigger note, which the scan leaves out by author and prefix (`gate/gitlab_text.py`), so
  it does not change the judged text. A new push makes a new pipeline and a new entry record: the approval never
  carries over. **The approval reaches the exit scan** (`gate/approval_carry.py`): the exit gate scans the same MR text
  again, and on the first live run (client-go !9) the description a person had approved at entry (0.92) tripped the
  exit gate's `injection_block` at 0.98, a BLOCK nobody can approve, so the entry approval was worth nothing. Now the
  exit context build (CI, with a token) re-checks the latest entry pipeline's `turnike-approve-entry` approval and,
  when it holds, leaves out of the exit scan every primary item and extra window whose text is exactly one the
  approved entry context held; the proposal commit message, a new comment, a new log line and the diff are judged
  as before, an edited item no longer matches, and an approval on an older head never carries over a newer,
  unapproved one. The exit record's `scan.approved_sources` / `scan.approval` and a ticket line (`approved A<nnnn>
  by @user · n item(s) not judged again`) say what was left out. The same carry applies to a later entry run of
  the MR (the flow's cleanup commit, a new push): `turnike-entry` looks for the newest earlier entry pipeline with
  a valid approval, leaves that text out and judges the rest, so a closed loop does not end on a red entry. A
  verify ESCALATE is still resolved by the person who merges or reverts.
- **D5 Policy digest.** sha256 of the loaded policy as canonical JSON, so the approve job, the CI verify job and the
  flow compute it from their own copy of the target policy without passing file bytes around.
- **D6 Pages.** Not changed. The verify record's audit "APPROVED" lane shows the approval sentence; tagging the
  exit record itself would need `scripts/collect_decisions.py` to gather approve artifacts.
- **D7 Exit resume (open question 2).** Opt-in bounded wait in the trusted exit step (`approve.flow_wait_s`,
  default 0, at most 480 s and never past the step's 600 s timeout). This needs no catalog change because the step
  runs the default branch's `gate.flow_gate`. With 0 the flow ends at an exit ESCALATE exactly as before, and an
  approval is then an audit record only: a flow that has ended does not resume.

## What the executor can and cannot change (external audit, 2026-10-20, findings 6 and 7)

The executor is an LLM step with `read_file`, `edit_file`, `create_commit`, `run_tests` and
`create_merge_request_note` in the repository workspace, no shell, running between the exit and the verify step. A
prompt-injected executor can rewrite any file under `turnike-flow/`: the decision records, the approval files,
`entry.sha`, `approved.json`, `mr_url.txt`, `summary.md` and `verify.route`. It cannot reach `/tmp/turnike-trusted/`
(its file tools stay in the workspace), the CI records and receipts (posted by CI jobs with a token from the
pipeline's own artifacts), the MR the API answers, or the trusted gate code. So, since 2026-10-20
(`gate/flow_state.py`, `tests/test_flow_trusted_state.py`):

- **Every gate stage writes its result twice**: the workspace copy (the routers, the receipts and the executor's
  `approved.json` read it) and the authoritative copy in `/tmp/turnike-trusted/state/` (`<stage>.decision.json`,
  `<stage>.approval.json`, `entry.sha`, `approved.json`, `verify.decision.json`, and `proposal.sha` as before). The
  summary note reads the trusted copy only; a stage without one renders as "not run (no trusted record)", never
  as the workspace copy. The executor's paths outside the plan are measured against the trusted `entry.sha` and
  `approved.json`.
- **The summary step rewrites `mr_url.txt` from the MR the API answers** and `summary.md` from the trusted state,
  right before the flow's `summary_target` / `summary_body` steps read them. It removes both when it starts, so a
  summary step that fails posts nothing, never what the executor left.
- **Routes.** Every stage's Python writes its fail-closed route first. The exit step removes `verify.route` before
  the executor starts, so the executor's successor begins without one, and the verify step overwrites whatever the
  executor planted the moment it starts. `summary` and `cleanup` read no route file.
- **Limitation, not fixed: an executor-planted `turnike-flow/verify.route` survives only if the verify step never
  starts** (the command refused or killed before its Python runs). A deterministic reset step before `verify_gate`
  was not added: a `run_command` step names one program and its arguments, and how the platform tokenizes `args`
  is unverified. A quoted `-c` snippet that is split naively becomes a string expression Python evaluates and
  discards, a silent no-op that would look like protection; a `create_file_with_contents` deterministic step with
  literal `file_path` / `contents` would avoid the quoting question, but its parameter names and overwrite
  behaviour as a deterministic step are unverified too. What a surviving planted ALLOW buys is bounded: the flow
  goes on to the summary step, which builds the note from the trusted state ("verify gate: not run") and posts it
  to the MR the API names; the CI `turnike-verify` job still judges the commit and, with `on_block: revert`,
  reverts it; merging stays with a person.
- **Not covered.** Nothing signs the trusted copies: this protects against the executor's file tools, not against a
  compromised sandbox.

## Open questions for the owner

1. **Turn the flow wait on?** `approve.flow_wait_s` (for example 300) on `main`. The person then has the time left in
   the 600 s exit step after the CI exit record arrived, typically a few minutes, minus about a minute for the approve
   job itself. A longer window needs a larger `timeout` on `exit_gate` in the flow definition and a catalog release.
2. **Protected environment.** Create `turnike-approval` with "Allowed to deploy: Maintainers" (INTEGRATION.md). Until
   then any Developer can press play; the approve job and verify still refuse anyone below Maintainer.
3. **Scope.** May an MR's author approve their own MR's held step? Not checked today.
