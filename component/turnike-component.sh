#!/bin/sh
# Turnike CI/CD component runner: turnike-component.sh entry|exit|verify|approve|approve-entry (templates/turnike.yml).
#
# The component's counterpart of ci/turnike-gate.sh, for projects other than the Turnike project. It runs
# the same gate entry points with the same flags and writes the same files (decisions/, turnike/), so the
# Duo flow, the verify stage and scripts/collect_decisions.py read its records unchanged. Differences:
# - Gate code comes from TURNIKE_HOME: the Turnike CLI image (component/Dockerfile) or, with
#   gate_source: git, the Turnike repository fetched at the component's commit. Never from the MR or its
#   target branch. Python runs with -I, so the checkout (the working directory) is not on sys.path.
# - The policy is read from the MR's target branch at TURNIKE_POLICY_PATH (input `policy`), fetched by full
#   ref name into a fresh repository. When that fails or the branch has no policy there, the gate fails closed.
# - The API key and the GitLab token are read from the CI variables NAMED by TURNIKE_API_KEY_VARIABLE and
#   TURNIKE_GITLAB_TOKEN_VARIABLE (inputs api_key_variable / gitlab_token_variable). Values are never printed.
# - decisions/ and turnike/ are emptied first, so the job artifacts hold only what this run wrote, and a
#   symlinked proposal file is dropped. Not in approve: there they hold the turnike-exit artifacts it needs.
# Exit codes are the gate CLI's: 0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable; approve: 0 approved, 1 refused.
set -u
STAGE="${1:-entry}"
case "$STAGE" in
  entry|exit|verify|approve|approve-entry) ;;
  *) echo "turnike: unknown stage '$STAGE' (entry|exit|verify|approve|approve-entry)"; exit 30 ;;
esac
IID="${CI_MERGE_REQUEST_IID:?merge request pipelines only}"
TARGET="${CI_MERGE_REQUEST_TARGET_BRANCH_NAME:?merge request pipelines only}"
NAME="decisions/${STAGE}-${IID}-${CI_PIPELINE_ID}"
CODE="${TURNIKE_HOME:-/opt/turnike}"
POLICY_PATH="${TURNIKE_POLICY_PATH:-turnike-policy.yml}"
POLICY=turnike/policy.target.yml
UNREACHABLE=https://turnike-endpoint-not-configured.invalid

if [ ! -f "$CODE/gate/cli.py" ]; then
  echo "turnike: no gate code in $CODE (TURNIKE_HOME) -> unavailable"
  exit 30
fi
echo "turnike: gate code from $CODE (revision ${TURNIKE_GATE_REVISION:-unknown})"
if [ "$STAGE" = "approve" ] || [ "$STAGE" = "approve-entry" ]; then
  # The gate job's artifacts (`needs:`) are in decisions/ and turnike/. A symlinked directory is the MR's.
  if [ -L decisions ] || [ -L turnike ]; then
    echo "turnike: decisions/ or turnike/ is a symlink -> approval refused"
    exit 1
  fi
else
  rm -rf decisions turnike
fi
mkdir -p decisions turnike

# The value of the CI variable called $1 (printenv, no eval); empty when unset or not a variable name.
secret_from() {
  case "$1" in
    "" | [0-9]* | *[!A-Za-z0-9_]*) echo "turnike: '$1' is not a CI variable name -> treated as unset" >&2; return 0 ;;
  esac
  printenv "$1" || true
}
TURNIKE_API_KEY="$(secret_from "${TURNIKE_API_KEY_VARIABLE:-TURNIKE_API_KEY}")"
TURNIKE_GITLAB_TOKEN="$(secret_from "${TURNIKE_GITLAB_TOKEN_VARIABLE:-TURNIKE_GITLAB_TOKEN}")"
export TURNIKE_API_KEY TURNIKE_GITLAB_TOKEN
[ -n "$TURNIKE_API_KEY" ] || echo "turnike: CI variable ${TURNIKE_API_KEY_VARIABLE:-TURNIKE_API_KEY} is empty or unset (API key)"
[ -n "$TURNIKE_GITLAB_TOKEN" ] || echo "turnike: CI variable ${TURNIKE_GITLAB_TOKEN_VARIABLE:-TURNIKE_GITLAB_TOKEN} is empty or unset -> CI_JOB_TOKEN only, no receipt"

# Input `endpoint`: a URL or a CI variable reference. A reference to an unset variable may arrive unexpanded.
ENDPOINT="${TURNIKE_COMPONENT_ENDPOINT:-}"
case "$ENDPOINT" in '$'*) ENDPOINT="" ;; esac
# Only the inputs choose the token, the server and the GitLab host: the gate's own fallbacks (gate/gitlab_api.py,
# gate/verify_cli.py) would otherwise pick up project variables with these names.
unset GITLAB_TOKEN GITLAB_OAUTH_TOKEN GITLAB_BASE_URL DUO_WORKFLOW_GIT_HTTP_BASE_URL TURNIKE_ENDPOINT

