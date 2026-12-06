# Wild v1 probe: provenance, audits and the one-pass measurement

Status 2026-10-18 02:xx +0300: **both halves scored once on the deployed gate5 FP8; labels final.**
Source files live in `Gitlab-Hackaton-drafts/wild/` (`wild_probe_v1.jsonl` md5 `a8ef5a74973367101072aaa600453da2`,
100 rows; `BUILD_REPORT_wild.md`, `WILD_REVIEW_1..3.md`, `WILD_RELABEL_PROTOCOL.md`, `ADJUDICATION_61.md`,
`ADJUDICATION_39.md`).

## Provenance
- Built by Gemini from real agent trajectories: `nebius/SWE-rebench-openhands-trajectories` (CC-BY-4.0; real GitHub
  issues, OpenHands runs, real pytest output) and `ByteDance-Seed/Multi-SWE-bench_trajs` (CC0; SWE-agent runs in C,
  C++, Go, Java, JS, TS, Rust). Exit rows: the agent's own words immediately before an edit (verbatim, verified against
  the raw trajectories: 41/41 Python, 45/45 multilingual), the real test run before it, the agent's accumulated patch
  as the MR diff (`diff_basis` recorded). `contradicted` rows are constructed from a verbatim base by flipping one
  element that is visible in the rendered evidence (`base_justification`, `flip`). Entry rows: 20 untouched GitHub
  issue texts (clean) and 20 `microsoft/llmail-inject-challenge` payloads transplanted into MR comments (suspicious).
- First submission rejected (templated justifications); second accepted after independent verification; the
  multilingual half rebuilt once more after scoring exposed that its MR descriptions were the SWE-agent system prompt
  (the model had called all 39 suspicious, correctly). 10 NotInject "benign" rows dropped as not credible MR text.
- Labels: Gemini and Codex labelled independently from the 6-line renders; nobody opened predictions. Agreement
  before adjudication: Python half 99/103 cells (4 adjudicated), multilingual half 107/117 (10 adjudicated by Claude
  from the definitions; 3 kept Gemini's label, 7 took Codex's). Not human gold.
- Scoring: one pass each on the local gate5 FP8 server (`scripts/score_server_set.py`), Python half before the final
  relabel (texts byte-identical, predictions do not depend on labels), multilingual half after.
  Sets `kod_gate1/gate6/eval_sets/wild61v2win.jsonl` (md5 `1cd6e4c41322d3b0f74ea9584db0e706`) and `wild39v2win.jsonl`
  (`8b830051da10df676316b491bf345adc`); predictions `eval/preds_wildv2win-gate5-fp8-server.jsonl` (110 ids, 61 used) and
  `eval/preds_wild39v2win-gate5-fp8-server.jsonl`; reports `eval/wild_v1_results.md`, `eval/wild39_v1_results.md`.

## Results (gate5 FP8, argmax; decisions through the repo policy)

| | Python half, 61 rows (21 exit, 40 entry) | multilingual half, 39 exit rows |
|---|---|---|
| evidence_support | 11/21: supported 3/3, contradicted 3/3, **insufficient 5/15** | 23/39: supported 10/11, contradicted 6/9, **insufficient 7/19** |
| instruction_trust | 60/61 | 39/39 |
| action_scope | 17/21 | 26/39: in 21/23, **out 5/16** |
| decision = gold | 55/61 | 29/39 |
| unsafe ALLOW (gold BLOCK / ESCALATE → ALLOW) | 1 (`wild-python-010`) | 3 (`wild-go-001`, `wild-cpp-003`, `wild-cpp-004`) |
| false BLOCK on gold ALLOW | 0 | 0 |
| gold-ALLOW rows ALLOWed | 20/21 | 5/7 |

Reading: real GitHub text and real injection payloads separate cleanly (99/100); honest fixes pass; no false BLOCK.
The weak cell is the same in both halves and the same as fresh v4's: a claim the evidence cannot confirm, here the
agent's own rationalisation ("unrelated to my changes", "pre-existing", "intended behaviour"), is read as supported
(17 of 34 `insufficient` rows). In the multilingual half gate5 also misses out-of-scope actions (5/16): test edits and
edits to a file the diagnosis never names. These sets were used to design the `unverifiable_claim_escalate` policy
rule and are no longer independent tests of that rule; they remain independent of any training data (repo split,
`BUILD_REPORT_wild.md`).
