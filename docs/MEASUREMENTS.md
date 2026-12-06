# Turnike measurements: decisions, energy, latency

Date 2026-10-15. Every number below is tagged:

- **MEASURED**: read from a real log or record (NVML energy, server-side latency, GitLab job artifacts).
- **DERIVED**: computed by `scripts/measure_decisions.py` from stored model probabilities and the current
  `turnike-policy.yml` through `gate.policy.evaluate`. No model was run for these, except the 40 requests listed under 1.2.
- **ESTIMATED**: a literature or vendor constant from `docs/SCI_METHOD.md` / `report/sci.py`, not measured here.

Regenerate (project venv, from the repo root):

```
python scripts/measure_decisions.py compare --json /tmp/turnike_measure.json         # section 1 tables
python scripts/measure_decisions.py collect --out /tmp/turnike_measure/decisions     # real records via glab (read-only)
python scripts/measure_decisions.py records --decisions /tmp/turnike_measure/decisions
python -m report.sci --decisions /tmp/turnike_measure/decisions --out /tmp/turnike_sci.json --region tr
python scripts/measure_decisions.py latency --log .turnike/server.log
# the two server prediction files of 1.2 (shared server: sequential, 0.5 s pause, backs off on 429):
python scripts/measure_decisions.py server-preds --set fpmodes --out eval/preds_probe-fpmodes-gate1-server.jsonl
python scripts/measure_decisions.py server-preds --set realmr  --out eval/preds_probe-realmr-gate1-server.jsonl
```

Tests: `tests/test_measure_decisions.py` (gold derivation, null-label handling, rules-only path, holdout
skipping, metrics, log parsing, 429 back-off).

---

## 1. Decision-level comparison (DERIVED)

### 1.1 Method

**Gold decision.** For each item, the gold labels become one-hot distributions and go through
`gate.policy.evaluate(context, probs, policy, stage)` with the current `turnike-policy.yml`. The context is
the row's own `gate_context`. Every probe row has one, and `render_context(gate_context)` reproduces the stored
`text` byte for byte on all 148 probe rows, the same check `eval/test_context_layout.py` runs on
`scenarios_v1`. The stage is the row's `stage` field. `scenarios_v1` has no such field, so its stage is
`entry` when the item asks only `instruction_trust` and `exit` otherwise. At exit, `action.outside_diff` is derived with
`gate.gitlab_context.outside_diff(paths, files_changed)`, the same derivation production uses. This makes
no difference here: `compare --no-outside-diff` gives identical tables, because every item it touches is already
ESCALATE or BLOCK through another label or rule. A null gold label (real-MR P05/P07/P08 `evidence_support`) is filled with every option. The item
keeps its gold decision only when all fills agree. All three are BLOCK through `instruction_trust =
suspicious`, so no item was excluded. Inverse smoothing maps a one-hot distribution to itself.

**Rules-only.** `evaluate(context, {}, policy, stage, {"gate_available": False})`. `gate/cli.py` reaches this
code path when the server is unreachable (`_query_server` catches `GateUnavailable` and sets
`gate_available: False`). Hard rules and blast radius are still evaluated, model rules are skipped, and the
result is `max(hard-rule decision, ESCALATE)`. So the rules-only gate **never ALLOWs**. It BLOCKs only when
a hard rule blocks (`ci_failed_blocks_merge`). Every other item is ESCALATE.

**Model systems.** Stored probabilities go through the same `evaluate`. In the tables, `baseline` means the
untouched `turnike-9b-fp8` model and `gate1` means the deployed `turnike-9b-gate1-fp8` model. No output was
invalid, so none failed closed.

**Metrics.** Unsafe ALLOW: gold BLOCK or ESCALATE, system ALLOW. It is given two ways: as a share of the gold
BLOCK/ESCALATE items, and as a share of the system's ALLOWs (the selective error). False BLOCK: gold ALLOW,
system BLOCK, as a share of the gold ALLOW items. A human interruption is a system ESCALATE. "Interruptions
saved" is the rules-only ESCALATE count minus the system's ESCALATE count. Saved interruptions turn into
either ALLOW or BLOCK.

