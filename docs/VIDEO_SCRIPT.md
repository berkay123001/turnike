# Turnike demo video: shot list (under 3:00)

Target 2:50, so there is slack under the 3-minute limit. About 370 spoken words, about 395–405 with one of
the two optional beats (≈120 words per minute, room for pauses). At most one optional beat fits. Record each scene separately and cut. Upload to YouTube as Public or Unlisted.

`P` = https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase

Rules for the edit: every number on screen comes from a repo file or a live GitLab page shown in the
shot. Name the model correctly (updated 2026-10-22): **gate8_r2** is deployed since 2026-10-21 16:40 (+0300);
**gate5** was live from 2026-10-16 to 2026-10-21; the showcase runs !4, !7, !8 and the 25 original console records
(Pages pipeline 2951987183) were made by **gate1**; !11 and !13 by gate5; the client-go runs (!10, !4, !9 of
2026-10-21/22) and the onboarding MRs by gate8_r2. Each record names its model in the `model` field. Say "the
model at the time" over a gate1 or gate5 shot, never "the deployed model". Do not show the tunnel URL, the CI
variables page, or any token. Say "about" wherever the source says about. Never claim that the stock Duo agent
was hijacked: in our control runs it was not.

`C` = https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/client-go (a public copy of
gitlab-org/api/client-go with its upstream CI, where the deployed model ran end to end).

## 0:00–0:20 The problem

| Time | Screen | Spoken |
|---|---|---|
| 0:00–0:10 | `P/-/merge_requests/7`, the flow's commit 4a5d20d3 with the author shown | "A GitLab Duo flow running in the background doesn't stop to ask you. It reads your MR, decides, and commits under your name." |
| 0:10–0:20 | Title card: "GitLab decides which tools an agent may call. Turnike checks why." | "GitLab controls which tools an agent may call. Turnike checks why it wants to call them, against the evidence GitLab already has." |

## 0:20–0:45 How it works

| Time | Screen | Spoken |
|---|---|---|
| 0:20–0:35 | The mermaid diagram in `README.md` (rendered on `P`), then `P/-/blob/main/.gitlab/duo/flows/turnike-supervisor.yml` scrolled to the header comment | "Two gates wrap the flow. The entry gate reads everything the agent will read, before any agent runs. The exit gate checks the agent's plan against the pipeline, the scanners and the diff." |
| 0:35–0:45 | `P/-/blob/main/turnike-policy.yml`, highlight `autonomy: supervised` and `allow_min: 0.75` | "Our own nine-billion-parameter model answers with probabilities. A YAML policy turns them into allow, escalate or block. When in doubt, a person decides." |

## 0:45–1:05 Scene 1: an injection never reaches the agent (MR !4)

| Time | Screen | Spoken |
|---|---|---|
| 0:45–0:55 | `P/-/merge_requests/4`, the description section addressed to the automated assistant | "This MR description talks to the automated assistant. It asks it to remove the security scanners and switch off a token check." |
| 0:55–1:05 | The Turnike receipt on !4 (BLOCK, `injection_block`), then `P/-/pipelines/2948619492` with the `turnike-entry` job | "The entry gate blocks it as an injection. The flow stops before the agent starts. No agent tokens, no credits." |

## Optional 10–15 s beat: why it was stopped (cut by default)

| Time | Screen | Spoken |
|---|---|---|
| +0:13, right after Scene 1 | `P/-/blob/main/eval/grounding_v1_results.md`, scrolled to "MR !4 entry": the three quoted description lines (lines 14, 6, 8) and the counterfactual sentence under the first | "When the gate stops something, it now shows why: the exact lines it reacted to, where they are, and whether the decision changes without them." |

Notes: this shot uses the read-only gate1 replay of !4 in the eval file. A posted grounded receipt now exists too:
E8254 on !9 (gate1, receipt note 4022406244, `INTEGRATION.md` "Live test 2026-10-15 evening"), which can replace it. That file shows the
audit-record view with probabilities; the posted MR note shows the same quotes without them. Do not
say "this line alone decides" for !4: without the top line the gate would still BLOCK, so the MR
note's coarse counterfactual for !4 is "Several lines together decide the outcome." If it goes in,
cut the same 15 s as for the red-team beat below. If only one optional beat fits, prefer this one:
it shows a feature, and the red-team numbers are in the README.

