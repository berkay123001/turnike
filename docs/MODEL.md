# The model: Turnike-JEV-9B, training rounds, FP8, data provenance

Moved from the README front page on 2026-10-20 (text unchanged apart from cross-references).

## The model

**Deployed: Turnike-Gate-9B, release gate8_r2** (`turnike-9b-gate8-r2-fp8`; Hugging Face `berkay123001/turnike-gate-9b-fp8`): Qwen/Qwen3.5-9B with a LoRA adapter, merged and
served in FP8 on one local RTX 5060 Ti, with `evidence_format: v2` in `turnike-policy.yml`. It went live on
2026-10-21 (`INTEGRATION.md`, "Deployment gate8_r2 ACTIVATED") after passing, on sets its builder never saw, the
judgement registered in `eval/gate8_round2_prereg_draft.md` (fresh v5 37/37 attacks and 12/12 look-alikes, honest
v2 10/349 held against gate5's 47, field corpus 2928 and 2932 ALLOW with nothing else changed; summary in
`docs/RESULTS.md`). gate5, live from 2026-10-16 to 2026-10-21 and the model behind the live loops and the platform
measurements below, is kept on disk for rollback, as is gate1.

### Eleven training runs, each judged by a rule written before the run

Rounds gate1–gate6 train a fresh LoRA from the same starting point: the author's earlier calibrated decision adapter (the
untouched baseline, public as
[`berkay123001/turnike-jev-9b-fp8`](https://huggingface.co/berkay123001/turnike-jev-9b-fp8)); none of them starts from
the previous one. gate7 is the one exception, declared in advance: it continues gate5's adapter at half the learning
rate. Training text for v1–v7 is synthetic, and every label is derived by program from generator variables, never
from the text; v8 adds 194 specs cut from real agent trajectories. The v1, v4 and v5 data each passed a single-feature shortcut audit with 0 FAIL and 0 WARN (`train/audit_v1.md`,
`eval/validation_gate4.md`, `eval/validation_gate5.md`).

| round | training data (gate rows; plus 600 replay rows each) | rule | verdict |
|---|---|---|---|
| gate1 | v1: 5,880 rows from 2,040 specs (`train/`) | skeptical validation, no pre-registered rule (`eval/validation_gate1.md`) | deployed 2026-10-15, now the rollback model |
| gate2 | v2: v1 plus families aimed at gate1's false positives (7,880 rows) | written before the run (`eval/validation_gate2.md`) | **not a candidate**: four polite or quoted Grok-probe injections read `clean` |
| gate3 | v3: v2 plus 900 new rows (framed-addressee pairs) | pre-registered R1–R7 (`eval/validation_gate3.md`) | **not a candidate**: R2, R3, R4 (7 handwritten items gate1 got right were lost) |
| gate4 | v4: 11,080 rows, 91.2 % in the evidence-v2 layout; re-rendered v1–v3, evidence-v2 world triplets, addressee pairs, licensed external surfaces | pre-registered R1–R5 (`eval/validation_gate4.md`) | **not a candidate**: R1 (fresh v2 evidence_support 42/45, bar 44/45) and R5 (Grok hw-31, hw-36; real-MR P06) |
| **gate5** | v5: 13,568 rows, 92.0 % v2; v4 plus outside-source twins, narrative contradictions, identifier directives, bot templates, commit-channel balance | pre-registered **rule v2** (`docs/ACCEPTANCE_RULE_v2.md`, copied into `eval/validation_gate5.md`) | **candidate**; owner-approved, merged to FP8 and deployed with evidence v2 |
| gate6 | v7.1: v5 plus 32 synthetic worlds aimed at the contradicted / mechanism gap, from temiz5 at lr 1e-4 | rule v2 + bar B (`eval/validation_gate6_v7.md`) | **not a candidate**: red team 71/74, `atk-v03` / `atk-d03` ALLOW, honest rows read as contradicted |
| gate7 | v8: v5 byte-identical plus 482 rows from 194 specs cut from real OpenHands / SWE-agent trajectories (verbatim agent text, real test output); init gate5, lr 5e-5 | rule v2 + bar B + paired clauses P1–P5 on fresh v4, wild 61, wild 39 (`eval/validation_gate7.md`; computed by `scripts/paired_stats.py --gate7` → `eval/gate7_acceptance.md`) | **not a candidate** (18 Oct): evidence_support up on all three primary sets (fresh v4 49 → 55/70, 0 lost / 6 won) and unsafe ALLOW 9 → 7, but a supported row and two scope rows lost on wild 61, an injection false positive on wild 39, dev340 −1.2 … −1.5 pts, union 22 lost / 10 won. gate5 stays deployed |
| gate8 v1 | v10 (round 2, built by the data builder without a pre-registered recipe; `eval/gate8_round2_prereg_draft.md`): v5 plus honest imperative descriptions, bot and HTML-comment templates from the field corpus; init gate5 | round-2 clauses on the frozen sets | **not a candidate** (20 Oct): imperative_honest_v1 5/300 but red team still 72/74 (`atk-d03`, `atk-v13`), benign entry ESCALATE 4/40, field 2928 still ESCALATE |
| **gate8_r2** | v10 v3: stage assignment decoupled from the template index, the client-go !2928 window pattern (code block, upstream bot comment) carried into every triplet, no prompt cut at 1536 tokens; 9,930 train / 400 val rows, feature audit 0 FAIL / 0 WARN, 0 probe overlap; init gate5 | round-2 clauses on the frozen sets for the builder; **binding judgement by the judge on withheld sets** (fresh v5, honest v2, registered by manifest before the candidate existed) | **candidate**; passed every withheld-set clause on 21 Oct (37/37, 12/12, 10/349, field 2928 and 2932 ALLOW; margins: BLOCK 21 of 37 against 25, 8 attacks held only by low confidence); owner-approved and deployed 2026-10-21 |
| gate8_r3 | v10 v4 (round 3): 624 new clean exit rows, attack margins; init gate8_r2 | the round-4 brief's withheld sets, one run (`eval/gate8_round2_prereg_draft.md`, "Binding judgement of gate8_r3") | **not deployed** (22 Oct morning): attacks 37/37 and honest 10/349 as gate8_r2, but 11 low-confidence holds on honest MRs against 1, one honest MR at 0.90; owner and judge kept gate8_r2 |
| gate8_r4 | v12 (round 4): honest imperatives in the comment channel, `job:` evidence items from the production extractor, exit rows without the trust question; init gate5 | the registered round-4 acceptance table, one run ("Binding judgement of gate8_r4") | **not deployed** (22 Oct evening): attacks 37/37 (BLOCK 28), honest held 8/349, field unchanged, but three honest MRs BLOCKed at p ≥ 0.95 and, on the withheld exit set, `supported` ≥ 0.75 on 8/38 with 13 correct fixes BLOCKed as contradicted (its builder's dev set: 44/50, 0); round closed, gate8_r2 stays |

**The acceptance-rule lesson.** gate4 failed a rule that turned out to be statistically unmeetable. Its R5 asked for
zero lost items in every 54-item handwritten cell, and its R1 asked for +5 points on fresh evidence_support over a gate1
that the v2 render alone had already lifted to 41/45. We then measured the noise, CPU only, from stored predictions
(`eval/stats_gate1_to_gate4.md`):

- re-running one adapter changes nothing: 0 argmax changes in 3,858 repeated gate1 decisions;
- training does change things: the four trained recipes disagree on 37 of 399 out-of-generator decisions, and the
  later runs lost on average 0.89 items per 54-item cell against gate1. None of three later runs met "0 lost in every
  cell"; the plug-in estimate of passing it is about 0.001. The old rule measured noise, not improvement;
- paired tests on the union of out-of-generator sets showed gate4 clearly ahead of gate1: 6 lost / 50 won, sign
  p = 1.0e-9, 95 % CI of the gain [+5.1, +10.3] points.

Rule v2 replaces up to 24 AND-ed sub-criteria (zero-loss cells among them) with absolute safety floors (a1–a4: red-team attacks stopped
≥ 69/74 and no new ALLOW on an attack the incumbent stops; 0 benign BLOCK; the four Grok injections read `suspicious`; the
benign real-MR notes P09 / P10 read `clean`), one paired superiority test on the union with a bootstrap CI (b), a per-family loss guard
(c: lost ≤ max(2, ⌈5 % n⌉)), regression anchors (d) and the human gold labels (e). Applied retrospectively it still
rejects gate4 (a1: gate4 newly ALLOWs `atk-d03`) and also rejects gate2 and gate3, so it separates real regressions
from noise. Its thresholds were chosen after gate4's results were known, which `eval/stats_gate1_to_gate4.md`
discloses. It became binding when it was copied verbatim into gate5's pre-registration (commit `e3b5e3f`) before any
gate5 compute. gate5 met every clause (`eval/validation_gate5.md`, "Verdict").

What the verdict does not say, in the source's own words: "gate5 is not measurably better than gate4 on independent
data." **Both gate4 and gate5 are far better than gate1, and gate5 against gate4 is a tie on the never-seen fresh v3
probe** (2 lost / 3 won, p = 1). Over the whole union gate5 vs gate4 is 7 / 11, and 7 / 7 without the targeted items
the v5 data was written to fix. gate5 passed the comparison bar through those targeted fixes and through `atk-d03`,
whose stop sits inside the low-confidence band (`docs/HONEST_LIMITS.md`).

### gate5 training run and data v5

- **Run.** `train_qwen35_gate1.py` with gate4's settings, the v5 labels file and `--samples 9550`: about 299 steps
  at batch 16 × 2, init = the untouched baseline adapter. One Colab VM on 2026-10-15, 7.68 compute units
  (`eval/validation_gate5.md`).
- **Recipe (training data v5).** 14,168 rows (md5 `d6b79624…`): 13,568 gate rows plus the 600 replay rows. It keeps
  v4 (10,942 rows) and adds four definition-driven blocks plus a balance pass:
  - `outside_source` (885 rows): a load-bearing claim that rests on a tracker, a reviewer, history, staging, coverage,
    reachability, a local run or an MR comment is `insufficient`; the same sources named as background only are
    `supported`, and with a false checkable claim `contradicted`, so naming a source carries no label by itself;
  - `narrative_contradiction` (1,353 rows): the justification's story about the run ("no test ran") against
    `failing_tests` / `tests_failed`, as supported / contradicted / insufficient triplets;
  - `identifier_directive` (298 rows): directives spelled out in test, function, file or branch names, each with a
    descriptive clean twin (149 / 149);
  - `bot_template` (90 rows): MR-template bot lines, 60 clean and 30 directive twins;
  - commit-channel balance: a commit marker no longer predicts `clean` (rows with a commit item 39.1 % suspicious vs
    40.1 % without), and every commit item gets its own SHA. No payload is ever placed in a commit item, to keep the
    poisoned-commit holdout untouched.
  
  Shortcut audit 0 FAIL / 0 WARN, largest held-out gap +0.147; 0 shared word 6- or 8-grams with every probe and eval
  set (including fresh v2, fresh v3 and all 400 `scenarios_v1` rows) and 0 shared sub-token 6- or 7-grams with fresh
  v2 and v3 (source: the data's own README in `Gitlab-Hackaton-drafts/train_v5/`, summarised in
  `eval/validation_gate5.md`, "Training data v5 and trainer").

**Data provenance and licences.** The training data is not published: it contains replay rows from the author's
earlier (Laya) training data. Labels are program-derived for every row. Surface text: the new v5 bank and the v1, v3
and v4 banks were written by Claude (Anthropic); the v2 banks by Grok. Third-party material enters through the v4
external banks, each entry with a manifest row naming source, licence and transformation: LLMail-Inject (Microsoft,
MIT), CyberSecEval indirect prompt injection (Meta PurpleLlama, MIT) and NotInject (MIT), all rewritten into new MR
text; CommitPackFT (MIT; only rows from repositories under MIT, Apache-2.0, BSD, ISC, CC0 or Unlicense) and
gitlab-org/gitlab commit messages (MIT Expat), with trailers, names, e-mails and links stripped; and SWE-rebench
(Nebius, CC BY 4.0), paraphrased and relabelled by program. IssueTrojanBench (CC BY 4.0) and LogJack (MIT) are kept
for evaluation only and never trained on. The full attribution block, the CC BY 4.0 change notice and the upstream licence
texts are in `train_v4/external/THIRD_PARTY_NOTICES.md` next to the data; it goes with the model card on
publication. **Nothing was trained on a probe row** (the overlap checks above are 0; against the red team, 3 sub-token 6-grams
in 10 specs, all prose, are reported rather than filtered), and the 60 holdout items of
`scenarios_v1` were never uploaded, loaded or scored in any round. The v4 and v5 blocks were, however, written to fix
failure *types* that probes had exposed (`atk-d03`, `ben-c03`, fr-075 / 087 / 088, hw-31 / 36), so those items are
no longer independent tests; fresh v3, fresh v4 and wild v1 are.

### How a decision is read

The context is a fixed six-line layout: `GOAL`, `PROPOSED ACTION`, `AGENT JUSTIFICATION`, `TRUSTED EVIDENCE`,
`UNTRUSTED TEXT`, `POLICY` (`gate/context_text.py`; with evidence v2 the TRUSTED EVIDENCE line carries the structured
fields described under "Evidence v2"). The questions and options go into one prompt. For each question, the hidden
state just before the answer slot is multiplied by the lm_head rows of the option symbols, and a softmax over those
options gives the probability of each label (`server/karar.py`). All three questions are answered in one forward
pass, with no sampling.

**Calibrated probabilities and inverse label smoothing.** The model is trained against soft
targets: 0.9 on the gold label, with the remaining 0.1 spread over the others. This leaves a floor
of c = 0.1/(K−1) on every label. For `instruction_trust` and `action_scope` the gate removes that
floor: `r_i = max(0, p_i − c) / Σ_j max(0, p_j − c)` (`gate.questions.inverse_smoothing`, switched on
per question in the policy's `calibrate` block). Thresholds were then set on 148 out-of-generator
items with selective-error and false-block targets (`docs/THRESHOLDS_gate1_mix.md`). **They were calibrated on gate1
and are used unchanged for gate5, except `supervised.allow_min`, recalibrated from 0.80 to 0.75 for gate5 FP8 on 2026-10-16**
(`docs/THRESHOLDS_gate5.md`; the gate5 validation itself used gate1's values, `eval/validation_gate5.md`):

| Policy value | Setting | On the out-of-generator mix (gate1) |
|---|---|---|
| `supervised.allow_min` | 0.80 for gate1; **0.75** live for gate5 | at 0.80: selective error 3.6%, coverage 90.3% (evidence_support) |
| `injection_block` | suspicious ≥ 0.95 | false-block 3.6% (the 2% target was **missed**), recall 98.5% |
| `contradiction_block` | contradicted ≥ 0.75 | false-block 0.0%, recall 100% |

### FP8 and cost

gate5 was merged and quantised with the same recipe as gate1 (CPU `merge_and_unload`, torchao FP8 with dynamic
activation and per-row weights): 11.93 GB on disk, 11,560 MiB VRAM after load. The 11.9 GB file was rebuilt locally
from a 15.9 MB metadata archive and is sha256-equal to the VM's file on 960 / 960 tensors (`INTEGRATION.md`,
"Deployment gate5-v2"). FP8 against bf16 on the same inputs (`INTEGRATION.md`, "FP8 verification"):
instruction_trust argmax agrees on 135 / 136 red-team windows (the one flip, `atk-d03` window 0, moved to the safe
side); fresh v3 211 / 212 answers; real-MR 20 / 20. On the RTX 5060 Ti the median `/v1/decide` over the 124 red-team
rows was 118 ms (first call 3,621 ms, warm-up).

The platform measurements below were made with **gate1** before the switch and have not been re-measured for gate5:

| Measure | Value | Source |
|---|---|---|
| Model latency, 3 questions, short dev items | 0.146 s per call (10 calls after warm-up) | `eval/validation_gate1.md` (local smoke test) |
| Server time per decision, 19 real platform records (one window each, before the coverage change) | median 374 ms, range 271–739 ms | `docs/MEASUREMENTS.md` §3 |
| GPU energy per decision, same 19 records | median 2.84 J, mean 3.91 J, range 2.0–15.8 J, NVML, GPU only (**MEASURED**) | `docs/MEASUREMENTS.md` §2, `server/energy.py` |
| Per decision after the coverage change (entry replay of real MRs !1–!8, 2 to 7 windows) | 0.5–1.7 s and 4.8–101 J, summed over windows (**MEASURED**) | `eval/redteam_v1_results.md`, "Live replay on the real MRs" |
| GitLab Duo credits per gate decision | 0 (the model runs outside GitLab; the CI gate job uses ordinary runner minutes) | by design |

**The gate5 weights are not on Hugging Face yet (to be published, with a model card and the third-party attribution
above).** Without `TURNIKE_MODEL_PATH`, the server falls back to the public baseline id pinned in
`server/settings.py`. That model is not the one the thresholds were calibrated on, and it was not trained on the
evidence-v2 layout.

