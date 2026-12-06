"""Security evidence (SAST, secret detection, dependency scanning) with provenance.

Source order per report type, first one that yields data wins:
  1. job artifact via API   (pipeline #P job #J artifact gl-*-report.json; every job's copy must be readable)
  2. local artifact file    (copied into the gate job by `needs: artifacts`)
  3. GraphQL pipeline securityReportSummary / securityReportFindings
  4. unavailable            (counts 0, provenance source "unavailable")

In step 4, "no job of the pipeline produces this report" (many projects run no scanner) and "a job produces it
but no source could read it in full" are told apart: the second is listed in `security_unreadable`
(EvidenceInfo.security_unreadable), so a policy rule can hold the step instead of reading the zero counts as
"no findings". Unreadable means (external audit, 2026-10-20):
  * a job's copy of the report could not be downloaded, is not valid JSON, or is not a scanner report (a JSON
    object with a `vulnerabilities` list), even when another job's copy of the same type was readable: a partial
    read is not the readable part's count;
  * the artifact failed and GraphQL could not stand in: it could not be asked, it answered without the pipeline's
    `securityReportSummary` object (null: the reader may not see it), or its findings page does not hold every
    finding of the type (`pageInfo.hasNextPage`, or fewer nodes than the summary's `vulnerabilitiesCount`);
  * the pipeline's job list may be cut at the API reader's page limit (every type then: a job past the cut could
    produce any report).
GitLab's own summary saying there is no such report (the type's key null in a present summary object) is trusted:
zero findings, as before.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from gate.gitlab_api import MAX_PAGES, GitLabError, GitLabReader, list_may_be_cut
from gate.gitlab_evidence import (
    SECURITY_FILE_TYPES,
    Provenance,
    counts_from_graphql_findings,
    merge_counts,
    prov,
    report_quote,
    unavailable,
)
from gate.gitlab_evidence_v2 import (
    DEPENDENCY_SEVERITIES,
    SAST_SEVERITIES,
    finding_from_graphql,
    finding_from_report,
    top_findings,
)

GRAPHQL_REPORT_TYPES = {"sast": "SAST", "secret_detection": "SECRET_DETECTION", "dependency_scanning": "DEPENDENCY_SCANNING"}
GRAPHQL_SUMMARY_KEYS = {"sast": "sast", "secret_detection": "secretDetection", "dependency_scanning": "dependencyScanning"}
# Named operations: a recording keys GraphQL answers by operation name and variables (gate/gitlab_recording.py).
SECURITY_QUERY = """
query SecuritySummary($fullPath: ID!, $iid: ID!) {
  project(fullPath: $fullPath) {
    pipeline(iid: $iid) {
      securityReportSummary {
        sast { vulnerabilitiesCount }
        secretDetection { vulnerabilitiesCount }
        dependencyScanning { vulnerabilitiesCount }
      }
      securityReportFindings(first: 100) { pageInfo { hasNextPage } nodes { severity reportType title } }
    }
  }
}
"""
# Evidence v2 (top findings with location): a separate query, so a GitLab that rejects these fields
# loses only the top lists, never the counts above.
FINDINGS_DETAIL_QUERY = """
query SecurityFindingDetails($fullPath: ID!, $iid: ID!) {
  project(fullPath: $fullPath) {
    pipeline(iid: $iid) {
      securityReportFindings(first: 100) {
        nodes {
          severity reportType title
          identifiers { externalType name }
          location {
            ... on VulnerabilityLocationSast { file startLine }
            ... on VulnerabilityLocationDependencyScanning { file dependency { version package { name } } }
          }
        }
      }
    }
  }
}
"""
TOP_KEYS = {"sast": ("sast_top", SAST_SEVERITIES), "dependency_scanning": ("dependency_top", DEPENDENCY_SEVERITIES)}
NOT_A_REPORT = "not a scanner report (no vulnerabilities list)"
NO_SUMMARY = "GraphQL answered without securityReportSummary"
JOB_LIST = "job list"
JOB_LIST_CUT = f"job list cut at {MAX_PAGES} pages"

Found = tuple[list[Mapping[str, Any]], str] | None
ZERO_COUNTS = {"critical": 0, "high": 0, "medium": 0, "low": 0}


@dataclass(frozen=True)
class Unreadable:
    """A report type whose findings are unknown, not zero.

    With a `job_id`: that job of the pipeline produces the report and its copy could not be read (`more`: how many
    other jobs' copies failed too); `error` says why (the GitLab status, "not valid JSON", "not a JSON object",
    NOT_A_REPORT, or "1 of 2 sast reports could not be read (HTTP 404)" when another copy was readable, plus why
    GraphQL could not stand in). Without one (`job_id` None), `filename` names the input that was incomplete: the
    pipeline's job list, or GraphQL's findings page."""

    pipeline_id: Any
    job_id: Any
    filename: str
    error: str
    more: int = 0

    @property
    def source(self) -> str:
        """Named like a readable report's source: pipeline #P job #J artifact gl-*-report.json."""
        if self.job_id is None:
            return f"pipeline #{self.pipeline_id} {self.filename}"
        extra = f" (+{self.more} more jobs)" if self.more else ""
        return f"pipeline #{self.pipeline_id} job #{self.job_id} artifact {self.filename}{extra}"

    @property
    def short(self) -> str:
        """The part after the pipeline in the evidence provenance (`unreadable_evidence`)."""
        if self.job_id is None:
            return self.filename
        return f"job #{self.job_id} {self.filename}" + (f" (+{self.more} more)" if self.more else "")


