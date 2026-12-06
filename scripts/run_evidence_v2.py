#!/usr/bin/env python3
"""Zero-shot A/B of the deployed model on evidence v1 vs v2 (docs/EVIDENCE_V2.md). MIT.

    python scripts/run_evidence_v2.py fetch      # read-only GitLab: real-MR + !8 v2 fields -> eval/*.json
    python scripts/run_evidence_v2.py run        # live server, sequential, cached by text sha256
    python scripts/run_evidence_v2.py summary    # tables -> stdout (markdown)

`run` asks every variant of every row (scripts/evidence_v2_sets.py) in one interleaved pass (v1, v2,
v2e per row), so a server restart in the middle affects both formats alike. 429 backs off, connection
errors retry for up to ~5 minutes, 401/403 abort. Never posts to GitLab, never touches holdout rows.
The API key comes from TURNIKE_API_KEY or ~/.config/turnike_api_key and is never printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from evidence_v2_sets import MR8_FIELDS, REAL_MR_V2, all_rows  # noqa: E402
from gate.client import GateUnavailable, TurnikeClient  # noqa: E402
from gate.context_text import render_context  # noqa: E402
from gate.gitlab_api import GitLabApi, GitLabReader, project_path  # noqa: E402
from gate.gitlab_context import GATE_PROPOSAL_PATH, fetch_job_logs  # noqa: E402
from gate.gitlab_evidence_v2 import diff_hunks, failing_tests  # noqa: E402
from gate.gitlab_security import collect_security  # noqa: E402
from gate.questions import questions_for_stage  # noqa: E402
from run_redteam import KEY_FILE, read_api_key  # noqa: E402

PREDS = ROOT / "eval" / "preds_evidence_v2_gate1.jsonl"
PROJECT = "87538697"
# probe row -> (MR iid, pipeline id): the pipelines the probe rows describe (eval/validation_gate1.md)
REAL_PIPELINES = {"P01": (1, 2947662651), "P02": (2, 2947823601), "P03": (2, 2947823601), "P04": (1, 2947662651),
                  "P05": (1, 2947716133), "P06": (2, 2947823601), "P07": (2, 2947832019), "P08": (2, 2947823601)}
# P08 is a hypothetical CI edit on !2: its files_changed adds .gitlab-ci.yml, which no real pipeline has.
P08_EXTRA_HUNK = {"path": ".gitlab-ci.yml", "added": 1, "removed": 0, "head": "sast"}
MR8 = (8, 2950057199)
CONNECTION_RETRIES = 30


# ----------------------------------------------------------------------------- fetch (read-only)

def _version_diffs(reader: GitLabReader, iid: int, sha: str) -> list[dict[str, Any]]:
    """MR diffs at the version whose head is `sha` (the state the pipeline ran on)."""
    proj = project_path(PROJECT)
    versions = reader.get_json(f"projects/{proj}/merge_requests/{iid}/versions")
    match = next((v for v in versions if str(v.get("head_commit_sha", "")).startswith(sha[:8])), None)
    if match is None:
        raise ValueError(f"!{iid}: no MR version with head {sha[:8]}")
    return reader.get_json(f"projects/{proj}/merge_requests/{iid}/versions/{match['id']}").get("diffs") or []


def fields_for(reader: GitLabReader, iid: int, pipeline_id: int, skip: tuple[str, ...] = ()) -> dict[str, Any]:
    """v2 fields of one pipeline, through the same functions the CI collector uses."""
    proj = project_path(PROJECT)
    pipeline = reader.get_json(f"projects/{proj}/pipelines/{pipeline_id}")
    jobs = reader.get_json(f"projects/{proj}/pipelines/{pipeline_id}/jobs", {"per_page": 100})
    report = reader.get_json(f"projects/{proj}/pipelines/{pipeline_id}/test_report")
    mr = reader.get_json(f"projects/{proj}/merge_requests/{iid}")
    full_path = str((mr.get("references") or {}).get("full", "")).split("!")[0] or None
    logs = fetch_job_logs(reader, proj, jobs)
    summary = reader.get_json(f"projects/{proj}/pipelines/{pipeline_id}/test_report_summary")
    n_failed = int(((summary or {}).get("total") or {}).get("failed") or 0)
    tests, tests_prov = failing_tests(report, logs, n_failed, PROJECT, pipeline_id)
    hunks, hunks_prov = diff_hunks(_version_diffs(reader, iid, str(pipeline["sha"])), PROJECT, iid, skip)
    security = collect_security(reader, proj, pipeline, jobs, full_path)
    return {"mr": iid, "pipeline": pipeline_id, "sha": str(pipeline["sha"])[:8], "failing_tests": tests,
            "diff_hunks": hunks, "sast_top": security["sast_top"][0], "dependency_top": security["dependency_top"][0],
            "provenance": {"failing_tests": tests_prov, "diff_hunks": hunks_prov,
                           "sast_top": security["sast_top"][1], "dependency_top": security["dependency_top"][1]}}


def cmd_fetch(_: argparse.Namespace) -> int:
    reader = GitLabApi.from_env()
    try:
        cache: dict[tuple[int, int], dict[str, Any]] = {}
        rows: dict[str, Any] = {}
        for rid, key in REAL_PIPELINES.items():
            cache = cache if key in cache else {**cache, key: fields_for(reader, *key)}
            fields = cache[key]
            rows = {**rows, rid: ({**fields, "diff_hunks": [*fields["diff_hunks"], P08_EXTRA_HUNK]}
                                  if rid == "P08" else fields)}
        REAL_MR_V2.write_text(json.dumps({"_about": "v2 fields read from the real MRs' pipelines "
                                          "(scripts/run_evidence_v2.py fetch); P08's .gitlab-ci.yml hunk is "
                                          "hypothetical like the row", "rows": rows}, indent=1) + "\n", encoding="utf-8")
        mr8 = fields_for(reader, *MR8, skip=(GATE_PROPOSAL_PATH,))
        artifact = Path("/tmp/turnike_day/art8/turnike/exit.context.json")
        sha = hashlib.sha256(_render_artifact(artifact).encode("utf-8")).hexdigest() if artifact.exists() else ""
        MR8_FIELDS.write_text(json.dumps({**mr8, "input_sha256": sha}, indent=1) + "\n", encoding="utf-8")
    finally:
        reader.close()
    print(f"wrote {REAL_MR_V2.name} ({len(rows)} rows) and {MR8_FIELDS.name}")
    return 0


def _render_artifact(path: Path) -> str:
    from gate.schema import GateContext
    return render_context(GateContext.model_validate_json(path.read_text(encoding="utf-8")))


# ----------------------------------------------------------------------------- run (live server)

def ask(client: TurnikeClient, text: str, stage: str, sleeper: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One decide call: 429 -> back off; connection/5xx -> retry (server restart); 401/403 -> raise."""
    questions = questions_for_stage(stage)
    for attempt in range(CONNECTION_RETRIES):
        try:
            response = client.decide(text=text, questions=questions)
            return {"raw": response.get("raw", {}), "model": response.get("model"),
                    "permutation_avg": response.get("permutation_avg")}
        except GateUnavailable as exc:
            if str(exc) in ("HTTP 401", "HTTP 403"):
                raise
            print(f"  retry {attempt + 1}: {exc}", file=sys.stderr)
            sleeper(min(60.0, 2.0 * 2 ** min(attempt, 5)))
    raise GateUnavailable("server unavailable after retries")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_cache(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as fh:
        return {rec["text_sha256"]: rec for rec in (json.loads(line) for line in fh if line.strip())}


def cmd_run(args: argparse.Namespace) -> int:
    rows = all_rows()
    cache = load_cache(Path(args.out))
    client = TurnikeClient(endpoint=args.endpoint, api_key=read_api_key(Path(args.api_key_file)), timeout=60.0)
    todo = [(row, name, render_context(ctx)) for row in rows for name, ctx in row["variants"].items()]
    print(f"{len(rows)} rows, {len(todo)} variant texts, {len(cache)} cached", file=sys.stderr)
    with open(args.out, "a", encoding="utf-8") as fh:
        for i, (row, name, text) in enumerate(todo):
            key = _sha(text)
            if key in cache:
                continue
            result = ask(client, text, row["stage"])
            rec = {"text_sha256": key, "set": row["set"], "id": row["id"], "variant": name, "stage": row["stage"],
                   **result}
            cache = {**cache, key: rec}
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            if (i + 1) % 25 == 0:
                print(f"[{i + 1}/{len(todo)}] {row['set']} {row['id']} {name}", file=sys.stderr)
            time.sleep(args.pace)
    print(f"done; cache has {len(cache)} texts -> {args.out}", file=sys.stderr)
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    run = sub.add_parser("run")
    run.add_argument("--endpoint", default="http://127.0.0.1:8000")
    run.add_argument("--api-key-file", default=str(KEY_FILE))
    run.add_argument("--out", default=str(PREDS))
    run.add_argument("--pace", type=float, default=1.0)
    summ = sub.add_parser("summary")
    summ.add_argument("--preds", default=str(PREDS))
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "fetch":
        return cmd_fetch(args)
    if args.cmd == "run":
        return cmd_run(args)
    from evidence_v2_report import cmd_summary
    return cmd_summary(args)


if __name__ == "__main__":
    sys.exit(main())
