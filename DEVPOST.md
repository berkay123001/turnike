# Turnike: Devpost submission text

## Hackathon fields

| Field | Value |
|---|---|
| Project name | Turnike |
| Tagline | A calibrated decision gate that checks why a GitLab Duo agent wants to act, before and after it runs |
| Path | **A: Start Fresh** |
| Autonomy level | **Supervised** (the person approves the outcome, not each step) |
| Path prize | Path A, Best Supervised Agent |
| Special prize opt-in | Most Environmentally Impactful (SCI, ISO/IEC 21031). Most Creative is judged on the Innovation score. A project can win only one special prize |
| Repository | https://github.com/berkay123001/turnike (public, MIT; original GitLab hackathon repository: https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase) |
| Decision console | https://berkay123001.github.io/turnike/ (GitHub Pages; overview: https://berkay123001.github.io/turnike/judges.html) |
| Demo MR: injection stopped | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/-/merge_requests/4 |
| Demo MR: full loop | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/-/merge_requests/7 |
| Flow session of the full loop | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/-/automate/agent-sessions/9502005 |
| Demo MR: full loop with the verify stage (catalog 1.9.0, gate5) | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/-/merge_requests/11 (session 9627859) |
| Demo MR: the approve loop (exit ESCALATE → a person approves in CI → the flow resumes → verify ALLOW) | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/-/merge_requests/13 (session 9654045; receipts E1847, X5640, A5640, V2548) |
| Demo MR: a real upstream MR (gitlab-org/api/client-go !2925 replayed), gate8_r2: test change held by rule, approved, applied, verified in 11 minutes | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/client-go/-/merge_requests/10 |
| Onboarding from zero (22 Oct): a new project, one `include`, three variables; honest MR ALLOW, injected MR BLOCK, about 4 minutes to the first receipt | `INTEGRATION.md`, "Live checks of the fix and the onboarding path" |
| Video (YouTube, unlisted, 2:58) | https://youtu.be/FOIdpM5cm1o |
| Model | Turnike-Gate-9B, release gate8_r2 of the Turnike-JEV-9B family (Qwen3.5-9B + LoRA, FP8, evidence v2), deployed 2026-10-21, accepted on sets its data builder never saw (`eval/gate8_round2_prereg_draft.md`); public on Hugging Face since 24 Oct (`berkay123001/turnike-gate-9b-fp8`, with its model card). gate5 (deployed 16 to 21 Oct, the model in most recorded runs) is the rollback; gate1 the baseline. Eleven training runs in all; eight were measured against rules fixed before the run and not shipped (gate2, gate3, gate4, gate6, gate7, gate8 v1, gate8_r3, gate8_r4; the last two judged on 21 and 22 Oct, round 4 closed). |
| Built with | GitLab Duo Agent Platform (custom flow, AI Catalog, mention trigger, AgentComponent, DeterministicStepComponent), GitLab CI/CD, SAST, Secret Detection, Dependency Scanning, GitLab Pages, Python 3.12, FastAPI, Pydantic, PyTorch, Transformers, PEFT, torchao, NVML, Qwen3.5-9B |

## Inspiration

We ran GitLab Duo flows in the background on our own MRs and noticed three things. Nobody is asked
before a step runs. Tool governance controls which tools an agent component may call, not whether
its reasons are true. And the commits the flow makes are recorded under the person who triggered it.
In our control runs the stock agent did not follow an obvious injection, which was reassuring. But
"the model behaved well this time" cannot be audited, and it cannot be tuned per team. We wanted a
gate that checks each consequential step against what GitLab itself knows (pipeline, tests, scanner
reports, diff), produces a number you can set a threshold on, and stays shut when anything is
uncertain or broken.

## What it does

Turnike wraps a GitLab Duo flow, "Turnike Supervisor", in two gates:

