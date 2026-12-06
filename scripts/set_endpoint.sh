#!/bin/sh
# Point every project that runs the gate at the model server's current URL.
#
#   scripts/set_endpoint.sh [--dry-run] <https-url | auto>
#
#   auto      read the tunnel URL from `scripts/serve_local.sh status` ("tunnel url: https://...")
#   --dry-run print what would change, send nothing
#
# Writes the CI/CD variable TURNIKE_ENDPOINT (plain, unprotected, scope *) on each project below with one PUT
# (POST when the variable does not exist yet). The GitLab token is read from ~/.config/gitlab_token and never printed.
# Run it after every `serve_local.sh tunnel` start (a quick tunnel gets a new address each time) or after deploying
# a new HTTPS endpoint (e.g. Modal or a reverse proxy); until the variable is updated every live decision fails closed.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TOKEN_FILE="${TURNIKE_GITLAB_TOKEN_FILE:-$HOME/.config/gitlab_token}"
API="https://gitlab.com/api/v4"
# project id  name
PROJECTS="87538697 showcase
87792822 finsight
87793194 inkscape-extensions
87812297 client-go
87943507 onboarding-test"
DRY=0
[ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
[ $# -eq 1 ] || { echo "usage: $0 [--dry-run] <https-url | auto>" >&2; exit 2; }
URL=$1
if [ "$URL" = auto ]; then
  URL=$("$ROOT/scripts/serve_local.sh" status | sed -n 's/^tunnel url: *//p' | head -1)
  [ -n "$URL" ] || { echo "no tunnel url in serve_local.sh status (start the tunnel first)" >&2; exit 1; }
fi
case "$URL" in https://*) ;; *) echo "not an https URL: $URL" >&2; exit 2 ;; esac
URL=${URL%/}
[ -s "$TOKEN_FILE" ] || { echo "missing token file $TOKEN_FILE" >&2; exit 1; }
TOKEN=$(cat "$TOKEN_FILE")
echo "endpoint: $URL"
if [ "$DRY" = 0 ]; then
  # Check /health first, then /healthz for older servers. Send the API key when present (for authenticated proxies).
  KEY_FILE="${TURNIKE_API_KEY_FILE:-$HOME/.config/turnike_api_key}"
  if [ -s "$KEY_FILE" ]; then
    KEY=$(cat "$KEY_FILE")
    H=$(curl -fsS --max-time 60 -H "X-Turnike-Key: $KEY" -H "x-api-key: $KEY" "$URL/health" 2>/dev/null) || \
      H=$(curl -fsS --max-time 20 -H "X-Turnike-Key: $KEY" -H "x-api-key: $KEY" "$URL/healthz" 2>/dev/null) || H=""
  else
    H=$(curl -fsS --max-time 60 "$URL/health" 2>/dev/null) || \
      H=$(curl -fsS --max-time 20 "$URL/healthz" 2>/dev/null) || H=""
  fi
  if [ -n "$H" ]; then
    echo "health: $H"
  else echo "health: no answer from $URL/health (server, tunnel or service down?); nothing written" >&2; exit 1; fi
fi
fail=0
echo "$PROJECTS" | while read -r id name; do
  [ -n "$id" ] || continue
  if [ "$DRY" = 1 ]; then echo "  would set TURNIKE_ENDPOINT on $id ($name)"; continue; fi
  code=$(curl -s -o /dev/null -w '%{http_code}' -X PUT -H "PRIVATE-TOKEN: $TOKEN" \
         --data-urlencode "value=$URL" "$API/projects/$id/variables/TURNIKE_ENDPOINT")
  if [ "$code" = 404 ]; then
    code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "PRIVATE-TOKEN: $TOKEN" \
           --data-urlencode "key=TURNIKE_ENDPOINT" --data-urlencode "value=$URL" "$API/projects/$id/variables")
  fi
  case "$code" in 200|201) echo "  ok   $id ($name)" ;; *) echo "  FAIL $id ($name): HTTP $code" ;; esac
done
echo "done. Check one: curl -s \$API/projects/87538697/variables/TURNIKE_ENDPOINT with your token."