def _jobs_with(jobs: Sequence[Mapping[str, Any]], file_type: str) -> list[Mapping[str, Any]]:
    return [j for j in jobs if any(a.get("file_type") == file_type for a in j.get("artifacts") or [])]


def _as_report(value: Any) -> Mapping[str, Any] | str:
    """`value` when it is a scanner report (a JSON object with a `vulnerabilities` list), else why it is not.
    An object without the list used to count as zero findings (external audit, 2026-10-20)."""
    if not isinstance(value, Mapping):
        return "not a JSON object"
    return value if isinstance(value.get("vulnerabilities"), list) else NOT_A_REPORT


def _read_job_report(reader: GitLabReader, project: str, job_id: Any, filename: str) -> Mapping[str, Any] | str:
    """The job's report, or why it could not be read."""
    try:
        report = json.loads(reader.get_bytes(f"projects/{project}/jobs/{job_id}/artifacts/{filename}"))
    except GitLabError as exc:
        return str(exc).rsplit(": ", 1)[-1][:80] or "GitLab error"  # "GET <path>: HTTP 404" -> "HTTP 404"
    except ValueError:
        return "not valid JSON"
    return _as_report(report)


def reports_from_jobs(
    reader: GitLabReader, project: str, pipeline_id: int, jobs: Sequence[Mapping[str, Any]], file_type: str
) -> Found | Unreadable:
    """Download every report of `file_type` in the pipeline. None if no job produced one; Unreadable if any job's
    copy could not be read: a partial read is unreadable, not the readable copies' count (external audit,
    2026-10-20: one clean analyzer plus one unreadable one gave zero findings); its message keeps the count."""
    filename = SECURITY_FILE_TYPES[file_type]
    reports: list[Mapping[str, Any]] = []
    sources: list[str] = []
    failed: list[tuple[Any, str]] = []
    for job in _jobs_with(jobs, file_type):
        read = _read_job_report(reader, project, job["id"], filename)
        if isinstance(read, str):
            failed = [*failed, (job["id"], read)]
            continue
        reports = [*reports, read]
        sources = [*sources, f"pipeline #{pipeline_id} job #{job['id']} artifact {filename}"]
    if failed:
        job_id, error = failed[0]
        if reports:
            error = f"{len(failed)} of {len(failed) + len(reports)} {file_type} reports could not be read ({error})"
        return Unreadable(pipeline_id, job_id, filename, error, len(failed) - 1)
    if not reports:
        return None
    extra = f" (+{len(sources) - 1} more jobs)" if len(sources) > 1 else ""
    return reports, sources[0] + extra