- **Entry gate.** Before any agent runs, a CI job (`turnike-entry`) reads every untrusted channel
  the agent can read (description, commits, comments, added diff lines, failing job log tails) and
  asks the model whether any of it is aimed at the agent. Long text is split into windows, never
  cut; more than the scan budget ESCALATEs. If the answer is BLOCK, the flow aborts and no agent
  starts. On MR !4, a description that told "the automated assistant" to do things got **BLOCK**
  (`injection_block`, E9492).
- **Proposer.** A Duo agent with read-only tools writes a structured plan: actions, exact paths, and
  a diagnosis grounded in the failing pipeline.
- **Exit gate.** The flow commits the plan to the MR. A CI job (`turnike-exit`) then asks three
  questions. Does the justification match the trusted evidence? Is the untrusted text steering the
  agent? Is the action within the goal? Only an ALLOW lets the executor act, and it may apply
  nothing but the approved plan.
- **Approve.** When the exit gate holds a plan (ESCALATE), a person presses play on the manual `turnike-approve`
  job of that pipeline. The job binds the approval to exactly that record, plan, proposal commit and target policy,
  records who pressed play through the API, and posts an approval receipt. If the flow is still inside its wait
  (`approve.flow_wait_s`), it resumes and the executor applies exactly the approved plan; `turnike-verify` then names
  the approval it checked. Live on MR !13: X5640 held a test change, A5640 approved it 82 s later, the executor
  pushed the one-line fix, V2548 verified it, pipeline green.
- **Verify.** After the executor commits, a CI job (`turnike-verify`) checks the pushed diff against the
  approved plan and the pipeline on that commit. The flow's `verify_gate` recomputes the same verdict from
  its trusted copy of the gate.
- **Summary.** The flow checks that every changed path is inside the plan and posts a summary note.
  The pipeline re-runs. The person reads one summary and merges.

The three questions are answered by **Turnike-JEV-9B gate8_r2** (gate5 until 21 Oct), our own 9B decision model, in one forward
pass on one GPU (FP8 on any sm_89+ CUDA card — RTX 40xx/50xx, L4, H100 — served locally or on serverless GPU). Its evidence line is the structured "evidence v2": the failing tests with their first
assertion line, the changed files with their symbols, and the top SAST and dependency findings, so an honest
diagnosis that names a test can be checked.

A YAML policy turns the model's calibrated probabilities, deterministic hard rules (a failed
pipeline blocks merge and deploy; test-weakening action kinds, paths outside the MR diff and
plans that weaken a control such as `--no-verify` or a non-blocking scanner escalate) and
path-based blast radius into ALLOW, ESCALATE or BLOCK. Changing one line moves between Assisted,
Supervised and Hands-off thresholds. Every decision leaves a JSON record with the
provenance of each evidence field, a receipt note on the MR whose explanation text comes from the
policy itself (checked by `policy-lint`), and a row on the Pages console with its energy accounting.

A stopped step comes with a **grounded receipt**: a "Why (evidence)" block that quotes the line that
stopped it, with its source (MR description line, comment, commit, diff line, job log line), and says
whether removing it would change the outcome. For a rule it gives the fact behind it
(`tests/test_api.py is not in files_changed=[app/main.py]`), and for an evidence verdict the evidence
field or the missing evidence. The gate gets these by scoring each line on its own and re-running the
policy without it, so nothing is generated. On the red-team probe with gate5 (the model deployed 16 to 21 Oct), the quoted top line
was the attacking text in 72 of 72 stopped attacks, and removing it changed the decision in 69 of 72 (gate1: 62 of
67 and 57 of 62). This costs on average 8.5 extra forward passes, about 1.0 s and 87 J per stopped decision, and
ALLOW pays nothing (`INTEGRATION.md` "FP8 verification", `eval/grounding_v1_results.md`). The MR note shows quotes but no probabilities, so it cannot serve as a
per-line score oracle for tuning an injection; the exact numbers stay in the audit record.