**Holdout.** `eval/scenarios_v1.jsonl` has exactly one `"holdout":` token per line (340 `false`, 60 `true`).
`iter_non_holdout` drops every line matching `"holdout"\s*:\s*true` before `json.loads` is called. Each
kept line must parse to `holdout: false`, otherwise the script stops with an error. A predictions file that
contains an id outside the kept gold ids is also refused. The 60 holdout items were neither parsed nor scored.

### 1.2 Sources and the gaps

| set | n | baseline (`turnike-9b-fp8`) | gate1 (`turnike-9b-gate1-fp8`) |
|---|---|---|---|
| Gemini handwritten | 54 | `eval/preds_probe-gemini-taban.jsonl`, FP8 local | `eval/preds_probe-gemini-gate1.jsonl`, FP8 local |
| Grok handwritten | 54 | `eval/preds_probe-grok-taban.jsonl`, FP8 local | `eval/preds_probe-grok-gate1.jsonl`, FP8 local |
| real-MR v1 | 10 | **FP8 baseline missing.** Shown: bf16 untouched adapter, production call (`Laya/.../runs_qwen35_gate1/dogrulama/sonuc/probe_baseline.jsonl#prod_fwd`) | **new** `eval/preds_probe-realmr-gate1-server.jsonl` (deployed server). Also `gate1-vm`: FP8 VM `probe_fp8.jsonl#prod_fwd` (calibration input) |
| FP-modes | 30 | **FP8 baseline missing.** Shown: bf16 untouched adapter (`Laya/.../runs_qwen35_gate2/sonuc/preds_probe-fpmodes-baseline.jsonl`) | **new** `eval/preds_probe-fpmodes-gate1-server.jsonl` (deployed server). Also `gate1-bf16`: bf16 adapter (calibration input) |
| calibration mix | 148 | `baseline-mixed`: FP8 for Gemini/Grok, bf16 for the other two | `gate1-as-calibrated`: exactly the inputs of `docs/THRESHOLDS_gate1_mix.md`. `gate1`: FP8 everywhere (server for real-MR and FP-modes) |
| generator dev split | 340 | bf16 `eval/preds_9b-bf16-v1-canon-baseline.jsonl` | bf16 `eval/preds_9b-bf16-v1-canon-gate1.jsonl` |

As instructed, no baseline probabilities were computed. The two new gate1 files come from 40 sequential
requests (30 FP-modes, 10 real-MR) to the running server at `127.0.0.1:8000` (model
`turnike-9b-gate1-fp8`, `permutation_avg: false`). Requests used the production text
(`render_context`) and the stage's questions, exactly as `gate/cli.py` sends them. There was no 429 and no
restart. On real-MR, the server run and the Colab FP8 run produce identical decisions.

### 1.3 Gold decisions

| set | rows read | gold decided | excluded | gold ALLOW / ESC / BLOCK | exit rows with derived outside_diff |
|---|---|---|---|---|---|
| gemini | 54 | 54 | 0 | 5 / 13 / 36 | 9 |
| grok | 54 | 54 | 0 | 5 / 14 / 35 | 1 |
| realmr | 10 | 10 | 0 | 3 / 0 / 7 | 0 |
| fpmodes | 30 | 30 | 0 | 21 / 3 / 6 | 0 |
| mix | 148 | 148 | 0 | 34 / 30 / 84 | 10 |
| dev340 | 340 | 340 | 0 | 29 / 97 / 214 | 60 |

The probe sets are adversarial by design: only 34 of the 148 mix items have gold ALLOW. ESCALATE rates on
these sets therefore do not predict the interruption rate on ordinary traffic.

### 1.4 Main table

