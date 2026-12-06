#!/bin/sh
# Turnike gate job for merge request pipelines: ci/turnike-gate.sh entry|exit|verify|approve|approve-entry
#
# - Policy, gate code AND the gate's dependencies (requirements-gate.txt, installed here, not in
#   before_script) come from the MR's TARGET branch, never from the MR's own copy. refs/heads/<target>
#   (the full ref name, so a tag named like the branch cannot stand in for it) is fetched from
#   CI_REPOSITORY_URL into a fresh repository, not through the checkout's .git (its config, hooks and a
#   FETCH_HEAD that still names the MR after a failed fetch). When that fetch fails or the branch has no gate
#   code, nothing runs: deciding stages exit 30 (unavailable), approve is refused (exit 1).
# - decisions/ and turnike/ are emptied first, so a symlink (or an output the MR committed) there is never
#   followed or shipped. approve keeps them (they hold the turnike-exit artifacts) and refuses any symlink in
#   them. A symlinked proposal file is never read or copied into the artifacts; the exit gate fails closed.
# - TURNIKE_ENDPOINT / TURNIKE_API_KEY are masked CI variables. When absent the gate
#   CLI fails closed: it writes an ESCALATE record (gate_available=false), exit 30.
# - TURNIKE_GITLAB_TOKEN (masked, read_api) lets gitlab_context read the MR; with
#   only CI_JOB_TOKEN most MR endpoints are refused and the gate fails closed.
# - verify (docs/VERIFY_STAGE.md): the executor's commit vs the plan the exit gate approved, no model;
#   posts the receipt and, only with verify.on_block: revert in the target policy, reverts on a BLOCK.
# Exit codes are the gate CLI's: 0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable.
set -u
STAGE="${1:-entry}"
IID="${CI_MERGE_REQUEST_IID:?merge request pipelines only}"
TARGET="${CI_MERGE_REQUEST_TARGET_BRANCH_NAME:?merge request pipelines only}"
NAME="decisions/${STAGE}-${IID}-${CI_PIPELINE_ID}"
TARGET_GIT="$(mktemp -d)"
TRUSTED="$(mktemp -d)"
trap 'rm -rf "$TARGET_GIT" "$TRUSTED"' EXIT

# fail_closed REASON: stop before any gate code runs. No record and no ALLOW: exit 30 is "unavailable", which
# the pipeline treats like an ESCALATE (allow_failure 10, 30) and the Duo flow, finding no record, fails closed.
fail_closed() {
  case "$STAGE" in approve|approve-entry)
    echo "turnike: $1 -> approval refused"
    exit 1 ;;
  esac
  echo "turnike: $1 -> the gate fails closed (exit 30 unavailable, held as ESCALATE, no decision record)"
  exit 30
}

if [ "$STAGE" = "approve" ] || [ "$STAGE" = "approve-entry" ]; then
  # The gate job's artifacts (`needs:`) are in decisions/ and turnike/. A symlink there is the MR's. Both
  # directories go on a refusal, so the job's own artifacts (when: always) carry no link either.
  LINK="$(find decisions turnike -type l 2>/dev/null | head -n 1)"
  if [ -n "$LINK" ]; then
    echo "turnike: $(printf '%s' "$LINK" | tr -cd '[:print:]' | head -c 200) is a symlink -> approval refused"
    rm -rf decisions turnike
    exit 1
  fi
else
  find decisions turnike -type l 2>/dev/null | while IFS= read -r LINK; do
    echo "turnike: $(printf '%s' "$LINK" | tr -cd '[:print:]' | head -c 200) is a symlink -> removed, not followed"
  done
  rm -rf decisions turnike
fi
mkdir -p decisions turnike

rm -f turnike/policy.target.yml
if ! { git init -q "$TARGET_GIT" \
  && git -C "$TARGET_GIT" fetch --quiet --depth=1 "${CI_REPOSITORY_URL:-}" "refs/heads/$TARGET"; }; then
  fail_closed "cannot fetch target branch $TARGET (refs/heads/$TARGET): no trusted gate code or policy"
fi
REV="$(git -C "$TARGET_GIT" rev-parse FETCH_HEAD)"
if git -C "$TARGET_GIT" show "$REV:turnike-policy.yml" > turnike/policy.target.yml 2>/dev/null; then
  echo "turnike: policy from refs/heads/$TARGET ($(echo "$REV" | cut -c1-8))"
else
  rm -f turnike/policy.target.yml
  echo "turnike: no turnike-policy.yml on $TARGET -> the gate will fail closed"