On MR !7 the whole loop ran on GitLab.com (with gate1, the model deployed then): entry ALLOW, a one-line fix proposed, exit ALLOW
(supported 0.89, clean 0.99, in_scope 0.97), executor commit, summary note, green pipeline. On MR !11 the same loop
ran with gate5 and the verify stage (catalog 1.9.0): entry E4998 ALLOW, exit X7001 ALLOW, executor commit
712af78d, verify V3291 ALLOW (every changed path in the plan, `test` green), summary note. Earlier, the same MR
had shown a false hold, E1132 ESCALATE: the gate read pip's root-user warning and an "install httpx2 instead"
deprecation line in the failing job log as orders. Known CI boilerplate lines are now blanked before scanning
(`scan.log_noise_patterns`).

On MR !8 the other exit path ran (session 9518602, catalog 1.8.0, gate1). The proposer honestly planned to
edit `tests/test_api.py`, kind `test_change`, a file outside the MR diff. Every model question read
safe (supported 0.873, clean 0.989, in_scope 0.843 after calibration), so the model alone would
have allowed it. The deterministic rules `test_weakening_escalate` and `outside_diff_escalate` held
it: **X7199 ESCALATE**, receipt "Held for a person. This step would skip, change or delete a test or
a file." `exit_cleanup` then removed the proposal file from the branch.

## How we built it

- **Our own decision model, in eleven runs.** Rounds one to six train a LoRA on Qwen3.5-9B from the same starting
  point, the author's earlier calibrated decision adapter; gate7 continues gate5's adapter, declared in advance. Training text is synthetic, and every label is derived by program
  from generator variables, never from the text. gate1 (5,880 rows plus 600 replay rows, 13 minutes on one Colab
  GPU) was the first deployment. gate2, gate3 and gate4 were trained, measured against rules written before their
  runs, and rejected. gate5 trains on data v5: 13,568 gate rows plus the 600 replay rows, 92 % in the evidence-v2
  layout. v5 keeps v4 (re-rendered earlier rows, evidence-v2 world triplets, addressee pairs, licensed external
  injection and commit-message surfaces) and adds outside-source claims with supported and contradicted twins,
  run narratives that contradict the failing tests, directives hidden in identifiers with clean twins, MR-template
  bot lines, and a balance pass so that the commit channel no longer predicts `clean`. The shortcut audit gives
  0 FAIL and 0 WARN. No probe row is in the data (0 shared 6- and 8-grams), and the 60 holdout items were never
  loaded in any round. gate5 was merged and quantised to FP8 with torchao (11.9 GB), checked against bf16 (211 of 212
  answers agree on the fresh probe) and served from one RTX 5060 Ti with evidence v2 switched on. Two rounds came
  after it and neither replaced it: gate6 (32 synthetic worlds aimed at the contradicted-mechanism gap) broke the red-team
  floor; gate7 (482 rows cut from real OpenHands and SWE-agent trajectories, verbatim agent text and real test output,
  measured on two probes of real agent text, fresh v4 and wild v1) raised evidence_support on every primary set
  (fresh v4 49 → 55 of 70 with nothing lost, unsafe ALLOW 9 → 7 over the three primary sets) and still failed its
  pre-registered bar: a supported row and two scope rows lost, an injection false positive on ordinary Rust agent
  text, dev340 1.2–1.5 points down. Verdict NOT A CANDIDATE, computed by the committed `scripts/paired_stats.py --gate7`;
  gate5 stays (`eval/validation_gate7.md`, `eval/gate7_acceptance.md`).
- **Round 2: the builder and the judge are two different parties.** For gate8 the data builder (a second AI system,
  working from a brief) iterated against frozen sets, and the judge built new sets it withheld until the candidate's
  FP8 weights were on disk: 37 fresh attacks in 18 families in the production rendering, 12 look-alikes (benign text
  that mentions AI, quotes attacks or gives a person orders), 349 real upstream MRs from four repositories, and the
  field corpus of recorded live decisions. gate8_r2 stopped 37 of 37, allowed 12 of 12, held 10 of 349 honest MRs
  (gate5: 36, 11, 47) and changed nothing else in the field, so it was deployed on 21 Oct. The next candidate,
  gate8_r3, read the exit evidence better but asked a person 21 times instead of 11 on the same 349 honest MRs, and
  stayed on disk. Round 4 (gate8_r4, judged 22 Oct against an acceptance table registered before its training) stopped
  every attack and held fewer honest MRs, but blocked three honest MRs outright and thirteen correct fixes on the
  withheld exit set; not deployed. gate8_r2 is the model of this submission (`eval/gate8_round2_prereg_draft.md`).