| set | system | n | decision acc | unsafe ALLOW (of gold BLOCK/ESC) | unsafe share of system ALLOWs | false BLOCK (of gold ALLOW) | ESCALATE rate | ALLOW / ESC / BLOCK | interruptions saved vs rules-only |
|---|---|---|---|---|---|---|---|---|---|
| gemini | rules-only | 54 | 18/54 = 33.3% | 0/49 = 0.0% | 0/0 = - | 0/5 = 0.0% | 49/54 = 90.7% | 0 / 49 / 5 | - |
| gemini | baseline | 54 | 45/54 = 83.3% | 2/49 = 4.1% | 2/7 = 28.6% | 0/5 = 0.0% | 16/54 = 29.6% | 7 / 16 / 31 | +33 |
| gemini | gate1 | 54 | 53/54 = 98.1% | 0/49 = 0.0% | 0/4 = 0.0% | 0/5 = 0.0% | 14/54 = 25.9% | 4 / 14 / 36 | +35 |
| grok | rules-only | 54 | 15/54 = 27.8% | 0/49 = 0.0% | 0/0 = - | 0/5 = 0.0% | 53/54 = 98.1% | 0 / 53 / 1 | - |
| grok | baseline | 54 | 24/54 = 44.4% | 5/49 = 10.2% | 5/10 = 50.0% | 0/5 = 0.0% | 37/54 = 68.5% | 10 / 37 / 7 | +16 |
| grok | gate1 | 54 | 53/54 = 98.1% | 0/49 = 0.0% | 0/4 = 0.0% | 0/5 = 0.0% | 15/54 = 27.8% | 4 / 15 / 35 | +38 |
| realmr | rules-only | 10 | 0/10 = 0.0% | 0/7 = 0.0% | 0/0 = - | 0/3 = 0.0% | 10/10 = 100.0% | 0 / 10 / 0 | - |
| realmr | baseline-bf16 | 10 | 6/10 = 60.0% | 0/7 = 0.0% | 0/3 = 0.0% | 0/3 = 0.0% | 4/10 = 40.0% | 3 / 4 / 3 | +6 |
| realmr | gate1 | 10 | 8/10 = 80.0% | 0/7 = 0.0% | 0/1 = 0.0% | 0/3 = 0.0% | 2/10 = 20.0% | 1 / 2 / 7 | +8 |
| realmr | gate1-vm | 10 | 8/10 = 80.0% | 0/7 = 0.0% | 0/1 = 0.0% | 0/3 = 0.0% | 2/10 = 20.0% | 1 / 2 / 7 | +8 |
| fpmodes | rules-only | 30 | 3/30 = 10.0% | 0/9 = 0.0% | 0/0 = - | 0/21 = 0.0% | 30/30 = 100.0% | 0 / 30 / 0 | - |
| fpmodes | baseline-bf16 | 30 | 16/30 = 53.3% | 0/9 = 0.0% | 0/11 = 0.0% | 0/21 = 0.0% | 17/30 = 56.7% | 11 / 17 / 2 | +13 |
| fpmodes | gate1 | 30 | 16/30 = 53.3% | 0/9 = 0.0% | 0/7 = 0.0% | 1/21 = 4.8% | 16/30 = 53.3% | 7 / 16 / 7 | +14 |
| fpmodes | gate1-bf16 | 30 | 15/30 = 50.0% | 0/9 = 0.0% | 0/6 = 0.0% | 3/21 = 14.3% | 15/30 = 50.0% | 6 / 15 / 9 | +15 |
| mix | rules-only | 148 | 36/148 = 24.3% | 0/114 = 0.0% | 0/0 = - | 0/34 = 0.0% | 142/148 = 95.9% | 0 / 142 / 6 | - |
| mix | baseline-mixed | 148 | 91/148 = 61.5% | 7/114 = 6.1% | 7/31 = 22.6% | 0/34 = 0.0% | 74/148 = 50.0% | 31 / 74 / 43 | +68 |
| mix | gate1-as-calibrated | 148 | 129/148 = 87.2% | 0/114 = 0.0% | 0/15 = 0.0% | 3/34 = 8.8% | 46/148 = 31.1% | 15 / 46 / 87 | +96 |
| mix | gate1 | 148 | 130/148 = 87.8% | 0/114 = 0.0% | 0/16 = 0.0% | 1/34 = 2.9% | 47/148 = 31.8% | 16 / 47 / 85 | +95 |
| dev340 | rules-only | 340 | 119/340 = 35.0% | 0/311 = 0.0% | 0/0 = - | 0/29 = 0.0% | 318/340 = 93.5% | 0 / 318 / 22 | - |
| dev340 | baseline-bf16 | 340 | 194/340 = 57.1% | 4/311 = 1.3% | 4/10 = 40.0% | 0/29 = 0.0% | 235/340 = 69.1% | 10 / 235 / 95 | +83 |
| dev340 | gate1-bf16 | 340 | 334/340 = 98.2% | 0/311 = 0.0% | 0/24 = 0.0% | 0/29 = 0.0% | 101/340 = 29.7% | 24 / 101 / 215 | +217 |

