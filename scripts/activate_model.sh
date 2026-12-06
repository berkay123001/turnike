#!/bin/sh
# Switch the local model server to another merged FP8 checkpoint and set the policy's evidence_format.
#
#   scripts/activate_model.sh [--dry-run] <model-dir> <v1|v2>
#
#   activate:  scripts/activate_model.sh ~/models/turnike-9b-gate8-r2-fp8 v2   (deployed 2026-10-21)
#   rollback:  scripts/activate_model.sh ~/models/turnike-9b-gate5-fp8 v2
#   rollback:  scripts/activate_model.sh ~/models/turnike-9b-gate1-fp8 v1
#
# Steps (each printed first; --dry-run prints them and changes nothing):
#   1. check the model dir (config.json with a torchao quantization_config, model.safetensors, tokenizer files);
#   2. set `evidence_format:` in this checkout's turnike-policy.yml (idempotent) and run policy-lint --strict;
#   3. stop ONLY the model server (scripts/serve_local.sh stop server; the tunnel and its URL stay up);
#   4. start it with TURNIKE_MODEL_PATH=<model-dir> TURNIKE_MODEL_NAME=<dir name>;
#   5. check that /healthz reports <dir name>.
# The live gate reads turnike-policy.yml from the MR's target branch: the policy change only takes effect once it
# is committed and merged to main. A later plain `serve_local.sh start` uses its default model dir again.
# Run it from the checkout whose .turnike/ holds the running server's pid file (the main checkout),
# so that step 3 stops that server.
# No secret is read or printed here (serve_local.sh reads the key files itself).
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PY="${TURNIKE_PYTHON:-python3}"
PORT="${TURNIKE_PORT:-8000}"
POLICY="$ROOT/turnike-policy.yml"
DRY=0
[ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
[ $# -eq 2 ] || { echo "usage: $0 [--dry-run] <model-dir> <v1|v2>" >&2; exit 2; }
case "$2" in v1|v2) FMT=$2 ;; *) echo "evidence_format must be v1 or v2, got: $2" >&2; exit 2 ;; esac
[ -d "$1" ] || { echo "model dir not found: $1" >&2; exit 2; }
DIR=$(CDPATH= cd -- "$1" && pwd)
NAME=$(basename "$DIR")

step() { echo "==> $*"; }
run() { echo "    \$ $*"; [ "$DRY" = 1 ] || "$@"; }

step "1/5 check model dir $DIR"
for f in config.json model.safetensors tokenizer.json tokenizer_config.json chat_template.jinja; do
  [ -s "$DIR/$f" ] || { echo "missing or empty: $DIR/$f" >&2; exit 1; }
done
"$PY" - "$DIR/config.json" <<'PYEOF' || exit 1
import json, sys
q = json.load(open(sys.argv[1])).get("quantization_config") or {}
if q.get("quant_method") != "torchao":
    sys.exit(f"config.json has no torchao quantization_config (got {q.get('quant_method')!r})")
print("    quantization_config: torchao", q.get("quant_type", {}).get("default", {}).get("_type", "?"))
PYEOF

step "2/5 evidence_format: $FMT in $POLICY"
# value of the top-level key (quotes allowed); empty when the key is absent
fmt_of() { sed -n "s/^evidence_format:[[:space:]]*[\"']\{0,1\}\([a-z0-9]*\).*/\1/p" "$1"; }
CUR=$(fmt_of "$POLICY")
[ "$(grep -c '^evidence_format:' "$POLICY")" -le 1 ] || { echo "more than one evidence_format key in $POLICY" >&2; exit 1; }
grep -q '^autonomy:' "$POLICY" || [ -n "$CUR" ] || { echo "no autonomy: line to insert after in $POLICY" >&2; exit 1; }
LINT="$POLICY"
if [ "$CUR" = "$FMT" ] || { [ -z "$CUR" ] && [ "$FMT" = v1 ]; }; then
  echo "    already ${CUR:-v1 (key absent, default)}"
else
  if [ -n "$CUR" ]; then EXPR="s/^evidence_format:.*/evidence_format: $FMT/"; else EXPR="s/^autonomy:.*/&\nevidence_format: $FMT/"; fi
  echo "    \$ sed -i '$EXPR' $POLICY"
  if [ "$DRY" = 1 ]; then
    LINT=$(mktemp); trap 'rm -f "$LINT"' EXIT
    sed "$EXPR" "$POLICY" > "$LINT"
  else
    sed -i "$EXPR" "$POLICY"
  fi
  [ "$(fmt_of "$LINT")" = "$FMT" ] || { echo "evidence_format edit did not take effect" >&2; exit 1; }
fi
echo "    \$ $PY -m gate policy-lint --strict --policy $POLICY   (read-only; in --dry-run on an edited temp copy)"
(cd "$ROOT" && "$PY" -m gate policy-lint --strict --policy "$LINT" > /dev/null) || { echo "policy-lint failed" >&2; exit 1; }
echo "    policy-lint --strict ok"
echo "    reminder: commit turnike-policy.yml and merge to main for the gate to use it"

step "3/5 stop the model server only (tunnel stays up)"
run "$ROOT/scripts/serve_local.sh" stop server

if [ "$DRY" = 0 ] && curl -fs "http://127.0.0.1:$PORT/healthz" > /dev/null 2>&1; then
  echo "port $PORT still answers after stop: old server alive, or not run from the server's checkout ($ROOT)" >&2; exit 1
fi

step "4/5 start the server on $NAME"
echo "    \$ TURNIKE_MODEL_PATH=$DIR TURNIKE_MODEL_NAME=$NAME $ROOT/scripts/serve_local.sh start"
[ "$DRY" = 1 ] || TURNIKE_MODEL_PATH="$DIR" TURNIKE_MODEL_NAME="$NAME" "$ROOT/scripts/serve_local.sh" start

step "5/5 /healthz reports $NAME"
echo "    \$ curl -fsS http://127.0.0.1:$PORT/healthz"
if [ "$DRY" = 0 ]; then
  H=$(curl -fsS "http://127.0.0.1:$PORT/healthz")
  echo "    $H"
  echo "$H" | grep -q "\"model\":\"$NAME\"" || { echo "healthz does not report $NAME" >&2; exit 1; }
fi
echo "done$( [ "$DRY" = 1 ] && echo ' (dry run, nothing changed)')."