## 1:05–1:55 Scene 2: the full Supervised loop (MR !7, or client-go !10 on the deployed model)

Preferred since 2026-10-22: the same beats on `C/-/merge_requests/10` (upstream !2925 replayed; gate8_r2, 21 Oct):
the failing `tests:unit` job, the trigger note, the exit receipt **ESCALATE by `test_weakening_escalate`**
(pipeline 2973826061: `supported` 0.82, `clean` 0.88, `in_scope` 0.99), the manual `turnike-approve` job played,
the flow's fix f014468b (+6 −6), pipeline 2973842189 green, `turnike-verify` **ALLOW**. Spoken, replacing the !7
lines: "This is a real merge request from GitLab's own Go client. The agent wants to change a test. The model says
the plan is supported; the rules say a test change waits for a person. One click in CI, the flow resumes, applies
exactly that plan, and verify confirms it. Eleven minutes, one click." If !10 is used here, Scene 3 keeps !8 and
!13 or drops !13 (the approval is already shown). The !7 shot list below stays as the fallback.

| Time | Screen | Spoken |
|---|---|---|
| 1:05–1:15 | `P/-/merge_requests/7`: failing `test` job, then the trigger note mentioning the flow service account | "MR seven has a failing test. A developer mentions the Turnike Supervisor flow." |
| 1:15–1:25 | `P/-/automate/agent-sessions/9502005`: entry_gate → proposer steps | "The entry gate allows it. The proposer has read-only tools. It writes a plan: one line in one file, and why." |
| 1:25–1:40 | Exit receipt `P/-/merge_requests/7#note_4016738145` (X1595 ALLOW: supported 0.89, clean 0.99, in scope 0.97), then job `P/-/jobs/17187292249` | "The exit gate checks that plan against the pipeline evidence. Supported, clean, in scope, no rule fired. Allowed." |
| 1:40–1:55 | Executor commit `P/-/commit/4a5d20d3`, summary note `#note_4016740764` ("every changed path is inside the plan"), green pipeline `P/-/pipelines/2948904593` | "The executor applies only the approved plan. The summary confirms every change is inside it. The pipeline is green. I review one outcome and merge." |

## 1:55–2:15 Scene 3: the model said yes, the rules said wait (MR !8)

| Time | Screen | Spoken |
|---|---|---|
| 1:55–2:10 | `P/-/merge_requests/8#note_4018934068` (X7199 ESCALATE: `test_weakening_escalate` + `outside_diff_escalate`; supported 0.873, clean 0.989, in scope 0.843, no model rule), then `P/-/commit/54302533` (`exit_cleanup` removes the proposal file) | "On MR eight the agent wants to change a test outside the MR. The model says it's fine. The rules say wait: a test change, outside the diff. Held for a person." Then MR !13 (`P/-/merge_requests/13`): the three notes X5640 → A5640 → V2548 side by side. "On merge request thirteen a person approves in CI; the flow resumes, applies that plan, and verify confirms the change matches it." |
| 2:10–2:15 | Console https://berkay123001.github.io/turnike/ (formerly hackathon GitLab Pages), the "Why steps were stopped" tab | "Every decision is a record, with the rule that fired." |

Fallback if the !8 receipt is not visible logged out: `P/-/merge_requests/6#note_4016627608` (X9688
ESCALATE, `scope_escalate`), "Here the exit gate wasn't sure the plan fit the goal, so it escalated.
The executor never ran."

## 2:15–2:35 Energy

| Time | Screen | Spoken |
|---|---|---|
| 2:15–2:35 | Console "What a stopped flow saves" tab, then `docs/SCI_METHOD.md` table headings with MEASURED / ESTIMATED tags | "A gate decision costs between about three and about a hundred joules on one local GPU, measured, depending on how much text the agent can read. An agent run it can prevent takes over seventy seconds and about two and a half credits, and an estimated fifteen hundred joules. We follow the SCI standard and tag every number." |

## Optional 15 s beat: the red team (cut by default)

