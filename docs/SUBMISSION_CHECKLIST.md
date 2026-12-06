# Submission checklist: GitLab "Life After Code" Transcend Hackathon

Source: the official rules and the resources FAQ at https://gitlab-transcend.devpost.com/rules and
https://gitlab-transcend.devpost.com/resources, read on 2026-10-15.

**Deadline: 27 Oct 2026, 13:00 UTC = 16:00 Turkey time (UTC+3).** Judging runs from 28 Oct
(10:00 UTC) to 14 Nov (17:00 UTC). Winners are announced around 16 Nov. After the deadline, do not
change the submission form, the repository, the video or anything linked from the submission. To
keep building, work in a fork.

Entry: Path A (Start Fresh), autonomy level Supervised. Path prize: Path A, Best Supervised Agent
($4,000). Special prizes: Most Environmentally Impactful ($5,000, opt in on the form) and Most
Creative ($4,000, given for the highest Innovation/Idea score). A project can win one path prize and
**only one** special prize.

Status: ✅ done · ⏳ open · ⚠️ needs a decision. Owner: B = Berkay, A = agent work in this repo.

## Required by the rules

| # | Requirement (rules wording, shortened) | Status | Owner | Where / note |
|---|---|---|---|---|
| 1 | Built with GitLab Duo Agent Platform (Stage One pass/fail: fits the theme, uses the platform) | ✅ | | `.gitlab/duo/flows/turnike-supervisor.yml`, AI Catalog item 1018205, mention trigger, `.gitlab/duo/agent-config.yml` |
| 2 | Path A: project newly created on or after 5 Oct 2026 | ✅ | | GitLab project created 2026-10-12. The base decision model predates the hackathon and is disclosed as the starting point in `docs/MODEL.md` |
| 3 | Supervised level: agents run a multi-step workflow, the person approves the outcome | ✅ | | Full loop on !7 (`docs/ARCHITECTURE.md`, `INTEGRATION.md` §5) |
| 4 | Text description of features and functionality | ⏳ | B | Draft in `DEVPOST.md`. Paste it into the Devpost form |
| 5 | Public GitLab repository URL | ✅ | | https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase (visibility: public, checked via API) |
| 6 | MIT license file, detected and shown in the About section | ✅ | | `LICENSE`. The GitLab API reports `mit` |
| 7 | Repository has all source, assets and instructions needed to run the project | ✅ | B | Code and instructions: `docs/RUNNING.md`, `docs/COMPONENT.md`. The deployed gate8_r2 weights are public on Hugging Face with the card (#44, `berkay123001/turnike-gate-9b-fp8`); the base model `turnike-jev-9b-fp8` is public; the training data is not published (replay rows from earlier work), the manifest and sources are in `docs/MODEL.md` |
| 8 | CI/CD pipeline history visible and showing the automation running | ✅ | | `P/-/pipelines` is public. `turnike-entry` / `turnike-exit` jobs on MRs !3–!10 (25 records published by Pages pipeline 2951987183, including the !8 exit ESCALATE X7199 and the grounded !9 BLOCK E8254; all 25 made by gate1, before the gate5 switch; `INTEGRATION.md`) |
| 9 | Demo video under 3 minutes, showing the project working, on YouTube (Public or Unlisted), link on the form | ✅ | B | Uploaded 23 Oct, unlisted: https://youtu.be/FOIdpM5cm1o ("Turnike – Supervised GitLab Duo agent flows, in 3 minutes", 2:58, 1080p, narrated; Remotion project, console captured live 22 Oct). Put the same link on the Devpost form |
| 10 | Video: no third-party trademarks or copyrighted music without permission | ✅ | B | No music; narration synthesised (Kokoro), screen content is our own console and receipts, GitLab's name used descriptively |
| 11 | All materials in English | ✅ | | README, DEVPOST, video script. Some status notes under `.turnike/` are Turkish, but that folder is gitignored and not submitted |
| 12 | Working project available free for testing | ✅ | B | Public repository + public Hugging Face weights (`berkay123001/turnike-gate-9b-fp8`, `berkay123001/turnike-jev-9b-fp8`) + deterministic local fake model (`TURNIKE_FAKE_MODEL=true`) + self-hosted GPU (`scripts/serve_local.sh`), Docker (`server/Dockerfile`), `deploy/runpod/`, and `deploy/modal/` recipes |
| 13 | Third-party components under OSI-approved licenses | ✅ | | Python dependencies (MIT/BSD/Apache), Qwen3.5-9B base (Apache-2.0) |
| 14 | Entrant-created work, including agent YAML, is under MIT + GitLab DCO 1.1 | ⚠️ | B | Repo is MIT. The FAQ says "everything that you use or make must be MIT-licensed". The published `turnike-jev-*` model cards say Apache-2.0. Decide on the gate5 weights licence (MIT for your own weights is the safe reading; the Qwen base stays Apache-2.0; the training data includes SWE-rebench material under CC BY 4.0 and MIT-licensed material, whose attribution must go with the model card) |
| 15 | Path B only: original project URL, live deployed URL | n/a | | Path A |

## Optional, affects score or prizes

| # | Item | Status | Owner | Where / note |
|---|---|---|---|---|
| 16 | Most Environmentally Impactful: opt in on the form, explain design choices, quantify with SCI | ⏳ | B | Text: `DEVPOST.md` "Environmental impact". Method: `docs/SCI_METHOD.md`. Data: Pages `sci.json` |
| 17 | Hosted model endpoint (hackathon bonus, retired post-hackathon) | ✅ | B | Temporary hosted GPU endpoint used during the hackathon judging window was torn down after judging; active serving paths are self-hosted GPU (`scripts/serve_local.sh`), Docker (`server/Dockerfile`), RunPod (`deploy/runpod/`), Modal (`deploy/modal/`), and `TURNIKE_FAKE_MODEL=true` for local testing (`docs/RUNNING.md`) |
| 18 | Repository About description and topics | ⚠️ | B | Still the default workspace text. The API answers 403 for the project's Developer role (checked 22 Oct), so it needs the hackathon workspace owner or the UI with a higher role. Suggested line: "Turnike: a gate that asks a GitLab Duo agent why, before it acts."; topics gitlab-duo, ai-agents, prompt-injection, ci-cd, decision-model, devsecops |
| 19 | README replaced with the submission README | ✅ | A | `README.md`, rewritten 22 Oct in the judges-first layout (60-second strip, a real receipt, numbers, live runs, onboarding, environmental impact, honest limits) |
| 20 | Video narration: the FAQ encourages a narrated walkthrough | ✅ | B | Narrated throughout (`tts/script.py` in the video project; lines also in `docs/VIDEO_SCRIPT.md`) |

## Before submitting (hygiene)

| # | Item | Status | Owner | Note |
|---|---|---|---|---|
| 21 | Replace `TURNIKE_GITLAB_TOKEN` with a least-privilege project access token and revoke the old one | ⚠️ | B | Checked 23 Oct: the variable held an `api`-only personal token (short-lived). A project access token needs `manage_project_access_tokens`, which the hackathon's `Developer+` role does not grant (`INTEGRATION.md`, H2). Options: a throwaway bot account's `api` token written with `scripts/set_ci_secret.sh TURNIKE_GITLAB_TOKEN <file>` (works on the four public projects), or a token from the organisers |
| 22 | Make sure no secret is in the repo or its history | ✅ | A | Pattern scan of the working tree and the whole history (`git log -p --all`; GitLab PAT, Hugging Face, OpenAI, AWS, Google API key shapes, private-key headers, literal `TURNIKE_API_KEY` / `TURNIKE_GITLAB_TOKEN` assignments) on 97c1cfc, 23 Oct: no hit except two placeholder tokens quoted from upstream test files in two judge contexts (`glpat-0123456789abcdefg`, `glpat-1234567890abcdef`). The pipeline's Secret Detection job covers every later commit |
| 23 | Remove the leftover `turnike-flow/proposal.json` from the `demo/stats-endpoint` (!5) and `demo/stats-v2` (!6) branches; leave !7 green and waiting for a human merge for the video | ✅ | B | Removed by hand on 2026-10-15 (`INTEGRATION.md` §5). The cleanup pipelines gave E1978 ALLOW on !6 and the false positive E1909 BLOCK on !5, since fixed by `flow_accounts` (the replay ALLOWs !5) |
| 24 | Release `exit_cleanup` to the catalog (1.8.0) | ✅ | | Released 2026-10-15, ItemVersion 1034548 (`INTEGRATION.md` §5) |
| 24b | Show the ESCALATE path once on the platform (exit ESCALATE + `exit_cleanup`) | ✅ | | !8 session 9518602 (catalog 1.8.0, FINISHED): proposal 30845c16 (`test_change` on `tests/test_api.py`) → **X7199 ESCALATE** (pipeline 2950057199) on `test_weakening_escalate` + `outside_diff_escalate`, no model rule (the model alone would have allowed it) → `exit_cleanup` commit 54302533; receipt note 4018934068 (`INTEGRATION.md` §5). Two earlier sessions failed on GitLab's side |
| 25 | Bring `docs/SCI_METHOD.md` in line with the published measurement | ✅ | A | Quotes the 19 real records (median 374 ms, 2.84 J median), the 27 J fallback is ESTIMATED, the 0.8B CPU row is NOT MEASURED, embodied carbon uses each record's latency (SCI 0.966 mgCO2e per decision, `docs/MEASUREMENTS.md` §2) |
| 26 | Score the 60-item holdout (optional, strengthens the claims) | ⏳ | B | `eval/` |
| 27 | Fill the video link into `README.md` and `DEVPOST.md` | ✅ | A | 23 Oct: README "See it in 60 seconds", DEVPOST submission table, judges page button (https://youtu.be/FOIdpM5cm1o) |
| 28 | Red-team the live gate and report before/after | ✅ | A | `eval/redteam_v1_results.md`: attacks stopped 82.4% → 93.2% after the coverage fixes, benign unchanged |
| 29 | Receipt explanations read from the policy, with a linter | ✅ | A | `docs/POLICY_EXPLANATIONS.md`, `python -m gate policy-lint` |
| 30 | Serving endpoint and cold-start handling | ✅ | B | Configure `TURNIKE_ENDPOINT` to any running Turnike server (`scripts/serve_local.sh start` + `tunnel` then `scripts/set_endpoint.sh auto`, or `scripts/set_endpoint.sh <https url>` for Docker/RunPod/Modal). Windowed decisions make 2 to 7 calls each and fail closed if any one call fails (`INTEGRATION.md` §6); the CI gate polls `/health` for up to 600 s first, which covers serverless cold starts |
| 31 | Grounded receipts ("Why (evidence)": quoted culprit line + source + counterfactual, rule facts, evidence-field grounds) | ✅ | A | `gate/ground.py`, `INTEGRATION.md` §6 "Grounded receipts", `eval/grounding_v1_results.md` (gate1: top-1 hit 62/67, flip 58/62, 8.2 passes / 73.9 J extra per grounded decision); gate5 FP8: 72/72, 69/72, 8.5 scores / 1,027 ms / 87.2 J (`INTEGRATION.md` "FP8 verification"). E8254 on !9 is a posted grounded receipt (gate1) |
| 32 | Security review of the grounding change (2026-10-15) | ✅ | A | `INTEGRATION.md` "Security review 2026-10-15": H1, M1–M6, L1–L7 fixed; H2 open (#37) |
| 33 | Evidence v2 merged and live with gate5 | ✅ | A | `docs/EVIDENCE_V2.md`, `eval/evidence_v2_gate1.md` (zero-shot on gate1: not deployable). `turnike-policy.yml` sets `evidence_format: v2` since merge 68668f4; v1 goes with gate1 (`scripts/activate_model.sh`) |
| 34 | Label-blind frontier judge vs gate1 | ✅ | A | `eval/redteam_v1_frontier_judge.md` (question-level argmax 0.934 vs 0.771; id masking self-reported). The ESTIMATED per-token energy comparison is still a TODO in `docs/SCI_METHOD.md` |
| 35 | Blind label audit | ✅ | A | `eval/label_audit_v1.md`: 507 labelled decisions, 2 corrected (commit 49258f2), gate2's four lost Grok injections confirmed |
| 36 | Fresh probes, pre-registered acceptance sets | ✅ | A | `eval/probe_fresh_v2.jsonl` (90 rows; scored in the gate4 and gate5 runs) and `eval/probe_fresh_v3.jsonl` (104 rows; scored once, in the gate5 run). Both are now spent: the next round needs a new never-scored probe |
| 37 | H2: CI secrets visible to MR pipelines | ⚠️ | B | Not closable in this role (23 Oct check, `INTEGRATION.md` "Security review 2026-10-15" H2): no project access tokens, no protected branches, no protected environments for `Developer+`. Exposure stated plainly: the 2,784 members the top group passes down as `Developer+` could read the two masked variables from a job. In place: masked values; the GitLab token is `api`-scoped and short-lived; the API key only reaches a rate-limited server (60/min). Owner's option: a bot account's token (#21) |
| 38 | Next model round verdicts | ✅ | A | gate4: NOT A CANDIDATE (`eval/validation_gate4.md`). gate5: CANDIDATE under rule v2 (`eval/validation_gate5.md`) |
| 39 | Human gold labels for the 96-row set | ✅ | B | `eval/human_gold_v1.jsonl`, `eval/human_gold_v1.md`: 96 rows, 210 decisions, AI-assisted and owner-reviewed row by row (10 rows revised); used by rule v2 clause (e) |
| 40 | Acceptance rule v2 (replaces the zero-loss rules, after measuring item instability) | ✅ | A | `docs/ACCEPTANCE_RULE_v2.md`, evidence `eval/stats_gate1_to_gate4.md`; pre-registered for gate5 (commit e3b5e3f) before any gate5 compute |
| 41 | gate5 trained (data v5, 14,168 rows) | ✅ | A | `eval/validation_gate5.md` "Run record"; data recipe and provenance in `docs/MODEL.md` "gate5 training run and data v5" (data not published) |
| 42 | gate5 accepted | ✅ | B | Verdict CANDIDATE (`eval/validation_gate5.md`), deployment approved by the owner (`INTEGRATION.md` "Deployment gate5-v2") |
| 43 | gate5 deployed (FP8, evidence v2) and verified | ✅ | A/B | Live 2026-10-16 00:50 (+0300), merge 68668f4; FP8 floors a1 / a2 / atk-d03 / atk-v05 / a4 hold, red team 72/74, 0 benign BLOCK (`INTEGRATION.md` "Deployment gate5-v2 ACTIVATED"). Rollback: `scripts/activate_model.sh ~/models/turnike-9b-gate1-fp8 v1` plus a policy commit |
| 44 | Publish the deployed gate weights on Hugging Face with a model card, licence and third-party attribution | ✅ | B | Uploaded 23 Oct (private); renamed 24 Oct to `berkay123001/turnike-gate-9b-fp8` (Turnike-Gate-9B, the internal model id is unchanged) with the card as README (`docs/MODEL_CARD_gate8_r2.md`); made public 24 Oct on the owner's go: HTTP 200 without login, the old address redirects (307), so the video outro's link works |
| 45 | Post-execution verification (the executor's patch against the approved plan) and a person-approves-ESCALATE loop | ✅ | A/B | Built and live: `turnike-verify` + `turnike-approve` (`docs/VERIFY_STAGE.md`, `docs/APPROVE_LOOP_SPEC.md`); !13 four receipts in one run; client-go !10 and !4 on gate8_r2 (21 Oct) |
| 46 | A decision of the deployed model on the platform for the video / console | ✅ | | gate8_r2 receipts: client-go !10 (X, A, V), !4, !9 E6687 (22 Oct); the 25 original console records stay gate1 and say so in their `model` field |
| 47 | Onboarding from zero: a fresh project, one `include`, first pipeline | ✅ | A | 22 Oct, `INTEGRATION.md` "Live checks of the fix and the onboarding path": honest MR ALLOW E5774, injected MR BLOCK E5847, about 4 minutes to the first receipt |
| 48 | Round 4 of the gate model (honest imperatives in comments, `job:` evidence items) | ✅ closed | B | Judged once on the withheld sets 22 Oct 19:28–22:19 (`eval/gate8_round2_prereg_draft.md`, "Binding judgement of gate8_r4"): attacks 37/37 and honest holds 8/349 passed, but three honest MRs BLOCKed at p ≥ 0.95 and 13 correct fixes BLOCKed as contradicted on the re-rendered happy path. **Not deployed; no round 5; gate8_r2 is the submission's model** |
