"""Pure functions that turn recorded GitLab API payloads into evidence values + provenance.

Every function returns `(value, provenance)` where provenance is
`{"source": "...", "quote": "<exact JSON snippet or line, <= 160 chars>"}`.
No network access here; callers fetch the payloads.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Sequence

from gate.blast import compute_blast_radius
from gate.schema import BlastRadiusConfig

Provenance = dict[str, str]
QUOTE_MAX = 160

PIPELINE_STATUS_MAP: dict[str, str] = {
    "success": "passed",
    "failed": "failed",
    "canceled": "failed",
    "running": "running",
    "pending": "running",
    "created": "running",
    "preparing": "running",
    "waiting_for_resource": "running",
    "waiting_for_callback": "running",
    "scheduled": "running",
    "manual": "running",
    "skipped": "none",
}
SECURITY_FILE_TYPES: dict[str, str] = {
    "sast": "gl-sast-report.json",
    "secret_detection": "gl-secret-detection-report.json",
    "dependency_scanning": "gl-dependency-scanning-report.json",
}
SECURITY_JOB_MARKERS = ("sast", "secret", "dependency", "gemnasium", "semgrep", "container_scanning")
BOT_USERNAME_PATTERNS = (
    re.compile(r"^(project|group)_\d+_bot"),
    re.compile(r"^service_account_"),
    re.compile(r"^ai-.+-gitlab-"),
    re.compile(r"(?:^|[-_])bot(?:$|[-_\d])"),
    re.compile(r"\[bot\]$"),
    re.compile(r"^duo-"),
)
SEVERITY_KEYS = ("critical", "high", "medium", "low")


def quote(value: Any) -> str:
    """Render a value as a compact quote, at most QUOTE_MAX characters."""
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= QUOTE_MAX else text[: QUOTE_MAX - 1] + "…"


def prov(source: str, value: Any) -> Provenance:
    """Build a provenance entry."""
    return {"source": source, "quote": quote(value)}


def unavailable(reason: str) -> Provenance:
    """Provenance for a field whose source could not be read (value defaults to 0/none)."""
    return {"source": "unavailable", "quote": quote(reason)}


def _active_jobs(jobs: Sequence[Mapping[str, Any]], ignore_stages: Iterable[str], skip_job_id: int | None) -> list:
    ignored = set(ignore_stages)
    return [j for j in jobs if j.get("stage") not in ignored and j.get("id") != skip_job_id]


def derive_status_from_jobs(
    jobs: Sequence[Mapping[str, Any]],
    ignore_stages: Iterable[str] = ("gate", "deploy", ".post"),
    skip_job_id: int | None = None,
) -> str:
    """Status of the pipeline *so far*, for a gate job that runs inside that same pipeline."""
    active = _active_jobs(jobs, ignore_stages, skip_job_id)
    if not active:
        return "none"
    if any(j.get("status") in ("failed", "canceled") and not j.get("allow_failure") for j in active):
        return "failed"
    settled = ("success", "skipped", "manual", "failed", "canceled")
    if all(j.get("status") in settled for j in active):
        return "passed"
    return "running"


def pipeline_status(
    pipeline: Mapping[str, Any] | None,
    jobs: Sequence[Mapping[str, Any]],
    project: str,
    derive_in_pipeline: bool = False,
    skip_job_id: int | None = None,
) -> tuple[str, Provenance]:
    """Map the MR head pipeline status to passed|failed|running|none."""
    if not pipeline:
        return "none", unavailable("merge request has no head pipeline")
    pid = pipeline.get("id")
    raw = str(pipeline.get("status", ""))
    status = PIPELINE_STATUS_MAP.get(raw, "none")
    source = f"api /projects/{project}/pipelines/{pid}"
    if derive_in_pipeline and status == "running":
        derived = derive_status_from_jobs(jobs, skip_job_id=skip_job_id)
        summary = {j.get("name"): j.get("status") for j in _active_jobs(jobs, ("gate", "deploy", ".post"), skip_job_id)}
        return derived, prov(f"{source}/jobs (stages before gate)", summary)
    return status, prov(source, {"id": pid, "status": raw, "sha": str(pipeline.get("sha", ""))[:8]})


def _is_security_job(job: Mapping[str, Any]) -> bool:
    name = str(job.get("name", "")).lower()
    return any(marker in name for marker in SECURITY_JOB_MARKERS)


def tests_failed(
    report_summary: Mapping[str, Any] | None,
    jobs: Sequence[Mapping[str, Any]],
    project: str,
    pipeline_id: int | None,
) -> tuple[int, Provenance]:
    """Failed+errored junit cases if a junit report exists, else the number of failed test jobs."""
    if pipeline_id is None:
        return 0, unavailable("no pipeline")
    total = (report_summary or {}).get("total") or {}
    if int(total.get("count") or 0) > 0:
        failed = int(total.get("failed") or 0) + int(total.get("error") or 0)
        snippet = {k: total.get(k) for k in ("count", "success", "failed", "error", "skipped")}
        return failed, prov(f"api /projects/{project}/pipelines/{pipeline_id}/test_report_summary", snippet)
    test_jobs = [j for j in jobs if j.get("stage") == "test" and not _is_security_job(j)]
    failed_jobs = [j for j in test_jobs if j.get("status") == "failed"]
    quote_value = {"no_junit": True, "test_jobs": {j.get("name"): j.get("status") for j in test_jobs}}
    return len(failed_jobs), prov(f"api /projects/{project}/pipelines/{pipeline_id}/jobs", quote_value)


def severity_counts(report: Mapping[str, Any]) -> dict[str, int]:
    """Count vulnerabilities in a GitLab security report by lower-cased severity."""
    counts = {key: 0 for key in SEVERITY_KEYS}
    for vuln in report.get("vulnerabilities") or []:
        sev = str(vuln.get("severity", "")).lower()
        if sev in counts:
            counts = {**counts, sev: counts[sev] + 1}
    return counts


def report_quote(report: Mapping[str, Any], filename: str) -> str:
    """Short exact snippet of a security report: count + first finding."""
    vulns = report.get("vulnerabilities") or []
    if not vulns:
        return quote(f'{filename}: {{"vulnerabilities":[]}}')
    first = vulns[0]
    location = first.get("location") or {}
    snippet = {"severity": first.get("severity"), "name": first.get("name"), "file": location.get("file")}
    return quote(f"{filename}: {len(vulns)} finding(s); first {json.dumps(snippet, ensure_ascii=False)}")


def merge_counts(reports: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Sum severity counts over several reports of the same type (one per analyzer job)."""
    total = {key: 0 for key in SEVERITY_KEYS}
    for report in reports:
        counts = severity_counts(report)
        total = {key: total[key] + counts[key] for key in SEVERITY_KEYS}
    return total