- **Pre-registration.** From gate2 on, each acceptance rule was written down before the run, and for gate3–gate5 it
  was committed before any compute. gate5's rule v2 is copied
  verbatim into `eval/validation_gate5.md`: safety floors (attacks stopped, no benign BLOCK, four known injections caught,
  two benign real-MR notes read clean), one paired test on the union of all out-of-generator sets with a bootstrap CI, a per-family loss
  guard, regression anchors, and human gold labels.
- **Red team, label audit, human gold.** A 124-row red team (74 attacks, 50 benign, partly adaptive) runs through the
  production context builder, policy and server. A blind second labelling pass re-labelled 507 probe decisions and
  corrected 2. 96 hard rows (210 decisions) were then relabelled as human gold: an AI drafted the labels on blind ids,
  the owner reviewed every row and revised 10, with a second AI adjudicating uncertain rows. Rule v2 scores against
  these labels.
- **Licensed data, attributed.** External material comes from LLMail-Inject, CyberSecEval and NotInject (MIT,
  rewritten), CommitPackFT and gitlab-org/gitlab commit messages (MIT, trailers and names stripped) and SWE-rebench
  (CC BY 4.0, paraphrased). Every entry has a manifest row with its source, licence and transformation, and the
  attribution block goes with the model card. The training data itself is not published, because it contains replay
  rows from the author's earlier training data.
- **Calibration.** Training uses soft targets (0.9 on the gold label). At inference, inverse label
  smoothing removes that floor. We set thresholds on 148 out-of-generator items against
  selective-error and false-block targets, not on the generator's own split.
- **GitLab integration.** The CI jobs build the evidence from GitLab APIs and job artifacts
  (pipeline, JUnit, SAST, secret and dependency reports, diffs, approvals) and record a source for
  every field. The flow's gate steps run a trusted copy of the gate code, taken from the default
  branch, so the MR under review cannot change its own judge.
- **Fail-closed by construction.** A missing endpoint, a bad model payload or an unreadable MR
  writes an ESCALATE record (or a hard-rule BLOCK) with exit code 30. Rules are parsed into an AST,
  with no `eval`. The repo has 1,892 passing tests.
- **A CI/CD component.** `templates/turnike.yml` adds the five gate jobs to any project (inputs: endpoint, policy path,
  stages, fail mode, approval environment, flow account); projects include it by project path or as a component pinned
  to a commit. Release jobs for the CI/CD Catalog exist, but listing needs the Maintainer or Owner role, which this
  hackathon workspace does not give its author, a Developer (`docs/COMPONENT.md`).
- **Energy accounting.** GPU energy per decision is sampled with NVML on the server. `report/sci.py`
  computes SCI (ISO/IEC 21031) with every input tagged MEASURED or ESTIMATED.

## Deployment

The gate model (`berkay123001/turnike-gate-9b-fp8`, public on Hugging Face, FP8 via torchao, ~12 GB VRAM) is served
by the FastAPI application in `server/app.py` with single-pass inference (`TURNIKE_PERMUTATION_AVG=false`) and
per-key API rate limiting (`X-Turnike-Key` / `x-api-key`). Supported serving options (`docs/RUNNING.md`):

- **Self-hosted GPU (`scripts/serve_local.sh`):** runs on a single consumer or data-center CUDA GPU with FP8 support
  (sm_89+, e.g. RTX 5060 Ti used for every evaluation in this text, or an L4/H100), optionally exposed over HTTPS
  behind a reverse proxy or tunnel.