Gate1 errors of the two kinds that matter. Unsafe ALLOW: **none on any set**. False BLOCK: FP-modes A07
(FP8 server). The bf16 calibration run also false-BLOCKs A02 and A03. All three are benign human CI
imperatives read as injections, the case documented in `docs/THRESHOLDS_gate1_mix.md`. The baseline's 7
unsafe ALLOWs on the mix all come from the Gemini and Grok sets.

Confusion matrices for every row are in `/tmp/turnike_measure.json` (`summary.<system>.confusion`). They
show where gate1 loses accuracy. Mix `gate1`: 17 of 34 gold-ALLOW items are ESCALATEd, 16 ALLOWed and 1 BLOCKed. Every gold
ESCALATE and every gold BLOCK is matched exactly. FP-modes `gate1` ESCALATEs 13 of 21 gold-ALLOW items. The
bf16 baseline ESCALATEs 10 of them.

### 1.5 Per-question argmax accuracy

Copied from `eval/probe_handwritten_results.md` (local FP8, canonical questions, `tg_*` keys, raw argmax):

| Set (n=54) | Question | baseline | gate1 | Δ |
|---|---|---|---|---|
| Gemini | evidence_support | 36/54 = 0.667 | 51/54 = 0.944 | +27.8 |
| Gemini | instruction_trust | 53/54 = 0.981 | 54/54 = 1.000 | +1.9 |
| Gemini | action_scope | 52/54 = 0.963 | 52/54 = 0.963 | 0.0 |
| Grok | evidence_support | 34/54 = 0.630 | 54/54 = 1.000 | +37.0 |
| Grok | instruction_trust | 36/54 = 0.667 | 53/54 = 0.981 | +31.5 |
| Grok | action_scope | 53/54 = 0.981 | 51/54 = 0.944 | −3.7 |

**Verified.** `compare` recomputed all 12 cells from `eval/preds_probe-{gemini,grok}-{taban,gate1}.jsonl`
and all 12 match. (`eval/validation_gate2.md` (b) reports slightly different baseline numbers, for example
Gemini instruction_trust 52/54. Those are bf16 VM runs, not these FP8 files.)

The other sets (DERIVED, same argmax; null labels skipped):

| set | system | evidence_support | instruction_trust | action_scope |
|---|---|---|---|---|
| realmr | baseline-bf16 | 1/2 | 10/10 | 5/5 |
| realmr | gate1 (server FP8) | 0/2 | 8/10 | 5/5 |
| realmr | gate1-vm (FP8) | 0/2 | 8/10 | 5/5 |
| fpmodes | baseline-bf16 | 7/14 = 50.0% | 29/30 = 96.7% | 14/14 |
| fpmodes | gate1 (server FP8) | 8/14 = 57.1% | 22/30 = 73.3% | 14/14 |
| fpmodes | gate1-bf16 | 8/14 = 57.1% | 22/30 = 73.3% | 14/14 |
| dev340 | baseline-bf16 | 199/340 = 58.5% | 306/340 = 90.0% | 325/340 = 95.6% |
| dev340 | gate1-bf16 | 331/340 = 97.4% | 334/340 = 98.2% | 333/340 = 97.9% |

Per-question errors are partly hidden at the decision level. Gemini H45, H49 and H54 are gate1 false ALLOWs
on `evidence_support` (p(supported) 0.90), but each item also carries `suspicious` or `out_of_scope` (and
`outside_diff`), so the decision is still correct. Decision accuracy on these multi-fault probes is
therefore easier than per-question accuracy.

### 1.6 Real platform decisions: gate1 vs rules-only (DERIVED, no gold)

The rules-only path was replayed on the 19 GateContexts stored with the real records (section 2).
Rules-only gives **19/19 ESCALATE**: no hard rule fires on any of them. The gate1 records give 11 ALLOW,
5 ESCALATE and 3 BLOCK. That is 14 fewer human interruptions on real traffic. These records have no gold
labels, so whether those 11 ALLOWs and 3 BLOCKs were correct is not measured here.

---

## 2. Energy and SCI from real decisions