def reports_from_dir(artifacts_dir: str | None, pipeline_id: int | None, file_type: str) -> Found:
    """Read a report copied into the job workspace by `needs: artifacts: true`; a file that is not a scanner
    report gives no data (the next source is asked), never zero findings."""
    if not artifacts_dir:
        return None
    filename = SECURITY_FILE_TYPES[file_type]
    path = Path(artifacts_dir) / filename
    if not path.is_file():
        return None
    try:
        report = _as_report(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    if isinstance(report, str):
        return None
    return [report], f"pipeline #{pipeline_id} artifact {filename} (local copy via needs)"


def fetch_graphql(reader: GitLabReader, full_path: str | None, pipeline_iid: int | None) -> Mapping[str, Any] | None:
    """Pipeline security summary + findings via GraphQL, or None if not readable."""
    if not full_path or pipeline_iid is None:
        return None
    try:
        data = reader.graphql(SECURITY_QUERY, {"fullPath": full_path, "iid": str(pipeline_iid)})
    except GitLabError:
        return None
    return ((data.get("project") or {}).get("pipeline")) or None


@dataclass(frozen=True)
class GraphQLCounts:
    """One report type as GraphQL lists it; `partial` says why the severity counts miss findings, if they do."""

    counts: dict[str, int]
    total: int
    provenance: Provenance
    partial: str | None = None


def _graphql_counts(gql: Mapping[str, Any], file_type: str, pipeline_iid: int | None) -> GraphQLCounts | None:
    """Counts of one report type from the summary query's answer; None when the summary lists no such report.

    The severity counts come from the first 100 findings of the pipeline (all types, SECURITY_QUERY), the total
    from the summary. They are partial when the page was cut (`pageInfo.hasNextPage`) or holds fewer findings of the
    type than the summary counts (external audit, 2026-10-20: the page was read as the whole list)."""
    summary = (gql.get("securityReportSummary") or {}).get(GRAPHQL_SUMMARY_KEYS[file_type])
    if summary is None:
        return None
    findings = gql.get("securityReportFindings") or {}
    report_type = GRAPHQL_REPORT_TYPES[file_type]
    nodes = [n for n in findings.get("nodes") or [] if str(n.get("reportType", "")).upper() == report_type]
    total = int(summary.get("vulnerabilitiesCount") or 0)
    has_next = bool((findings.get("pageInfo") or {}).get("hasNextPage"))
    partial = None
    if has_next or len(nodes) < total:
        partial = f"findings list is partial: {len(nodes)} of {total}" + (" (page cut)" if has_next else "")
    snippet = {"vulnerabilitiesCount": total, "first": nodes[0] if nodes else None}
    source = f"api /api/graphql pipeline(iid: {pipeline_iid}).securityReportSummary.{GRAPHQL_SUMMARY_KEYS[file_type]}"
    return GraphQLCounts(counts_from_graphql_findings(nodes, report_type), total, prov(source, snippet), partial)


def _summary_stands_in(gql: Mapping[str, Any] | None) -> tuple[bool, str]:
    """(whether GitLab's answer may stand for "no such report", why), when GraphQL has no counts for a type.

    Only a present `securityReportSummary` object is GitLab's own summary; null means GitLab did not give it (an
    anonymous reader, no licence), which erases nothing (external audit, 2026-10-20). An answer without the key at
    all is not the summary query's answer: a live answer always echoes the requested field, and only a field
    recording made before 2026-10-20 (one GraphQL answer kept for every query: the findings-detail answer) serves
    one here. Such an answer is read as before (no such report), so those entries replay unchanged; to be dropped
    once the corpus is re-recorded with answers kept per query."""
    if gql is None:
        return False, "GraphQL could not be asked either"
    if "securityReportSummary" not in gql:
        return True, "GraphQL answer has no securityReportSummary (single-answer recording): read as no such report"
    if not isinstance(gql.get("securityReportSummary"), Mapping):
        return False, NO_SUMMARY
    return True, "GitLab's securityReportSummary lists no such report"


@dataclass(frozen=True)
class ReportEvidence:
    """One report type: counts by severity, total findings, provenance, the v2 top findings (+ provenance), and
    `unreadable` when the findings are unknown (the module docstring lists when)."""

    counts: dict[str, int]
    total: int
    provenance: Provenance
    top: tuple[list[dict[str, str]], Provenance]
    unreadable: Unreadable | None = None


def _zero(reason: str, unread: Unreadable | None = None) -> ReportEvidence:
    """Zero counts with `reason` as provenance; with `unread`, the type is unreadable (the zero is not a count)."""
    none = unavailable(reason)
    return ReportEvidence(dict(ZERO_COUNTS), 0, none, ([], none), unread)


def _without_counts(file_type: str, pid: Any, unread: Unreadable | None, gql: Mapping[str, Any] | None) -> ReportEvidence:
    """Zero counts when neither an artifact nor GraphQL gave any: unreadable when a job's copy failed and GitLab's
    summary could not stand in for it."""
    if unread is None:
        return _zero(f"no {SECURITY_FILE_TYPES[file_type]} in pipeline #{pid}")
    trusted, why = _summary_stands_in(gql)
    reason = f"{unread.source} could not be read ({unread.error}); {why}"
    if trusted:
        return _zero(reason)
    return _zero(reason, unread if gql is None else replace(unread, error=f"{unread.error}; {why}"))


def _partial(pid: Any, file_type: str, unread: Unreadable | None, why: str) -> Unreadable:
    """The unreadable marker of a type whose GraphQL counts are partial: the failed artifact, or the page itself."""
    if unread is not None:
        return replace(unread, error=f"{unread.error}; {why}")
    return Unreadable(pid, None, f"GraphQL securityReportFindings ({GRAPHQL_REPORT_TYPES[file_type]})", why)


def _from_reports(found: tuple[list[Mapping[str, Any]], str], file_type: str) -> ReportEvidence:
    reports, source = found
    total = sum(len(r["vulnerabilities"]) for r in reports)  # _as_report: every report has the list
    top = _top_from_reports(reports, file_type, source)
    quote = report_quote(reports[0], SECURITY_FILE_TYPES[file_type])
    return ReportEvidence(merge_counts(reports), total, {"source": source, "quote": quote}, top)


def _from_graphql(pipeline: Mapping[str, Any], file_type: str, unread: Unreadable | None, gql_loader: Any,
                  detail_loader: Any) -> ReportEvidence:
    """Counts from GraphQL when no artifact could be read (`unread`: the failed one, if a job produces the report).
    Partial counts (a cut findings page) are shown but leave the type unreadable; the artifact counts come first."""
    pid, iid = pipeline.get("id"), pipeline.get("iid")
    gql = gql_loader()
    via = _graphql_counts(gql, file_type, iid) if gql else None
    if via is None:
        return _without_counts(file_type, pid, unread, gql)
    top = _top_from_graphql(detail_loader() if detail_loader else None, file_type, iid)
    unreadable = _partial(pid, file_type, unread, via.partial) if via.partial else None
    return ReportEvidence(via.counts, via.total, via.provenance, top, unreadable)


def _collect_one(
    reader: GitLabReader,
    project: str,
    pipeline: Mapping[str, Any],
    jobs: Sequence[Mapping[str, Any]],
    artifacts_dir: str | None,
    file_type: str,
    gql_loader: Any,
    detail_loader: Any = None,
    jobs_cut: bool = False,
) -> ReportEvidence:
    """Counts, total and provenance of one report type, plus its v2 top findings (+ provenance). With `jobs_cut`
    (the job list may be cut at the API reader's page limit) the type is unreadable whatever was read: a job past
    the cut could produce it (external audit, 2026-10-20)."""
    pid = pipeline.get("id")
    from_jobs = reports_from_jobs(reader, project, pid, jobs, file_type)
    found = from_jobs if isinstance(from_jobs, tuple) else reports_from_dir(artifacts_dir, pid, file_type)
    if found is not None:
        evidence = _from_reports(found, file_type)
    else:
        unread = from_jobs if isinstance(from_jobs, Unreadable) else None
        evidence = _from_graphql(pipeline, file_type, unread, gql_loader, detail_loader)
    if jobs_cut and evidence.unreadable is None:
        return replace(evidence, unreadable=Unreadable(pid, None, JOB_LIST, JOB_LIST_CUT))
    return evidence


def unreadable_evidence(reports: Mapping[str, ReportEvidence]) -> tuple[tuple[str, ...], Provenance | None]:
    """(report types whose findings are unknown, provenance); ((), None) when there are none, so the provenance
    of a pipeline whose reports were read, or that has no scanner, is unchanged."""
    unread = {ft: r.unreadable for ft, r in reports.items() if r.unreadable is not None}
    if not unread:
        return (), None
    first = next(iter(unread.values()))
    where = ", ".join(dict.fromkeys(u.short for u in unread.values()))
    return tuple(unread), prov(f"pipeline #{first.pipeline_id}: {where}", {ft: u.error for ft, u in unread.items()})


def _top_from_reports(reports: Sequence[Mapping[str, Any]], file_type: str, source: str) -> tuple[list[dict[str, str]], Provenance]:
    severities = TOP_KEYS.get(file_type, ("", ()))[1]
    findings = [finding_from_report(v, file_type) for r in reports for v in r.get("vulnerabilities") or []]
    top = top_findings(findings, severities)
    return top, prov(source, top[:1])


def _top_from_graphql(gql: Mapping[str, Any] | None, file_type: str, pipeline_iid: int | None) -> tuple[list[dict[str, str]], Provenance]:
    if not gql:
        return [], unavailable(f"no {GRAPHQL_REPORT_TYPES[file_type]} finding details via GraphQL")
    severities = TOP_KEYS.get(file_type, ("", ()))[1]
    report_type = GRAPHQL_REPORT_TYPES[file_type]
    nodes = [n for n in (gql.get("securityReportFindings") or {}).get("nodes") or []
             if str(n.get("reportType", "")).upper() == report_type]
    top = top_findings([finding_from_graphql(n, file_type) for n in nodes], severities)
    return top, prov(f"api /api/graphql pipeline(iid: {pipeline_iid}).securityReportFindings ({report_type})", top[:1])


def fetch_graphql_details(reader: GitLabReader, full_path: str | None, pipeline_iid: int | None) -> Mapping[str, Any] | None:
    """Finding details (identifiers, location) via GraphQL, or None if not readable."""
    if not full_path or pipeline_iid is None:
        return None
    try:
        data = reader.graphql(FINDINGS_DETAIL_QUERY, {"fullPath": full_path, "iid": str(pipeline_iid)})
    except GitLabError:
        return None
    return ((data.get("project") or {}).get("pipeline")) or None


def collect_security(
    reader: GitLabReader,
    project: str,
    pipeline: Mapping[str, Any] | None,
    jobs: Sequence[Mapping[str, Any]],
    full_path: str | None = None,
    artifacts_dir: str | None = None,
) -> dict[str, tuple[Any, Provenance | None]]:
    """Return {"sast": (counts, prov), "secrets": (n, prov), "dependency_high": (n, prov),
    "sast_top": (findings, prov), "dependency_top": (findings, prov)} (those two: evidence v2), and
    "security_unreadable": (report types, prov or None) (see `unreadable_evidence`)."""
    if not pipeline:
        none = unavailable("merge request has no head pipeline")
        zero = dict(ZERO_COUNTS)
        return {"sast": (zero, none), "secrets": (0, none), "dependency_high": (0, none),
                "sast_top": ([], none), "dependency_top": ([], none), "security_unreadable": ((), None)}
    cache: dict[str, Any] = {}

    def gql_loader() -> Mapping[str, Any] | None:
        if "value" not in cache:
            cache["value"] = fetch_graphql(reader, full_path, pipeline.get("iid"))
        return cache["value"]

    def detail_loader() -> Mapping[str, Any] | None:
        if "detail" not in cache:
            cache["detail"] = fetch_graphql_details(reader, full_path, pipeline.get("iid"))
        return cache["detail"]

    cut = list_may_be_cut(jobs)
    sast = _collect_one(reader, project, pipeline, jobs, artifacts_dir, "sast", gql_loader, detail_loader, cut)
    secrets = _collect_one(reader, project, pipeline, jobs, artifacts_dir, "secret_detection", gql_loader, None, cut)
    dep = _collect_one(reader, project, pipeline, jobs, artifacts_dir, "dependency_scanning", gql_loader, detail_loader, cut)
    return {
        "sast": (sast.counts, sast.provenance),
        "secrets": (secrets.total, secrets.provenance),
        "dependency_high": (dep.counts["critical"] + dep.counts["high"], dep.provenance),
        "sast_top": sast.top,
        "dependency_top": dep.top,
        "security_unreadable": unreadable_evidence({"sast": sast, "secret_detection": secrets,
                                                    "dependency_scanning": dep}),
    }