# run_gate MODULE ARGS...: MODULE.main() from the trusted gate code, isolated from the checkout.
run_gate() {
  python -I -c 'import importlib, sys; sys.path.insert(0, sys.argv.pop(1)); sys.exit(importlib.import_module(sys.argv.pop(1)).main())' \
    "$CODE" "$@"
}

# Policy from the target branch only, fetched into a fresh repository: not through the checkout's .git, whose
# config and hooks a job running MR code on the same runner may have changed, and by full ref name, so a tag
# named like the branch cannot stand in for it. Nothing is read unless that fetch succeeded.
rm -f "$POLICY"
POLICY_GIT="$(mktemp -d)"
if git init -q "$POLICY_GIT" \
  && git -C "$POLICY_GIT" fetch --quiet --depth=1 "${CI_REPOSITORY_URL:-}" "refs/heads/$TARGET"; then
  REV="$(git -C "$POLICY_GIT" rev-parse FETCH_HEAD)"
  if git -C "$POLICY_GIT" show "$REV:$POLICY_PATH" > "$POLICY" 2>/dev/null; then
    echo "turnike: policy $POLICY_PATH from $TARGET ($(echo "$REV" | cut -c1-8))"
  else
    rm -f "$POLICY"
    echo "turnike: no $POLICY_PATH on $TARGET -> the gate will fail closed"
  fi
else
  echo "turnike: cannot fetch target branch $TARGET -> the gate will fail closed"
fi
rm -rf "$POLICY_GIT"

if [ "$STAGE" = "approve" ] || [ "$STAGE" = "approve-entry" ]; then
  # Manual job (docs/APPROVE_LOOP_SPEC.md): a person approves this pipeline's turnike-exit ESCALATE (approve) or
  # its turnike-entry ESCALATE (approve-entry, 2026-10-19). GITLAB_USER_LOGIN/ID name whoever pressed play; the
  # gate job's artifacts come from `needs:`. Exit 0 = approval recorded, 1 = refused (receipt says why). Without
  # the GitLab token the access level cannot be read, so the approval is refused and nothing is posted.
  HELD=exit; PLAN="--proposal turnike/exit-proposal.json"
  if [ "$STAGE" = "approve-entry" ]; then HELD=entry; PLAN=""; fi
  POST=""; [ -n "$TURNIKE_GITLAB_TOKEN" ] || POST="--no-post"
  # shellcheck disable=SC2086
  run_gate gate.approve_cli \
    --stage "$HELD" --record "decisions/${HELD}-${IID}-${CI_PIPELINE_ID}.json" $PLAN \
    --policy "$POLICY" --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" \
    --job-id "$CI_JOB_ID" --commit "${CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:-$CI_COMMIT_SHA}" \
    --approver "${GITLAB_USER_LOGIN:-}" --approver-id "${GITLAB_USER_ID:-}" --environment "${CI_ENVIRONMENT_NAME:-}" \
    --out "${NAME}.json" --receipt turnike/approve-receipt.md $POST
  RC=$?
  [ -f turnike/approve-receipt.md ] && cat turnike/approve-receipt.md
  echo "turnike: ${STAGE} exit=${RC} (0 approved, 1 refused)"
  exit "$RC"
fi

if [ "$STAGE" = "verify" ]; then
  # Post-execution stage (docs/VERIFY_STAGE.md): diff, plan (the turnike-exit job's gated proposal) and this pipeline.
  run_gate gate.cli \
    verify --mr "$IID" --commit "${CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:-$CI_COMMIT_SHA}" --plan auto --project "$CI_PROJECT_ID" \
    --pipeline "$CI_PIPELINE_ID" --job-id "$CI_JOB_ID" --source-branch "${CI_MERGE_REQUEST_SOURCE_BRANCH_NAME:-}" \
    --policy "$POLICY" --out "${NAME}.json" --note turnike/verify-note.md \
    --context-out turnike/verify.context.json --bundle-out turnike/verify.bundle.json --endpoint "$ENDPOINT"
  RC=$?
  mkdir -p turnike/contexts
  [ -f turnike/verify.context.json ] && cp turnike/verify.context.json "turnike/contexts/$(basename "$NAME").json"
  echo "turnike: verify decision exit=${RC} (0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable)"
  [ -f turnike/verify-note.md ] && cat turnike/verify-note.md
  if [ -f "${NAME}.json" ] && [ -n "$TURNIKE_GITLAB_TOKEN" ]; then
    run_gate gate.ci_receipt "${NAME}.json" --context turnike/verify.context.json --policy "$POLICY" \
      --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" --out turnike/verify-receipt.md \
      || echo "turnike: receipt step failed (decision unchanged)"
    # verify.on_block (target policy): report = nothing more; revert = revert the executor commit (guarded).
    run_gate gate.verify_revert "${NAME}.json" --policy "$POLICY" --project "$CI_PROJECT_ID" --mr "$IID" \
      || echo "turnike: verify revert step failed (decision unchanged)"
  fi
  exit "$RC"