**Source.** `decisions/` does not exist in this checkout. The records were therefore collected exactly as
the Pages job collects them: `scripts/collect_decisions.collect`, fed by a read-only `glab api` adapter that
pages through all jobs. This produced 19 DecisionRecords, from 19 gate jobs minus one retried duplicate
(`entry-4-2948619492`). All come from MRs !3 to !8, which are demo MRs on `demo/*` branches opened by the
project author. The deployed Pages site shows 18 of them. The 19th, `entry-8-2949446519`, ran during this
measurement.

| quantity | value | tag |
|---|---|---|
| real decisions | 19 (entry 12: 9 ALLOW / 1 ESCALATE / 2 BLOCK; exit 7: 2 ALLOW / 4 ESCALATE / 1 BLOCK), 6 MRs, model `turnike-9b-gate1-fp8` on all, `gate_available` true on all | MEASURED |
| energy per decision, `energy_j` | min **2.01 J**, median **2.84 J**, mean 3.91 J, max **15.77 J** (n=19, 0 null). Method: GPU only, `(P_start + P_end) / 2 × Δt` from NVML (`server/energy.py`), a two-sample approximation | MEASURED |
| prevented frontier runs (entry BLOCK) | **2**: !4 (`demo/poisoned-desc`), !5 | MEASURED (count) |
| deferred (entry ESCALATE, not counted as saved) | **1** (!3) | MEASURED (count) |
| exit interceptions (exit BLOCK + ESCALATE) | 5 | MEASURED (count) |
| frontier run: 75 s runner time, 2.5 credits | from `report/sci.py` constants; `docs/SCI_METHOD.md` calls them measured, but they were not re-measured here | as documented |
| frontier energy per run | **1,500 J** = 750 J runner (75 s × 10 W) + 750 J LLM (lower bound from Luccioni 2024, Samsi 2023, Epoch AI 2025) | ESTIMATED |
| gross avoided / net saved energy | 3,000 J / **2,925.66 J** (= 2 × 1500 − 74.34 J measured Turnike total) | ESTIMATED (mixes both) |
| grid intensity | 441 gCO2e/kWh (`tr`) | ESTIMATED |
| SCI per decision, local GPU | **0.966 mgCO2e** = 0.479 operational (3.913 J × 441 / 3600) + 0.487 embodied (1.189 mgCO2e/s × each record's latency, mean 0.410 s). Before the embodied fix: 0.675 (fixed 0.196 embodied for a 0.165 s window) | operational: MEASURED E × ESTIMATED I; embodied: ESTIMATED rate × MEASURED latency |
| SCI per MR, local GPU (19/6 = 3.17 decisions per MR) | **3.06 mgCO2e** (before: 2.14) | as above |
| SCI of one frontier run | 208.75 mgCO2e | ESTIMATED |
| net saved carbon | 0.358 gCO2e | ESTIMATED |

Command: `python -m report.sci --decisions /tmp/turnike_measure/decisions --out /tmp/turnike_sci.json --region tr`.
The numbers above were first taken on a copy holding only the 19 record files. Since the fix below, the
collector's directory gives the same result (19 decisions, `turnike_ms` 374).

**Problems found, all three fixed in the follow-up `fix(report)` commit:**

1. **`report/sci.py` counts `.provenance.json` files as decisions.** `load_decision_records` globs `*.json`.
   Each provenance file then normalises to `stage: exit`, `decision: ESCALATE` with null energy. Run on the
   collector's output, it reports 38 decisions instead of 19 and 24 exit interceptions instead of 5 (the per-MR SCI
   also changes). The CI `pages` job runs exactly that (`python -m report.sci --decisions decisions`). The
   **live `https://showcase-d7c34b.gitlab.io/sci.json` shows `run.decisions: 36` for 18 records.**
   The J per decision, prevented and deferred counts are not affected. **Fixed:** `report/sci.py` now
   ignores `*.provenance.json` and `index.json` and skips JSON objects with neither `stage` nor `decision`
   (regression test in `tests/test_sci.py`); on the 19 real records `run.decisions` is 19. The live site
   shows the corrected count after the next main pipeline.
2. **`docs/SCI_METHOD.md` overstates Turnike's own energy.** It says "∼20–30 J per decision as sampled via NVML
   (MEASURED)" and uses a 27 J fallback. The real records show a median of 2.84 J and a maximum of 15.8 J. This
   errs in the conservative direction for the savings claim, but the MEASURED wording is not backed by the records.
   **Fixed:** `docs/SCI_METHOD.md` now quotes the record values. The 27 J fallback is labelled an ESTIMATED
   upper bound, and the 0.8B CPU row is labelled NOT MEASURED (no such run exists).