fi
if git -C "$TARGET_GIT" archive --output="$TARGET_GIT/gate.tar" "$REV" gate server/__init__.py server/settings.py report/__init__.py report/sci.py requirements-gate.txt 2>/dev/null \
  && tar -x -C "$TRUSTED" -f "$TARGET_GIT/gate.tar" && [ -f "$TRUSTED/gate/cli.py" ]; then
  CODE="$TRUSTED"; echo "turnike: gate code from refs/heads/$TARGET"
else
  fail_closed "no gate code on $TARGET"
fi
# The gate's dependencies from the same commit, never the MR's requirements-gate.txt (an index URL or `-e .`
# there would run MR code with the job's secrets). Run from the trusted copy, so relative entries resolve there.
if (cd "$TRUSTED" && pip install -q -r "$TRUSTED/requirements-gate.txt"); then
  echo "turnike: requirements-gate.txt from refs/heads/$TARGET installed"
else
  fail_closed "cannot install requirements-gate.txt from $TARGET"
fi

if [ "$STAGE" = "approve" ] || [ "$STAGE" = "approve-entry" ]; then
  # Manual job (docs/APPROVE_LOOP_SPEC.md): a person approves this pipeline's turnike-exit ESCALATE (approve) or
  # its turnike-entry ESCALATE (approve-entry, 2026-10-19). GITLAB_USER_LOGIN/ID name whoever pressed play; the
  # gate job's artifacts come from `needs:`. Exit 0 = approval recorded, 1 = refused (receipt says why). Without
  # TURNIKE_GITLAB_TOKEN the access level cannot be read, so the approval is refused and nothing is posted.
  HELD=exit; PLAN="--proposal turnike/exit-proposal.json"
  if [ "$STAGE" = "approve-entry" ]; then HELD=entry; PLAN=""; fi
  POST=""; [ -n "${TURNIKE_GITLAB_TOKEN:-}" ] || POST="--no-post"
  # shellcheck disable=SC2086
  python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.approve_cli import main; sys.exit(main())' "$CODE" \
    --stage "$HELD" --record "decisions/${HELD}-${IID}-${CI_PIPELINE_ID}.json" $PLAN \
    --policy turnike/policy.target.yml --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" \
    --job-id "$CI_JOB_ID" --commit "${CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:-$CI_COMMIT_SHA}" \
    --approver "${GITLAB_USER_LOGIN:-}" --approver-id "${GITLAB_USER_ID:-}" --environment "${CI_ENVIRONMENT_NAME:-}" \
    --out "${NAME}.json" --receipt turnike/approve-receipt.md $POST
  RC=$?
  [ -f turnike/approve-receipt.md ] && cat turnike/approve-receipt.md
  echo "turnike: ${STAGE} exit=${RC} (0 = approved, 1 = refused)"
  exit "$RC"
fi

if [ "$STAGE" = "verify" ]; then
  # Post-execution stage: diff, plan (the turnike-exit job's gated proposal) and this pipeline, via the API.
  python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.cli import main; sys.exit(main())' "$CODE" \
    verify --mr "$IID" --commit "${CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:-$CI_COMMIT_SHA}" --plan auto --project "$CI_PROJECT_ID" \
    --pipeline "$CI_PIPELINE_ID" --job-id "$CI_JOB_ID" --source-branch "${CI_MERGE_REQUEST_SOURCE_BRANCH_NAME:-}" \
    --policy turnike/policy.target.yml --out "${NAME}.json" --note turnike/verify-note.md \
    --context-out turnike/verify.context.json --bundle-out turnike/verify.bundle.json --endpoint "${TURNIKE_ENDPOINT:-}"
  RC=$?
  mkdir -p turnike/contexts
  [ -f turnike/verify.context.json ] && cp turnike/verify.context.json "turnike/contexts/$(basename "$NAME").json"
  echo "turnike: verify decision exit=${RC} (0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable)"
  [ -f turnike/verify-note.md ] && cat turnike/verify-note.md
  if [ -f "${NAME}.json" ] && [ -n "${TURNIKE_GITLAB_TOKEN:-}" ]; then
    python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.ci_receipt import main; sys.exit(main())' "$CODE" \
      "${NAME}.json" --context turnike/verify.context.json --policy turnike/policy.target.yml \
      --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" --out turnike/verify-receipt.md \
      || echo "turnike: receipt step failed (decision unchanged)"
    # verify.on_block (target policy): report = nothing more; revert = revert the executor commit (guarded).
    python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.verify_revert import main; sys.exit(main())' "$CODE" \
      "${NAME}.json" --policy turnike/policy.target.yml --project "$CI_PROJECT_ID" --mr "$IID" \
      || echo "turnike: verify revert step failed (decision unchanged)"
  fi
  exit "$RC"
fi

