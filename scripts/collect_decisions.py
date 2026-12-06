#!/usr/bin/env python3
"""Gather the gate's decision artifacts from merge request pipelines for the Pages site.

The Pages job runs on the default branch, where no `turnike-entry` / `turnike-exit` job runs, so it
collects their artifacts through the API instead:

    python scripts/collect_decisions.py --project $CI_PROJECT_ID --out .

For each recent finished gate job it downloads exactly three known files through the single-file
artifact endpoint (the archive endpoint redirects to object storage): the DecisionRecord
`decisions/<stage>-<iid>-<pipeline>.json`, its `.provenance.json` and the GateContext
`turnike/contexts/<stage>-<iid>-<pipeline>.json`. Uses the token from
gate.gitlab_api (TURNIKE_GITLAB_TOKEN first, else CI_JOB_TOKEN). Always exits 0: an empty site is
better than a failed deploy, and build_pages.py reports how many records it published.

MR pipelines run code from the MR branch, so their artifacts are untrusted (security review 2026-10-15,
M6): a decision file is kept only when it validates as a gate `DecisionRecord`, a context only as a
`GateContext`, a provenance sidecar only as a JSON object; anything else is skipped with a warning.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.gitlab_api import GitLabApi, GitLabError, project_path  # noqa: E402
from gate.schema import DecisionRecord, GateContext  # noqa: E402

GATE_JOBS = ("turnike-entry", "turnike-exit", "turnike-verify")
MR_REF = re.compile(r"^refs/merge-requests/(\d+)/head$")
MAX_FILE_BYTES = 1024 * 1024


def gate_jobs(api: Any, project: str, limit: int) -> list[dict[str, Any]]:
    """Most recent finished gate jobs that still have artifacts, newest first."""
    jobs = api.get_json(f"projects/{project_path(project)}/jobs",
                        {"scope[]": ["success", "failed"], "per_page": 100})
    found = [j for j in jobs if j.get("name") in GATE_JOBS and j.get("artifacts_file")]
    return sorted(found, key=lambda j: j.get("id", 0), reverse=True)[:limit]


def wanted_files(job: dict[str, Any]) -> list[str]:
    """The three files a gate job writes, named from its stage, MR iid and pipeline id."""
    pipeline = job.get("pipeline") or {}
    match = MR_REF.match(str(pipeline.get("ref", "")))
    if not match or not pipeline.get("id"):
        return []
    stem = f"{job['name'].removeprefix('turnike-')}-{match.group(1)}-{pipeline['id']}"
    return [f"decisions/{stem}.json", f"decisions/{stem}.provenance.json", f"turnike/contexts/{stem}.json"]


def acceptable(name: str, data: Any) -> bool:
    """Whether a downloaded file has the shape its name promises (see the module docstring)."""
    if not isinstance(data, dict):
        return False
    if name.endswith(".provenance.json"):
        return True
    model = DecisionRecord if name.startswith("decisions/") else GateContext
    try:
        model.model_validate(data)
    except ValueError:
        return False
    return True


def collect(api: Any, project: str, out: Path, limit: int) -> int:
    (out / "decisions").mkdir(parents=True, exist_ok=True)
    count = 0
    seen: set[str] = set()
    for job in gate_jobs(api, project, limit):  # newest first: a retried job wins over the older run
        for name in wanted_files(job):
            if name in seen:
                continue
            try:
                data = api.get_bytes(f"projects/{project_path(project)}/jobs/{job['id']}/artifacts/{name}")
                if len(data) > MAX_FILE_BYTES or not acceptable(name, json.loads(data)):
                    print(f"warning: job {job['id']} {name}: rejected (not a valid gate file)", file=sys.stderr)
                    continue
            except (GitLabError, ValueError) as exc:
                print(f"job {job['id']} {name}: skipped ({type(exc).__name__})", file=sys.stderr)
                continue
            seen.add(name)
            dest = out / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            count += name.startswith("decisions/") and not name.endswith(".provenance.json")
    return count


def main(argv: Sequence[str] | None = None, api: Any = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", default=".")
    ap.add_argument("--limit", type=int, default=50, help="max gate jobs to read")
    args = ap.parse_args(list(argv) if argv is not None else None)
    try:
        count = collect(api or GitLabApi.from_env(), args.project, Path(args.out), args.limit)
        print(f"collected {count} gate decision records")
    except (GitLabError, OSError, ValueError) as exc:
        (Path(args.out) / "decisions").mkdir(parents=True, exist_ok=True)
        print(f"collect_decisions: {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