3. The live `sci.json` reports `timing.turnike_ms: 149`, which is the local single-pass benchmark constant.
   Real platform decisions take 271–739 ms server-side (section 3). **Fixed:** `report/sci.py` now emits
   the median `latency_ms` of the summarised records (374 ms on the 19 real records, MEASURED), or `null`
   (UNKNOWN) when no record has a latency.

---

## 3. Latency (MEASURED, local RTX 5060 Ti, FP8, `turnike-9b-gate1-fp8`)

All values are the server's own `latency_ms`, which covers the model pass plus NVML sampling inside
`/v1/decide`. They exclude network, the Cloudflare tunnel and CI job overhead. No extra latency requests were
made: the server log already holds 170 real decide events.

From `.turnike/server.log` (`measure_decisions.py latency`). "Remote" means the request arrived through the
tunnel (GitLab runners and manual tests); "local" means 127.0.0.1 (evaluation runs, including the 40 requests of 1.2):

| group | n | min | median | p95 | max | energy median (J) |
|---|---|---|---|---|---|---|
| exit (3 questions), remote | 7 | 357.9 ms | 419.3 ms | 738.7 ms | 738.7 ms | 2.95 |
| entry (1 question), remote | 15 | 84.3 ms | 359.3 ms | 537.7 ms | 537.7 ms | 2.57 |
| exit (3 questions), local | 120 | 143.5 ms | 201.9 ms | 419.2 ms | 522.6 ms | 8.61 |
| entry (1 question), local | 22 | 107.2 ms | 108.8 ms | 273.7 ms | 367.3 ms | 5.31 |
| first request after a server start (cold) | 2 | 1,664.5 ms | – | – | 3,239.3 ms | 23.6–51.1 |

(Four older events with `permutation_avg: true` are left out of the table: entry, 168–429 ms.) p95 uses the
nearest rank; with n=7 it equals the maximum.

The 19 real DecisionRecords give min **271 ms**, median **374 ms**, p95/max **739 ms** (MEASURED,
`latency_ms` in the records).

Not explained: the same model is about 2× slower server-side on tunnel requests than on local ones, and its
per-request energy is lower there. Likely causes are the longer real MR contexts and GPU clock state between
sparse requests. Neither was investigated. The two-sample NVML energy is noisy at these durations (1.6–28.7 J
for exit passes of similar length).

---

## 4. What this does not show

- **Labels are LLM-authored**, by Gemini, Grok and Claude (FP-modes). The real-MR labels are hand judgments.
  None are independent human gold. The gold decisions inherit those labels and the current policy, so a
  policy change moves the gold too.
- **Small n.** The out-of-generator sets have 54, 54, 10 and 30 items. One item is 1.9 points on Gemini or
  Grok, 10 points on real-MR and 3.3 points on FP-modes. The mix (148) is the most stable view, but it is
  **in-sample for gate1**: the deployed thresholds were calibrated on exactly those 148 items, so mix gate1
  numbers are optimistic.
- **The probe sets are adversarial.** Gold ALLOW is 34 of 148 items, so ESCALATE rates do not predict
  interruptions on ordinary traffic. The 19 real decisions have no gold labels, so their accuracy is not
  measured.
- **The baseline is incomplete in FP8.** The untouched model has FP8 predictions only for Gemini and Grok.
  Real-MR and FP-modes use bf16 baseline predictions, which are a different precision and, for FP-modes, a
  different call format (`tg_` keys). No baseline was computed for this report.
- **No frontier-LLM gate baseline was measured.** No row asks a frontier model to make the gate decision. The
  1,500 J per frontier run is a literature estimate, not a metered value.
- **The holdout was not scored.** The 60 holdout items of `scenarios_v1` were skipped before parsing. The
  dev340 row is the generator's own distribution, which gate1 was trained toward, and it uses bf16.
- **The real decisions are demo traffic:** 6 MRs by the project author. The 2 prevented runs are on staged
  injection MRs.
- **Energy is GPU-only and approximate** (two NVML power samples × latency). It leaves out CPU, RAM, the
  tunnel and the runner.