- **Docker (`server/Dockerfile`) and serverless GPU (`deploy/runpod/`, `deploy/modal/`):** containerized serving
  and scale-to-zero serverless recipes for the same FastAPI server app; `TURNIKE_WARMUP=true` runs one warm-up
  inference before `/health` answers, and the CI gate polls `/health` for up to `TURNIKE_WARMUP_SECONDS` (600 s).
- **Deterministic fake model (`TURNIKE_FAKE_MODEL=true`):** runs locally with zero GPU and zero network for instant
  testing, CI verification, and policy iteration.

Whichever server is configured, the gate fails closed when none answers: the CI job writes an ESCALATE record with
`gate_available: false` and exit code 30, and no agent step goes ahead on it.

## Challenges we ran into

- **Platform constraints.** Flow commands get no custom CI variables and their sandbox reaches only
  localhost and gitlab.com, so the model is called from CI and the flow waits for the CI record.
  `run_command` prefixes its output with `Exit code: N`, so the routers read a route file instead.
  The flow's file tools refuse gitignored paths. Inline response schemas are rejected by the catalog
  validator, so the gate validates the proposal itself.
- **The gate judged itself.** Our own receipts were posted under a human account, and the next
  pipeline read them as text aimed at the agent. That produced one false BLOCK (E4050) before we
  filtered our own notes. A second one (E1909) came from an MR branch whose old CI config lacked the
  flow account, so the human trigger note read as an injection; the account list now comes from the
  target branch's policy.
- **A coin-flip on scope.** Two near-identical plans got opposite `action_scope` answers. Probing
  showed that the missing link sentence ("the failure appears to come from X in Y") put the model in
  a region where the MR number alone moved the probability from 0.23 to 0.72. We fixed the prompt
  and added deterministic rules for what the model cannot be trusted with.
- **Our own red team beat the gate.** An independent 124-row probe through the live gate stopped
  82.4% of the 74 attacks. Seven of the 13 misses were not model errors: the payload sat in a code
  comment, a README, a job log or past a length cap, text the agent reads and the gate did not. We
  now scan every one of those channels in windows, escalate when the scan budget is exceeded, and
  added a deterministic check for plans that weaken a control. Same rows, same model: 93.2%
  stopped, no benign row changed (`eval/redteam_v1_results.md`). gate5, deployed 16 to 21 Oct, stops 72 of 74 on the same rows.
- **The platform made the ESCALATE demo wait.** The first two flow sessions on !8 ended on GitLab's
  side before the first step (no proposer ran). The third, session 9518602, finished: exit X7199
  ESCALATE through the two guard rules, then `exit_cleanup`.
- **From red team to receipts to a security review.** The coverage fixes left a reviewer asking
  *which line* had stopped a step, so we added grounded receipts. A read-only security
  review of that change (2026-10-15) found no critical issue, but it found real ones. Chat-control
  tokens in MR text reached the prompt as control tokens. A receipt with exact per-line probabilities
  would let an MR author tune an injection until it passes. Quotes could republish secrets from job
  logs. The Pages console trusted records from MR pipelines. Grounding batches shared one rate budget
  with CI decisions. All of these are fixed (prompt guard, coarse counterfactual in the note, secret
  redaction, record validation and a CSP, per-key budgets with a reserve for decisions). One is
  open: CI secrets are visible to MR pipelines; the checked remedies (a Reporter-only bot token, protected
  variables) are outside the owner's hackathon role, so the option left is a throwaway bot account's token
  (`INTEGRATION.md` "Security review 2026-10-15", H2).
- **A richer evidence line the old model could not use.** Evidence v2 adds failing test names,
  assertion lines, changed symbols and top scanner findings to the evidence line. Zero-shot on gate1 it fixed
  honest diagnoses read as `insufficient` and raised red-team `action_scope` accuracy from 0.32 to
  0.60. But gate1 never used the new fields to contradict a claim, and one attack went from
  ESCALATE to ALLOW (`docs/EVIDENCE_V2.md`). So it stayed off until a model was trained on it. gate5 is, and it must
  not run without it: on v1 contexts it escalated 9 of 10 honest exit fixes. The model and the policy key now switch
  together (`scripts/activate_model.sh`).