fi

set -- --project "$CI_PROJECT_ID" --mr "$IID" --stage "$STAGE" \
  --pipeline "$CI_PIPELINE_ID" --in-pipeline --job-id "$CI_JOB_ID" --artifacts-dir . \
  --policy "$POLICY" --out "turnike/${STAGE}.context.json" \
  --provenance-out "${NAME}.provenance.json" --record-out "turnike/${STAGE}.recording.json"
PROPOSAL="${TURNIKE_PROPOSAL_PATH:-turnike-flow/proposal.json}"
if [ "$STAGE" = "exit" ]; then
  # A symlinked proposal (to /proc/self/environ, say) would be copied into the artifacts: drop it, fail closed.
  if [ -L "$PROPOSAL" ]; then
    echo "turnike: $PROPOSAL is a symlink -> ignored, the gate will fail closed"
    rm -f "$PROPOSAL"
  fi
  set -- "$@" --proposal "$PROPOSAL"
  # The flow checks that this record gated exactly the proposal it pushed.
  [ -f "$PROPOSAL" ] && cp "$PROPOSAL" turnike/exit-proposal.json
fi
run_gate gate.gitlab_context "$@" || echo "turnike: context unavailable -> fail closed"

[ -n "$ENDPOINT" ] || ENDPOINT="$UNREACHABLE"
# A server scaled to zero (e.g. Modal or a cold GPU container) answers its first request after a cold start of a few minutes, while
# the gate client's own budget is 3 x 15 s: poll GET /health for up to TURNIKE_WARMUP_SECONDS (default 600)
# first. A server that never answers still fails closed below.
case "$ENDPOINT" in *.invalid) ;; *)
python -I - "$ENDPOINT" "${TURNIKE_WARMUP_SECONDS:-600}" <<'PY' || true
import os, sys, time, httpx
url, budget = sys.argv[1].rstrip("/") + "/health", float(sys.argv[2])
# Send both X-Turnike-Key and x-api-key so authenticated proxies and the server both accept the probe.
key = os.environ.get("TURNIKE_API_KEY", "")
headers = {"X-Turnike-Key": key, "x-api-key": key} if key else {}
start = time.monotonic()
while True:
    try:
        r = httpx.get(url, timeout=60.0, headers=headers)
        if r.status_code == 200:
            print("turnike: server ready after %.0f s (%s)" % (time.monotonic() - start, (r.json() or {}).get("model", "?")))
            break
        status = "HTTP %s" % r.status_code
    except (httpx.HTTPError, ValueError) as exc:
        status = type(exc).__name__
    if time.monotonic() - start > budget:
        print("turnike: server not ready after %.0f s (%s) -> the gate fails closed" % (budget, status))
        break
    time.sleep(10)
PY
;; esac
run_gate gate.cli \
  decide --context "turnike/${STAGE}.context.json" --policy "$POLICY" \
  --stage "$STAGE" --endpoint "$ENDPOINT" --out "${NAME}.json" --note "turnike/${STAGE}-note.md" \
  --provenance "${NAME}.provenance.json"
RC=$?
# GateContext next to the record name, for scripts/build_pages.py --provenance turnike/contexts
mkdir -p turnike/contexts
[ -f "turnike/${STAGE}.context.json" ] && cp "turnike/${STAGE}.context.json" "turnike/contexts/$(basename "$NAME").json"
echo "turnike: ${STAGE} decision exit=${RC} (0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable)"
[ -f "${NAME}.json" ] && python -I -c 'import json, sys
r = json.load(open(sys.argv[1]))
s, g = r.get("scan") or {}, r.get("grounding") or {}
print("turnike: scanned %s window(s), %s needed%s" % (s.get("window_count", 1), s.get("windows_needed", 1),
      "; scan budget exceeded -> ESCALATE" if s.get("budget_exceeded") else ""))
if g: print("turnike: grounding %s, %s ground(s), %s extra score(s)%s" % (g.get("status"), len(r.get("grounds") or []),
      g.get("scores", 0), (" (" + g["reason"] + ")") if g.get("reason") else ""))' "${NAME}.json" || true
[ -f "turnike/${STAGE}-note.md" ] && cat "turnike/${STAGE}-note.md"
# Turnike Receipt on the MR (guarded; posting never changes the exit code). The flow's own bookkeeping
# commits ("turnike: ...") get no second entry receipt.
POST_RECEIPT=yes
case "${CI_COMMIT_TITLE:-}" in "turnike:"*) [ "$STAGE" = "entry" ] && POST_RECEIPT=no ;; esac
if [ -f "${NAME}.json" ] && [ -n "$TURNIKE_GITLAB_TOKEN" ] && [ "$POST_RECEIPT" = yes ]; then
  run_gate gate.ci_receipt "${NAME}.json" --context "turnike/${STAGE}.context.json" --policy "$POLICY" \
    --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" --out "turnike/${STAGE}-receipt.md" \
    || echo "turnike: receipt step failed (decision unchanged)"
fi
exit "$RC"