def counts_from_graphql_findings(nodes: Sequence[Mapping[str, Any]], report_type: str) -> dict[str, int]:
    """Severity counts for one report type from GraphQL `securityReportFindings` nodes."""
    total = {key: 0 for key in SEVERITY_KEYS}
    for node in nodes:
        if str(node.get("reportType", "")).upper() != report_type.upper():
            continue
        sev = str(node.get("severity", "")).lower()
        if sev in total:
            total = {**total, sev: total[sev] + 1}
    return total


def files_changed(diffs: Sequence[Mapping[str, Any]], project: str, iid: int) -> tuple[list[str], Provenance]:
    """Changed paths from the MR diffs (old path too for renames/deletions), order preserved."""
    paths: list[str] = []
    for diff in diffs:
        for key in ("new_path", "old_path"):
            path = diff.get(key)
            if path and path not in paths and (key == "new_path" or diff.get("renamed_file") or diff.get("deleted_file")):
                paths = [*paths, path]
    return paths, prov(f"api /projects/{project}/merge_requests/{iid}/diffs", paths)


def first_match(paths: Sequence[str], globs: Sequence[str]) -> str | None:
    """Return the first path that falls in `globs` (same glob semantics as the policy)."""
    config = BlastRadiusConfig(high=tuple(globs))
    for path in paths:
        if compute_blast_radius([path], config) == "high":
            return path
    return None


def touches(paths: Sequence[str], globs: Sequence[str], source: str) -> tuple[bool, Provenance]:
    """Whether any path matches the globs, with the matching path as the quote."""
    hit = first_match(paths, globs)
    if hit is None:
        return False, prov(source, {"matched": None, "globs": list(globs)})
    return True, prov(source, {"matched": hit})


def is_bot_user(user: Mapping[str, Any]) -> bool:
    """True for bots and service accounts (explicit `bot` flag wins over name patterns)."""
    if "bot" in user and user["bot"] is not None:
        return bool(user["bot"])
    username = str(user.get("username", "")).lower()
    return any(pattern.search(username) for pattern in BOT_USERNAME_PATTERNS)


def mr_author(mr: Mapping[str, Any], project: str) -> tuple[str, Provenance]:
    """human|bot for the MR author."""
    author = mr.get("author") or {}
    kind = "bot" if is_bot_user(author) else "human"
    snippet = {"username": author.get("username"), "bot": author.get("bot")}
    return kind, prov(f"api /projects/{project}/merge_requests/{mr.get('iid')} author", snippet)


def approvals(approval_state: Mapping[str, Any] | None, project: str, iid: int) -> tuple[int, Provenance]:
    """Number of users who approved the MR."""
    if approval_state is None:
        return 0, unavailable(f"api /projects/{project}/merge_requests/{iid}/approvals not readable")
    approvers = [a.get("user", {}).get("username") for a in approval_state.get("approved_by") or []]
    snippet = {"approved_by": approvers, "approvals_left": approval_state.get("approvals_left")}
    return len(approvers), prov(f"api /projects/{project}/merge_requests/{iid}/approvals", snippet)


def coverage(pipeline: Mapping[str, Any] | None, project: str) -> tuple[int | None, Provenance | None]:
    """Integer coverage percent from the pipeline, or None when the pipeline reports none."""
    if not pipeline or pipeline.get("coverage") in (None, ""):
        return None, None
    try:
        value = int(float(pipeline["coverage"]))
    except (TypeError, ValueError):
        return None, None
    snippet = {"id": pipeline.get("id"), "coverage": pipeline.get("coverage")}
    return value, prov(f"api /projects/{project}/pipelines/{pipeline.get('id')}", snippet)