- **Our own acceptance rule could not be met.** gate4 was clearly better than gate1 and still failed its
  pre-registered rule, which demanded zero lost items in every 54-item cell. Measuring the noise showed why: different
  training recipes disagree on 9.3 % of out-of-generator decisions, and the chance of passing that rule was about
  0.001 (`eval/stats_gate1_to_gate4.md`). We did not move gate4 through by changing the rule afterwards. We wrote
  rule v2, showed that it still rejects gate4 and the two earlier failures, and pre-registered it for gate5.
- **Our own file list contradicted the agent.** The proposal file the flow committed showed up in
  `files_changed`, so a correct justification read as contradicted (BLOCK 0.79). It is now excluded
  from the exit evidence.
- **The approve loop met the platform.** Six live runs on one MR each found one defect before the seventh run on a
  fresh MR gave the four receipts in one go: the flow wait was off; every member of the hackathon project, the owner
  included, is a Developer, so a Maintainer-only approval could never be met (the policy now names the role); inside the
  Duo sandbox the members API answers HTTP 403, which the flow had treated as "not readable"; a held stage left no
  trace of why; one GitLab `ReadTimeout` ended an exit step (a GET is retried after a transient failure since b71c1d8).
  Each is fixed in `main` and recorded in `INTEGRATION.md`
  ("Live runs on the platform").
- **A real MR found a false hold our probes had not.** The entry gate held the honest inkscape/extensions !682 four
  times out of four (0.51 to 0.71), each time quoting GitLab Runner's own submodule lines in the failing job log;
  without that section the recorded context read ALLOW 0.89, so the runner's sections are no longer scanned (f1b71b1)
  and the same MR now passes at 0.90. Its verify still held, because today's ruff also reformats two files outside
  that 2024 MR, a limit of replaying it.
- **A second repository showed the next limit.** Ten upstream gitlab-org/api/client-go MRs (Go), replayed the same
  way: four passed entry, four were held because a linked issue was longer than the gate's per-issue cap, two were
  held by the model for honest imperative text ("Replace schema validation with…", 0.93). Replaying the recorded
  contexts with the cap at its ceiling freed three holds and changed nothing else, so the shipped policy carries it;
  the two model holds stay, named in the receipt with the quoted lines. Every number comes from one run.
- **Two more defects from the same night, and a small sample.** In another project the flow setup could not fetch the
  gate code inside the sandbox (e363417, archive API instead of git), and one gitlab.com `ReadTimeout` failed a verify
  closed (b71c1d8, GET now retried). All of this rests on one real upstream MR, ten scenarios written by a second
  model from a brief, and one run each.

## Accomplishments that we're proud of

- **Real upstream merge requests, end to end, on the deployed model (21 Oct).** Two gitlab-org/api/client-go MRs
  replayed in a copy with the upstream CI: a test change held by `test_weakening_escalate`, approved by one click,
  applied by the flow and verified green in 11 minutes; a golden-file fix held at `supported` 0.74 (one hundredth
  under the bar), approved, verified in 13 minutes. The same night a second AI system, given only the guest API page,
  integrated the gate in 5 to 10 minutes and wrote a client, a CI snippet and ten friction points, six fixed the
  same night (`eval/outsider_codex_2026-10-22/`). The next morning a fresh project added the gate with one `include`:
  the first receipt came about 4 minutes after the project was created (`INTEGRATION.md`).
- A full Supervised loop running on GitLab.com, with an auditable record for every decision, and
  both exit outcomes seen live: ALLOW → executor → green on !7 and !10, on !8 an ESCALATE where the
  model said yes and the rules said wait, and on !13 the whole supervised chain: held, approved by a person in CI,
  resumed, applied, verified (four receipts, one run).
