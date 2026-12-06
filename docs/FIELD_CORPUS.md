# Field corpus: real decisions, replayed against the current code

`scripts/field_corpus.py` keeps the inputs of real decisions and replays them, so a change to the gate can be
measured on what the gate actually met in the field, not on one anecdote. Two halves, with different reach:

- **rebuilding the contexts** (offline, no model) runs in CI: the `test` job of `.gitlab-ci.yml` runs
  `python scripts/field_corpus.py replay` with every change and fails when a recorded context no longer rebuilds;
- **deciding them again on a model** and comparing with `expected` is a workflow a person runs (it needs an
  endpoint and a key); no CI job runs it yet.

## What a corpus entry is

`eval/field_corpus/<project>-<mr>-<stage>.json.gz` holds, for one merge request and stage:

- **the recording**: every GitLab read the context builder made (merge request, diffs, commits, notes, pipelines,
  jobs, failing job traces, linked issues, raw files), by exact request key (path and escaped query), in the shape
  of the test fakes (`gate/gitlab_recording.py`, `tests/gitlab_fakes.py`); failed reads are kept with their HTTP
  status, transport failures (timeouts, resets) as status 0; writes are never recorded or replayed;
- **pipeline**: the pipeline the context was built from (`--pipeline`, else the MR's head pipeline at record time);
- **the target branch's policy** at recording time, and the proposal for an exit stage;
- **expected**: the decision Turnike posted for that stage *and that pipeline*, with its id and the calibrated
  `instruction_trust`, and `bound: true`. Only a receipt note written by the receipt account (`--receipt-author`,
  else the token's own user from `GET user`, kept as `receipt_author`) whose closing marker
  `<!-- turnike-receipt stage=<stage> pipeline=<id> -->` names that pipeline counts: anyone who can comment can
  post a note that looks like a receipt, and a receipt for another pipeline judged other inputs. When none
  matches, `expected` is null and `expected_reason` says why; the script never falls back to a nearby receipt;
- the MR head, a title and a note on where the MR comes from.

**Migration note.** Entries recorded before this change (the 24 recorded on 2026-10-19, 09:46-09:51 UTC) carry
the latest receipt of that stage on the MR, not a pipeline-bound one: their `expected` has no `bound`, their
`pipeline` is null, and replay shows them as `bound no`. Re-recording them needs a token; until then a
difference from such an expectation may be a different pipeline's verdict rather than a regression.

### What a recording may contain

A recording is redacted whenever it is written (`RecordingReader.recording()`, `write_recording`; `record`
redacts the whole entry): in every dict key and string value of the JSON reads, the raw reads and the GraphQL
data, GitLab token shapes (`glpat-`, `gldt-`, `glcbt-`, `glrt-`, `glptt-`, `glsoat-`, `glffct-`, `gloas-`, `glft-`,
`glimt-`, `glagent-`, `GR1348941`), the values after `PRIVATE-TOKEN`, `JOB-TOKEN`, `X-Gitlab-Token`, `CI_JOB_TOKEN`
and `Authorization: Bearer`/`Basic` (quoted or not), credentials inside URLs (`scheme://user:pass@host`, or a
20+ character token as the user), the query parameters `token` and `*_token` (`private_token`, `access_token`,
`job_token`, `feed_token`, ...), and the exact current values of `TURNIKE_GITLAB_TOKEN`, `TURNIKE_API_KEY`,
`GITLAB_TOKEN`, `GITLAB_OAUTH_TOKEN`, `CI_JOB_TOKEN` and `DUO_WORKFLOW_SERVICE_TOKEN` (when set and at least 8
characters, wherever no other token character touches them) become `<redacted>`. `GET user`, the token's own
account with its private e-mail addresses and identities, is kept as `id` and `username` only.

Nothing else is removed. Whatever the gate's token can read about the merge request ends up in the recording:
diffs, notes, job logs, and the title, description and comments of linked issues, confidential ones included.
The CI runners keep the recording in the gate job's artifacts, so a project with confidential issues or private
code should not keep recordings in public artifacts: drop `--record-out` from `ci/turnike-gate.sh` (or
`component/turnike-component.sh`), which is the only switch. The projects recorded so far are public. The 24
checked-in entries were checked against the patterns above (not against the token values of the time, which the
check did not have): the only match is the runner's own already-masked `gitlab-ci-token:[MASKED]@` in six inkscape
job logs. They were recorded before the `GET user` reduction; on 2026-10-19 their `GET user` answers were cut to `id` and
`username` in place and the files re-serialized through the redaction (which changed nothing else in them). The git
history before that commit still holds the full answers (e-mail addresses, identities) of the recording account.

## Commands

```bash
# record one merge request stage from the live API (token: TURNIKE_GITLAB_TOKEN)
python scripts/field_corpus.py record --project 87793194 --mr 1 --stage entry --note "upstream inkscape !682 replay"
#   [--pipeline ID]            bind context and expectation to this pipeline (default: the MR's head pipeline)
#   [--receipt-author NAME]    whose receipts count (default: the token's user)

# rebuild every recorded context with this checkout, no network (contexts, scan windows, digests); CI runs this
python scripts/field_corpus.py replay

# decide them on a model server and compare with `expected` and with an earlier run
# (a replay is a burst of window calls: give it the server's eval key, which has its own rate budget)
TURNIKE_API_KEY_EVAL=... python scripts/field_corpus.py replay --endpoint http://127.0.0.1:8000 \
    --compare eval/field_corpus/runs/<earlier>.json --save eval/field_corpus/runs/<today>.json --strict

# the same with one policy for every entry instead of each entry's stored policy
python scripts/field_corpus.py replay --policy turnike-policy.yml --endpoint http://127.0.0.1:8000
```

Each entry is rebuilt and decided with the policy stored in it (the target branch's policy when it was recorded)
unless `--policy <file>` is given, which replaces the stored policy text for every entry; a saved run names the
file it used.

Recording is wired into the CI entry and exit context collection: both CI runners (`ci/turnike-gate.sh`,
`component/turnike-component.sh`) pass `--record-out` and keep `turnike/<stage>.recording.json` in their
artifacts, so such a decision can be added to the corpus later without re-reading the API. The verify stage and
the decisions the Duo flow makes live are not recorded.

## Reading a replay

One line per entry: expected decision, whether that expectation is pipeline-bound (`bound`: yes, no for the
pre-binding entries, `-` when there is none), decision now, calibrated trust, window count, a 12-character digest
of the rebuilt context, and notes. A context digest that changed means the context builder changed what the model
sees (for example `drop_runner_sections` on 2026-10-19); a decision that changed with the same digest means the
model, the policy or the thresholds changed. Notes also say why an entry has no expectation, when the recording
holds conflicts (a request answered differently twice during recording; the first answer is kept and replayed)
and how many reads the builder asked for that the recording does not hold. Exit status 1 when a context cannot be
rebuilt or a decision differs from `expected` (the summary line says how many of those differences are against
an expectation not bound to its pipeline), and with `--strict` also when a decision or a context differs from the
compared run.

A replayed read must match its recorded key exactly; anything else is a 404, as in the test fakes, and is counted
in the row's notes, so a change in what the builder asks for shows up instead of being answered with another
request's data. A recorded transport failure replays as a transport failure, so the replay meets the same coverage
condition the live run met. The CI step fails only when a context cannot be rebuilt; a changed digest or a
missing read is reported, not failed, until a baseline run is kept for `--compare --strict`.

## Limits

A replay reproduces the *inputs* of a decision, not the moment: the recording is of the MR as it was when
recorded, which for MRs the flow later changed is the state after the flow's commits. A redacted value replays as
`<redacted>`, so a recording that contained a credential no longer rebuilds byte for byte. Since 2026-10-20 GraphQL
answers are recorded per query (`graphql_by_query`, keyed by operation name and variables; `graphql` still holds
the last answer for older readers). The 35 entries recorded before that hold one answer (the last): when the live
run asked both security queries, a replay serves the findings-detail answer to the summary query too, so the
security part of such a context is not the live one (14 entries: finsight-5..14, showcase-13/15/16/17, whose
dependency-scanning artifacts were 404 live). `gate/gitlab_security.py` reads an answer without any
`securityReportSummary` key, which only such a recording produces, as "no such report" (the reading these entries
had), so they replay unchanged; the strict reading (an unreadable artifact stays unreadable) would hold the
nine of them whose live decision was ALLOW. Open item, needing a re-record with a token (the full `GET user`
answers were cut from the 24 entries in place on 2026-10-19; the git history before that commit keeps them).
Grounding (the evidence lines of a receipt) is skipped on replay; it never
changes a decision. The corpus is as representative as what was put into it: on 2026-10-19 it holds 34 entry decisions from four projects (10 real upstream inkscape/extensions MRs, 10 real upstream gitlab-org/api/client-go MRs, 10 finsight scenarios, 4 showcase demos).
