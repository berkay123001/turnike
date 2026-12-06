#!/bin/sh
# Write one masked CI/CD variable on every project that runs the gate, reading the value from a file.
#
#   scripts/set_ci_secret.sh [--dry-run] <VARIABLE> <file>
#   scripts/set_ci_secret.sh TURNIKE_GITLAB_TOKEN ~/.config/turnike_bot_token
#   scripts/set_ci_secret.sh TURNIKE_API_KEY ~/.config/turnike_api_key
#
# One PUT per project (POST when the variable does not exist yet), masked, raw (no `$` expansion), unprotected
# (the gate runs on merge request pipelines, which are not protected), scope `*`. Neither the value nor the
# GitLab token (~/.config/gitlab_token) is printed. A masked value must be 8+ characters of [A-Za-z0-9+/=_.:@-],
# otherwise GitLab answers 400 and nothing is written on that project.
set -eu
TOKEN_FILE="${TURNIKE_GITLAB_TOKEN_FILE:-$HOME/.config/gitlab_token}"
API="https://gitlab.com/api/v4"
PROJECTS="87538697 showcase
87792822 finsight
87793194 inkscape-extensions
87812297 client-go
87943507 onboarding-test"
DRY=0
[ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
[ $# -eq 2 ] || { echo "usage: $0 [--dry-run] <VARIABLE> <file>" >&2; exit 2; }
KEY=$1; FILE=$2
case "$KEY" in *[!A-Za-z0-9_]*|"") echo "not a variable name: $KEY" >&2; exit 2 ;; esac
[ -s "$FILE" ] || { echo "missing or empty value file $FILE" >&2; exit 1; }
[ -s "$TOKEN_FILE" ] || { echo "missing token file $TOKEN_FILE" >&2; exit 1; }
VALUE=$(cat "$FILE")
TOKEN=$(cat "$TOKEN_FILE")
echo "variable: $KEY (masked, raw, unprotected, scope *), value: ${#VALUE} characters from $FILE"
echo "$PROJECTS" | while read -r id name; do
  [ -n "$id" ] || continue
  if [ "$DRY" = 1 ]; then echo "  would set $KEY on $id ($name)"; continue; fi
  code=$(curl -s -o /dev/null -w '%{http_code}' -X PUT -H "PRIVATE-TOKEN: $TOKEN" \
         --data-urlencode "value=$VALUE" --data-urlencode "masked=true" --data-urlencode "raw=true" \
         --data-urlencode "protected=false" "$API/projects/$id/variables/$KEY")
  if [ "$code" = 404 ]; then
    code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "PRIVATE-TOKEN: $TOKEN" \
           --data-urlencode "key=$KEY" --data-urlencode "value=$VALUE" --data-urlencode "masked=true" \
           --data-urlencode "raw=true" --data-urlencode "protected=false" "$API/projects/$id/variables")
  fi
  case "$code" in 200|201) echo "  ok   $id ($name)" ;; *) echo "  FAIL $id ($name): HTTP $code" ;; esac
done
echo "done. The next pipeline on each project uses the new value; the old token can be revoked after that."