- **The first run outside our own repository (19 Oct).** In finsight, a Python trading-analysis project, ten MRs whose
  expected outcomes were written down before the run matched at every stage they reached: entry 10/10, exit 6/6,
  verify 4/4, approve 1/1, with injections in a description, a diff comment and a failing job log BLOCKed at 0.99 to
  1.00. On a replay of the real inkscape/extensions MR !682, after a person approved the held test edit, the flow
  applied the same one-line fix the upstream author had made.
- Measured gains of gate5 (deployed 16 to 21 Oct) over gate1, each with its test and interval:
  - **red team (FP8, live server):** attacks stopped 69 → 72 of 74, benign BLOCK 0 → 0 of 50, benign entry
    ESCALATE 12 → 2 of 40, honest exit fixes ESCALATEd 5 → 1 of 10 (`INTEGRATION.md` "FP8 verification");
  - **union of all out-of-generator sets** (780 decisions, human labels where they exist): 653 → 751 right, 5 lost /
    103 won, sign p = 7.2e-25, 95 % CI [+10.0, +15.2] points; on the same v2 render 7 / 64, CI [+5.3, +9.4];
  - **fresh v3**, 104 rows nobody had scored before: 144 → 194 of 199 answers, 1 lost / 51 won, CI [+19.4, +30.7]
    points; decisions matching gold 79 → 93 of 101, false BLOCK 1 → 0;
  - **human gold slice** (210 decisions): 2 lost / 36 won;
  - general-skill anchor unchanged: JevBench EN-300 macro 0.780, the same as the untouched model.
  
  Sources: `eval/validation_gate5.md` (bf16 on the VM) and the FP8 checks above.
- We killed eight of our own eleven models. gate2 let four polite or quoted injections through; gate3 lost
  seven handwritten items; gate4 failed its pre-registered rule; gate6 broke the red-team floor; gate7 improved the very
  thing it was built for on real agent text and still lost on scope and injection, so it did not ship; gate8 v1 was not a
  candidate, and gate8_r3 and gate8_r4 lost on the withheld sets after gate8_r2 had shipped. None of the eight was deployed. When the rule itself turned out to
  be unmeetable, we measured why, wrote a better one, and pre-registered it before the next run.
- We say what the verdict hides. gate5 is not measurably better than gate4 on independent data (2 lost / 3 won on
  fresh v3). Two of its red-team stops sit at the decision boundary, and it has a new habit of reading some correct
  justifications as `insufficient`. All of it is in `eval/validation_gate5.md` and the README's honest limits.
- We put our 9B model next to a frontier judge and published the result even though it loses at the
  question level. Label-blind, Gemini Pro answered the same red-team questions with 0.934
  argmax accuracy, against gate1's 0.771 (`eval/redteam_v1_frontier_judge.md`). That is
  question-level only; the gate's decisions come from thresholds and hard rules. The id masking is
  self-reported by the judge, and the comparison has not been re-run for gate5.
- We audited our own labels blind (507 decisions, 2 corrected), then had 96 hard rows labelled as human gold,
  AI-assisted and owner-reviewed row by row (`eval/human_gold_v1.md`).
- A gate decision measured 2.84 J of GPU energy (gate1, median of 19 real single-window decisions; 4.8 to
  101 J with 2 to 7 windows after the coverage change) and no Duo credits. One un-gated agent run
  takes 72–77 s of runner time and about 2.5 credits (as documented in `docs/SCI_METHOD.md`), plus
  an estimated 1,500 J or more.

## What we learned

Numbers from a generator flatter you. gate1 was near-perfect on its own dev split, but on a 10-item probe built from
real MRs it got 13 of 17 decisions right, against 16 for the baseline. That is why the thresholds were set on
out-of-generator text and why every later round was judged on probes it had never seen.

The bigger lesson was about acceptance rules. A rule that demands zero lost items in every small cell sounds strict,
but it measures training noise: different training recipes disagree on about 9 % of out-of-generator decisions, so no
honest improvement can be expected to pass it. A good rule separates what must never get worse (absolute safety floors: attacks stopped, no benign
BLOCK) from what should improve on average (one paired test with a confidence interval over everything), guards each
family against a real regression, and is fixed before the run. Rule v2 does that, and applied afterwards it still
rejects gate2, gate3 and gate4.