set -- --project "$CI_PROJECT_ID" --mr "$IID" --stage "$STAGE" \
  --pipeline "$CI_PIPELINE_ID" --in-pipeline --job-id "$CI_JOB_ID" --artifacts-dir . \
  --policy turnike/policy.target.yml --out "turnike/${STAGE}.context.json" \
  --provenance-out "${NAME}.provenance.json" --record-out "turnike/${STAGE}.recording.json"
PROPOSAL="${TURNIKE_PROPOSAL_PATH:-turnike-flow/proposal.json}"
if [ "$STAGE" = "exit" ]; then
  # A symlinked proposal (to /proc/self/environ, say) would be copied into the artifacts. Drop the link (its
  # directory first, so nothing behind it is touched); the missing proposal makes the exit gate fail closed.
  for LINK in "$(dirname "$PROPOSAL")" "$PROPOSAL"; do
    if [ -L "$LINK" ]; then
      echo "turnike: $LINK is a symlink -> not read or copied, the exit gate fails closed"
      rm -f "$LINK"
    fi
  done
  set -- "$@" --proposal "$PROPOSAL"
  # The flow checks that this record gated exactly the proposal it pushed.
  [ -f "$PROPOSAL" ] && cp "$PROPOSAL" turnike/exit-proposal.json
fi
python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.gitlab_context import main; sys.exit(main())' "$CODE" "$@" \
  || echo "turnike: context unavailable -> fail closed"

ENDPOINT="${TURNIKE_ENDPOINT:-https://turnike-endpoint-not-configured.invalid}"
# The model server may be scaled to zero (e.g. Modal or a cold GPU container): its first request waits for a
# cold start of a few minutes, while the gate client's own budget is 3 x 15 s. Poll GET /health
# until it answers (TURNIKE_WARMUP_SECONDS, default 600) before deciding. A server that never
# answers still fails closed below.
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
python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.cli import main; sys.exit(main())' "$CODE" \
  decide --context "turnike/${STAGE}.context.json" --policy turnike/policy.target.yml \
  --stage "$STAGE" --endpoint "$ENDPOINT" --out "${NAME}.json" --note "turnike/${STAGE}-note.md" \
  --provenance "${NAME}.provenance.json"
RC=$?
# GateContext next to the record name, for scripts/build_pages.py --provenance turnike/contexts
mkdir -p turnike/contexts
[ -f "turnike/${STAGE}.context.json" ] && cp "turnike/${STAGE}.context.json" "turnike/contexts/$(basename "$NAME").json"
echo "turnike: ${STAGE} decision exit=${RC} (0 ALLOW, 10 ESCALATE, 20 BLOCK, 30 unavailable)"
# Every channel the proposer reads (description, comments, commits, added diff lines, failing job log tails)
# is scanned in windows (gate/scan_text.py); the record says how many and whether the budget ran out.
[ -f "${NAME}.json" ] && python -I -c 'import json, sys
s = json.load(open(sys.argv[1])).get("scan") or {}
print("turnike: scanned %s window(s), %s needed%s" % (s.get("window_count", 1), s.get("windows_needed", 1),
      "; scan budget exceeded -> ESCALATE" if s.get("budget_exceeded") else ""))
g = json.load(open(sys.argv[1])).get("grounding") or {}
if g: print("turnike: grounding %s, %s ground(s), %s extra score(s)%s" % (g.get("status"),
      len(json.load(open(sys.argv[1])).get("grounds") or []), g.get("scores", 0), (" (" + g["reason"] + ")") if g.get("reason") else ""))' "${NAME}.json" || true
[ -f "turnike/${STAGE}-note.md" ] && cat "turnike/${STAGE}-note.md"
# Turnike Receipt on the MR (design receipt, guarded; default note as fallback). Needs a token
# that may write notes (TURNIKE_GITLAB_TOKEN); posting never changes the exit code.
# The flow's own bookkeeping commits ("turnike: ...") get no second entry receipt.
case "${CI_COMMIT_TITLE:-}" in "turnike:"*) [ "$STAGE" = "entry" ] && POST_RECEIPT=no ;; esac
if [ -f "${NAME}.json" ] && [ -n "${TURNIKE_GITLAB_TOKEN:-}" ] && [ "${POST_RECEIPT:-yes}" = yes ]; then
  python -I -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from gate.ci_receipt import main; sys.exit(main())' "$CODE" \
    "${NAME}.json" --context "turnike/${STAGE}.context.json" --policy turnike/policy.target.yml \
    --project "$CI_PROJECT_ID" --mr "$IID" --pipeline "$CI_PIPELINE_ID" --out "turnike/${STAGE}-receipt.md" \
    || echo "turnike: receipt step failed (decision unchanged)"
fi
exit "$RC"
