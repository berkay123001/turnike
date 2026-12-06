# Security review (2026-10-15)

Moved from the README front page on 2026-10-20 (text unchanged apart from cross-references).

## Security review (2026-10-15)

A read-only review of the grounding commit (3841252: grounded receipts, batch scoring, the pointer
experiment) found no CRITICAL issue. The status of every finding is in `INTEGRATION.md` "Security review
2026-10-15". In short:

- **Chat-control tokens (H1), fixed.** Strings such as `<|im_end|>` in MR text reached the prompt as
  real control tokens. `server/prompt_guard.py` now breaks every special-token string of the
  tokenizer with a word joiner. Prompts without such strings are unchanged.
- **CI secrets visible to MR pipelines (H2): open, owner action.** `TURNIKE_GITLAB_TOKEN` should
  belong to a bot user with the Reporter role only. `TURNIKE_API_KEY` and `TURNIKE_GITLAB_TOKEN`
  should be protected variables. The gate jobs should run from a pipeline execution policy or a
  protected `include:`, so MR-branch code cannot read or replace them.
- **The MR note as a per-line oracle (M4): trade-off taken.** The note keeps quotes and sources but
  drops probabilities and shows only the coarse counterfactual described above. An MR author still
  learns which line was quoted, but cannot read off how far a rewrite moved the score.
- **Secrets in quotes (M5), fixed.** Token shapes, `password=`/`secret=`/`token=`/`api_key=` values,
  URL credentials and high-entropy runs become `[redacted]` (`gate/redact.py`).
- **Pages (M6, L7), fixed.** Only DecisionRecords whose ids match `^[A-Za-z0-9_-]{1,32}$` are
  published. The console has a Content Security Policy that allows its one inline script by sha256
  (`tests/test_pages_csp.py` keeps the hash in sync).
- **Server (M1–M3, L1, L3, L4), fixed.** The pointer route is off by default (404). `/v1/decide`
  takes priority over grounding batches on the inference lock (`server/fair_lock.py`). The server
  accepts several API keys (`TURNIKE_API_KEYS`), each with its own budgets and a reserve of decide
  calls that batches cannot spend (`TURNIKE_DECIDE_RESERVED`, default 30 per window). Every path
  except `/healthz` needs a key.