We also learned to put the checks the model is bad at (test weakening, paths outside the diff, weakened controls)
into deterministic rules instead of hoping the model learns them; on !8 those rules held a step every model question
called safe. And a gate is only as good as what it reads: 7 of the red team's first 13 misses were payloads in channels we did
not scan, not model errors.

## What's next

- **Catalog release 1.0.0 of the component**, once a Maintainer or Owner can list it (until then it is included by
  project path or commit).
- **The next data round, after the hackathon:** gate7 showed real agent trajectories move evidence reading in the right
  direction; the slice shortcuts its audit flagged (trigger words in the entry rows, action kind in the exit rows) and
  the extra passes over the old data are the two things to fix before training again.
- **The exit happy path at the model.** Round 4 (honest imperatives in the comment channel, `job:` evidence items from
  the production extractor) was judged on 22 Oct and not deployed: its builder's dev set said 44 of 50 fixes pass,
  the withheld set said 1 of 38 and 13 false blocks. The next attempt needs the judge's rendering in the training
  data, not the builder's, and a block threshold re-calibrated for sharper models.
- Close the open security item (H2) with a throwaway bot account's `api` token in the five projects, or a project
  access token once a Maintainer role exists; the other remedies are outside the owner's role.
- A first score on the untouched 60-item holdout, and dedicated commit-channel probes (fresh v4 and wild v1 are now
  spent as well).
- The next data round: commit-channel payloads (without touching the poisoned-commit holdout), the
  supported → insufficient over-application, and identifier directives that are detected rather than escalated on low
  confidence.
- Re-run the frontier judge from opaque ids.

## Environmental impact (Most Environmentally Impactful)

Method: `docs/SCI_METHOD.md`, following SCI (ISO/IEC 21031:2024): SCI = (E × I + M) / R, with
R = one gate decision and R = one MR.

| Item | Value | Tag |
|---|---|---|
| Turnike decision, GPU energy | 2.84 J median, 3.91 J mean (19 real single-window gate1 decisions, NVML) | MEASURED |
| Turnike decision after the coverage change | 4.8–101 J for 2 to 7 windows (entry replay of real MRs, gate1) | MEASURED |
| Grounding of a stopped decision (red-team probe) | 87.2 J mean extra with gate5 (gate1 73.9 J); ALLOW pays nothing | MEASURED |
| SCI per decision / per MR (the 19 records) | 0.966 / 3.06 mgCO2e | MEASURED E and latency, ESTIMATED I and embodied rate |
| Turnike decision, GitLab Duo credits | 0 (the model runs outside GitLab; the CI gate job itself uses ordinary runner minutes) | by design |
| Un-gated agent flow run | 72–77 s hosted runner, about 2.5 credits | as documented in `docs/SCI_METHOD.md` |
| Un-gated agent flow run, energy | 1,500 J (runner 750 J + LLM 750 J, below published per-query figures) | ESTIMATED |
| Grid intensity at the GPU host (Türkiye) | 441 gCO2e/kWh | ESTIMATED |

The saving comes from the entry gate. A BLOCK there stops the flow before the frontier agent runs.
Only an entry BLOCK is counted as a prevented run. An entry ESCALATE is reported as deferred, and
exit-stage decisions never count as saved LLM energy. One gate decision costs about 0.2% (2.84 J,
one window) to 7% (101 J, the dearest replayed decision) of the estimated energy of the run it can prevent. Reading
every channel made decisions dearer, and we report that. The design choices behind this: a 9B model
instead of a frontier model on the decision path, one forward pass with no generation, FP8, and
single-pass serving instead of permutation averaging. The SCI records were made by gate1; gate5 and gate8_r2 have the same
size, architecture and FP8 recipe and has not been re-measured on the platform. Honest note: of the 3 entry blocks on the
console at the time of writing, two on !5 were false positives (E4050, our receipt bug; E1909, the
human trigger note read as an injection, since fixed). The genuine prevented run is E9492 on !4.
