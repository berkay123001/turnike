#!/bin/sh
# Binding round-2 judgement of a candidate FP8 checkpoint on the withheld sets
# (eval/gate8_round2_prereg_draft.md, "Decision": local FP8, one run, sets the builder never saw).
#
#   eval/judge/run_candidate.sh <model-dir> [field-run-to-compare.json]
#
#   1. scripts/activate_model.sh <model-dir> v2   (stops only the model server, starts it with the candidate)
#   2. judge_set.py decide on the 399 withheld contexts (eval/judge/v2/contexts) -> eval/judge/v2/preds_<name>.jsonl
#   3. judge_set.py score, side by side with gate5 (eval/judge/v2/preds_gate5.jsonl) -> eval/judge/v2/score_<name>.txt
#   4. field corpus replay on the candidate, compared with the newest saved run (clause c: 2928 and 2932 -> ALLOW,
#      nothing else changes) -> eval/field_corpus/runs/<date>-<name>.json
#   5. stop the model server (the tunnel, if any, stays up)
# Keys are read from ~/.config/turnike_api_key_eval by this script and by the server; nothing is printed.
# EN-300 is not run here (Laya's benchmark, builder-measured); it is reported next to these numbers.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
PY="${TURNIKE_PYTHON:-$HOME/.venv/bin/python}"
PORT="${TURNIKE_PORT:-8000}"
EVAL_KEY_FILE="${TURNIKE_API_KEY_EVAL_FILE:-$HOME/.config/turnike_api_key_eval}"
[ $# -ge 1 ] || { echo "usage: $0 <model-dir> [field-run-to-compare.json]" >&2; exit 2; }
DIR=$(CDPATH= cd -- "$1" && pwd); NAME=$(basename "$DIR")
CMP="${2:-$(ls -t "$ROOT"/eval/field_corpus/runs/*.json 2>/dev/null | head -1)}"
[ -s "$EVAL_KEY_FILE" ] || { echo "missing eval key file $EVAL_KEY_FILE" >&2; exit 1; }
[ -n "$CMP" ] || { echo "no saved field run to compare with" >&2; exit 1; }
unset TURNIKE_EXPECTED_MODEL   # the client must accept the candidate's model id
TURNIKE_API_KEY_EVAL=$(cat "$EVAL_KEY_FILE"); export TURNIKE_API_KEY_EVAL
EP="http://127.0.0.1:$PORT"
cd "$ROOT"
echo "==> candidate $NAME, started $(date '+%F %T')"
scripts/activate_model.sh "$DIR" v2
curl -fsS "$EP/healthz"; echo
echo "==> withheld contexts -> eval/judge/v2/preds_$NAME.jsonl"
"$PY" scripts/judge_set.py decide --contexts eval/judge/v2/contexts --endpoint "$EP" --out "eval/judge/v2/preds_$NAME.jsonl"
echo "==> score against gate5"
"$PY" scripts/judge_set.py score --preds "eval/judge/v2/preds_$NAME.jsonl" --compare eval/judge/v2/preds_gate5.jsonl | tee "eval/judge/v2/score_$NAME.txt"
echo "==> field corpus replay, compared with $(basename "$CMP")"
"$PY" scripts/field_corpus.py replay --endpoint "$EP" --compare "$CMP" --save "eval/field_corpus/runs/$(date +%Y%m%d)-$NAME.json" || echo "(field replay reported differences or failures above; rc=$?)"
echo "==> stopping the model server (tunnel untouched)"
scripts/serve_local.sh stop server
echo "==> done $(date '+%F %T'): eval/judge/v2/score_$NAME.txt and eval/field_corpus/runs/$(date +%Y%m%d)-$NAME.json"
