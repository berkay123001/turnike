# Hold ledger: what people did with Turnike's holds

Every time Turnike holds a step (ESCALATE) and a person then runs `turnike-approve`, that approval is a label:
a person judged the hold unnecessary for that step. Every hold nobody approved, and every BLOCK, is
information too. The receipts Turnike posts on merge requests already carry all of it. The hold ledger reads
them back and counts, per rule, how often a hold was approved and what the verify stage said afterwards, so a
threshold or rule change can start from evidence instead of an anecdote.

It only reports. It never edits `turnike-policy.yml`, never approves anything and never posts to GitLab.

Code: `gate/receipt_parse.py` (reads one note back into a receipt, links approvals), `scripts/hold_ledger.py`
(CLI, GitLab reads), `scripts/hold_ledger_report.py` (the Markdown report). Tests: `tests/test_receipt_parse.py`
(fixtures are real MR notes, user name redacted) and `tests/test_hold_ledger.py`.

## What it reads

For each `--project`, every merge request (`state=all`) and every note on it, newest first, through GET requests
only. Both readers stop after 20 pages of 100; a list that reaches that cap is named under "Incomplete" in the
report (the oldest items are the ones missing). A note counts as a receipt when its first line is the marker
`<!-- turnike:receipt v1 · decision X1234 -->`. From each receipt it takes:

| field | where on the receipt |
| --- | --- |
| decision id, stage, pipeline | the opening marker; the closing `<!-- turnike-receipt stage=… pipeline=… -->` (fallback: the ticket header, then the id's letter) |
| outcome | the coloured badge (ALLOW, ESCALATE, BLOCK, APPROVED, NOT APPROVED); fallback: the ticket's last line |
| scores | the ticket lines `instruction_trust ██████░░░░ 0.65 clean` (two decimals, as posted) |
| rules | the ids under **Rules that fired** (the receipt shows at most three; "+N more" is counted, not named) |
| no-rule outcome | for a hold or BLOCK without a rule: `gate_unavailable` (the **Gate unavailable** line), `allow_min` or `escalate_default` (the evidence block's `rule allow_min` line, else the headline), else `no_rule` |
| approval | `approves X1234`, `rules …` (every rule, not only three), `by @user · Role`, and for NOT APPROVED what the job `found` |
| verify after an approval | the **Approval** line `… receipt A1234 for X1234` (fallback: the ticket's `human` line, the headline's "approved for X1234") |

Linking stays inside one merge request and joins only receipts the same account posted (CI posts every receipt
with one token, so a forged approval from another account links to nothing). An APPROVED receipt marks the exit
hold in the same pipeline (the approve job runs in the exit's pipeline), else the exit receipt with the id it
names; the first APPROVED receipt for a hold wins. The verify outcome is the last verify receipt that names that
approval, with the rules it held on. The approval ticket lists every rule, so it completes a hold whose receipt
showed only three.

A retried CI job posts the same receipt twice; the first post is kept and the repeat is counted. A note with a
receipt marker that is not read is skipped and counted by reason, never fatal: unknown version, no outcome, an
outcome that does not fit its stage, a summary, a note over 64 kB, or the plain fallback note
(`## Turnike Receipt`, posted when the designed receipt fails to render; it is counted, not parsed). Notes are
untrusted text: anyone who can comment can post a marker. Every pattern is bounded, so a hostile note costs linear
time. `--author` limits the ledger to the account your CI posts receipts with; the report lists who posted the
receipts and says so when more than one account did.

## What it writes

`eval/hold_ledger/ledger.json`: one row per receipt (project, MR iid, note id, posted at, posted by, decision id,
stage, outcome, scores, rules, no-rule outcome, approval fields, and for an exit hold `approved_by`,
`approval_id`, `verify_id`, `verify_outcome`, `verify_rules`), sorted by project, MR and time, plus the run's
counts (skipped notes by reason, repeats dropped, what was not read).

`eval/hold_ledger/report.md`:

- decisions by stage (ALLOW / ESCALATE / BLOCK) and approve-job outcomes;
- entry holds against exit holds. Only an exit hold has an approve step; an entry hold is resolved by rewording
  the MR or mentioning the flow again, which no receipt records, so the ledger cannot say whether it was needed;
- per rule (and per no-rule outcome): holds by stage, exit holds a person approved, and what verify said after
  the approval (ALLOW; held again on a rule; no verdict, meaning no verify receipt or verify failed closed);
- BLOCKs by rule;
- holds below the autonomy threshold (`allow_min`) with the lowest score each receipt shows;
- every approve job: which hold, which rules, who, and the verify after it;
- "What the numbers suggest": rules a person approved at least 50 % of the time over at least 3 exit holds,
  each with how many of those approvals had that rule alone (a person approves a hold, not a rule) and what
  verify said after them, with the rules it held on. It ends by saying it is a proposal for a person, not a change.

Every value taken from a note is written inside a code span, so note text cannot render as a link, an image or a
sentence of the report. The output is sorted (also across `--project` order) and the run date in the report's
header is the only date the script adds, so a re-run diffs cleanly.

## What it never does

- Write to GitLab: no note, no approval, no label. Only GET requests.
- Touch the policy: it does not read `turnike-policy.yml` and never proposes a value.
- Print a token. With `--token-env` (default `TURNIKE_GITLAB_TOKEN`) set, the token goes only into the
  `Authorization` header of the REST client (`gate/gitlab_api.py`). Without it, the script runs `glab api` and
  glab uses its own login.
- Count what it cannot read as evidence. Unknown shapes are skipped and listed; a project it cannot read is
  named in the report; it exits 1 only when no project could be read, and then writes nothing.

## How to run

```bash
# with a read_api token
TURNIKE_GITLAB_TOKEN=... python scripts/hold_ledger.py \
    --project 87538697 --project 87792822 --project 87793194 --out-dir eval/hold_ledger

# signed in with glab, receipts from one account since a date
python scripts/hold_ledger.py --project group/app --since 2026-10-15 --author ci-bot
```

`--project` takes an id or a path and can be repeated. `--since` takes an ISO date or time (UTC when no zone is
given) and filters on when the note was posted.

## Limits

- The sample is what was posted. Receipts posted before the approve loop existed have no approvals to find; an
  approval whose flow had already ended has no verify receipt after it.
- The scores are the receipt's two-decimal numbers, not the decision record's probabilities.
- A hold that fired more than three rules and was never approved keeps only the three its receipt shows.
- Approvals are attributed to every rule on the hold; the report says how many had the rule alone.
- Linking reads the ids the notes name. A verify receipt that names no approval is not linked to one.
- A verify hold after an approval is a hint, not a verdict on the rule: verify checks the executor's commit (tests,
  paths), not the reason the exit gate held the step.
- The plain fallback note is counted but not parsed, so its decision is missing from the per-rule counts.
- The author filter needs the account name; without it, notes from any account count as holds (links still need
  one poster), and the report says when more than one account posted.