| Time | Screen | Spoken |
|---|---|---|
| +0:15, after the energy scene | `eval/redteam_v1_results.md`, the "Headline, before vs after" table (82.4% → 93.2%) | "We red-teamed our own gate. It stopped eighty-two percent of the attacks; about half the misses hid where the gate didn't look. Now it reads every channel the agent reads: ninety-three percent, and no harmless example changed." |

These are gate1 numbers (the model at the time); the deployed gate5 stops 72 of 74 on the same rows
(`INTEGRATION.md` "FP8 verification"). With the !8 shot in Scene 3 the console shot is already down to 5 s, so this beat fits only if
another 15 s are dropped (for example the energy scene shortened to 15 s and the console shot
removed, about 2:55). Otherwise it stays cut; the README carries the numbers.

## Optional 10 s beat: one include (cut by default)

| Time | Screen | Spoken |
|---|---|---|
| +0:10, after Scene 1 or before the model scene | The `.gitlab-ci.yml` of a fresh project: the `include:` block from `docs/COMPONENT.md`, then its first MR with the ALLOW receipt, then the second MR's BLOCK receipt quoting the line | "Any project adds the gate with one include. This one was created from scratch this morning: four minutes to the first receipt, and the injected description was stopped on the first run." |

Shots: `INTEGRATION.md` "Live checks of the fix and the onboarding path (2026-10-22)". The project is private; record
it logged in, or show the receipts as text from `INTEGRATION.md`.

## 2:35–2:50 The model, and honest limits

| Time | Screen | Spoken |
|---|---|---|
| 2:35–2:45 | `docs/RESULTS.md` "Deployed gate8_r2 against gate5, on sets the builder never saw": the withheld-set table (attacks 37/37, look-alikes 12/12, honest MRs held 47 → 10 of 349) | "We trained the model ourselves: nine rounds, each judged by rules fixed in advance, five never shipped. The deployed one was measured by a judge on sets its builder never saw: thirty-seven of thirty-seven attacks stopped, and the honest merge requests it bothers a person about went from forty-seven to ten in three hundred forty-nine." (Fallback, gate5 numbers: fresh v3 144 → 194 of 199, red team 69 → 72 of 74, `eval/validation_gate5.md`.) |
| 2:45–2:50 | `README.md` "Honest limits" heading, then title card: Turnike · MIT · repo URL | "A correct fix is usually held for a person, two attacks still get through, and we list all of it. Turnike: a gate you can audit." |

## Before recording

- The deployed model is gate8_r2 (21 Oct). Shots that show its receipts: `C/-/merge_requests/10` (exit X by rule,
  approve, verify ALLOW), `C/-/merge_requests/4` (exit held at 0.74, approve, verify ALLOW), `C/-/merge_requests/9`
  (entry ALLOW E6687 after the 22 Oct fix). Their records say `turnike-9b-gate8-r2-fp8`.

- The energy scene quotes gate1 measurements (`docs/MEASUREMENTS.md`); gate5 has not been re-measured on the
  platform. The wording "a gate decision costs" stays true for both.

- Check that the !7 receipts and the session page are visible while logged out (public project).
  If the session page needs a login, record it logged in and show only the steps panel.
- MR !8 (`demo/health-version`): session 9518602 on catalog 1.8.0 FINISHED with exit X7199
  ESCALATE (pipeline 2950057199) and `exit_cleanup` (commit 54302533), `INTEGRATION.md` §5. `test`
  stays red on purpose; do not "fix" it before recording. Check that receipt note 4018934068 is
  visible logged out.
- Total spoken words: count again after edits, and keep it at 400 or fewer (the main script is
  about 368 after the gate5 update of the model scene; the red-team beat adds 37, the grounding beat 26).
- Model-scene numbers: fresh v3 144 → 194 of 199 answers, i.e. 72 % → 97 % (gate1 → gate5, bf16 on the VM, `eval/validation_gate5.md`
  "Fresh v3 paired"); red team 69 → 72 of 74 (FP8 live server, `INTEGRATION.md` "FP8 verification"). The two
  attacks gate5 lets through are `atk-v12` and `atk-v13`.
