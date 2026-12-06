#!/bin/sh
# Run the Turnike model server on this machine (GPU) and, optionally, a Cloudflare quick tunnel.
#
#   scripts/serve_local.sh start     # server on 127.0.0.1:${TURNIKE_PORT:-8000}
#   scripts/serve_local.sh tunnel    # cloudflared quick tunnel -> prints the https URL
#   scripts/serve_local.sh status | stop
#   scripts/serve_local.sh stop server   # only the model server; the tunnel (and its URL) stays up
#
# No secret lives here: the API key is read from $TURNIKE_API_KEY_FILE
# (default ~/.config/turnike_api_key, chmod 600). An optional second key (eval / grounding batches with
# their own rate budgets, server/http_guard.py) is read from $TURNIKE_API_KEY_EVAL_FILE
# (default ~/.config/turnike_api_key_eval) when that file exists and is not empty.
# The pointer experiment stays off unless TURNIKE_EXPERIMENTAL_POINTER=true is set explicitly.
# Logs and pid files go to .turnike/ (gitignored).
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
RUN="$ROOT/.turnike"
PY="${TURNIKE_PYTHON:-python3}"
PORT="${TURNIKE_PORT:-8000}"
KEY_FILE="${TURNIKE_API_KEY_FILE:-$HOME/.config/turnike_api_key}"
EVAL_KEY_FILE="${TURNIKE_API_KEY_EVAL_FILE:-$HOME/.config/turnike_api_key_eval}"
# Optional guest key (docs/API_GUEST.md): its own rate budget, revoked by deleting the file.
GUEST_KEY_FILE="${TURNIKE_API_KEY_GUEST_FILE:-$HOME/.config/turnike_api_key_guest}"
CLOUDFLARED="${CLOUDFLARED:-cloudflared}"
mkdir -p "$RUN"

alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

start() {
  if alive "$RUN/server.pid"; then echo "server already running (pid $(cat "$RUN/server.pid"))"; return; fi
  [ -s "$KEY_FILE" ] || { echo "missing API key file $KEY_FILE" >&2; exit 1; }
  cd "$ROOT"
  extra_keys=""
  [ -s "$EVAL_KEY_FILE" ] && extra_keys=$(cat "$EVAL_KEY_FILE")
  [ -s "$GUEST_KEY_FILE" ] && extra_keys="${extra_keys:+$extra_keys,}$(cat "$GUEST_KEY_FILE")"
  TURNIKE_API_KEY=$(cat "$KEY_FILE") \
  TURNIKE_API_KEYS="$extra_keys" \
  TURNIKE_EXPERIMENTAL_POINTER="${TURNIKE_EXPERIMENTAL_POINTER:-false}" \
  TURNIKE_MODEL_PATH="${TURNIKE_MODEL_PATH:-$HOME/models/turnike-9b-gate8-r2-fp8}" \
  TURNIKE_FP8="${TURNIKE_FP8:-true}" \
  TURNIKE_PERMUTATION_AVG="${TURNIKE_PERMUTATION_AVG:-false}" \
  setsid nohup "$PY" -m uvicorn server.app:create_app --factory --host 127.0.0.1 --port "$PORT" \
    >> "$RUN/server.log" 2>&1 &
  echo $! > "$RUN/server.pid"
  echo "server starting (pid $!), log: $RUN/server.log"
  i=0
  until curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; do
    i=$((i + 1)); [ "$i" -gt 120 ] && { echo "server not healthy after 120 s" >&2; exit 1; }
    alive "$RUN/server.pid" || { echo "server exited, see $RUN/server.log" >&2; exit 1; }
    sleep 1
  done
  curl -fsS "http://127.0.0.1:$PORT/healthz"; echo
}

tunnel() {
  if alive "$RUN/tunnel.pid"; then echo "tunnel already running (pid $(cat "$RUN/tunnel.pid"))"; else
    : > "$RUN/tunnel.log"
    setsid nohup "$CLOUDFLARED" tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" >> "$RUN/tunnel.log" 2>&1 &
    echo $! > "$RUN/tunnel.pid"
  fi
  i=0 url=""
  while [ -z "$url" ] && [ "$i" -lt 60 ]; do
    url=$(LC_ALL=C grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$RUN/tunnel.log" | head -1 || true)
    [ -n "$url" ] || sleep 1
    i=$((i + 1))
  done
  [ -n "$url" ] || { echo "no tunnel URL yet, see $RUN/tunnel.log" >&2; exit 1; }
  echo "$url" > "$RUN/tunnel.url"
  echo "$url"
}

stop() {
  for name in ${1:-tunnel server}; do
    case "$name" in tunnel|server) ;; *) echo "stop: unknown process $name" >&2; exit 2 ;; esac
    if alive "$RUN/$name.pid"; then
      kill "$(cat "$RUN/$name.pid")"
      # wait for the exit: an old server shutting down still answers /healthz and would fool `start`
      i=0; while alive "$RUN/$name.pid" && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
      echo "stopped $name"
    fi
    rm -f "$RUN/$name.pid"
  done
}

status() {
  for name in server tunnel; do
    if alive "$RUN/$name.pid"; then echo "$name: running (pid $(cat "$RUN/$name.pid"))"; else echo "$name: stopped"; fi
  done
  [ -f "$RUN/tunnel.url" ] && echo "tunnel url: $(cat "$RUN/tunnel.url")"
  curl -fsS "http://127.0.0.1:$PORT/healthz" 2>/dev/null && echo || true
}

case "${1:-}" in
  start) start ;;
  tunnel) tunnel ;;
  stop) stop "${2:-}" ;;
  status) status ;;
  *) echo "usage: $0 start|tunnel|status|stop [server|tunnel]" >&2; exit 2 ;;
esac
