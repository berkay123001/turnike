"""gate.gitlab_security: a scanner report that could not be read in full is never zero findings.

External audit of 2026-10-20: a partial artifact read counted the readable copies, any JSON object passed as a
report, any GraphQL answer erased an unreadable artifact, the first findings page stood for the whole list, and a
job list cut at the API reader's page limit was read as complete. Recorded inputs of MR !2 (tests/fixtures/gitlab/
mr2.json: a semgrep-sast job with one Medium finding, a secret_detection job with none, no dependency scanning).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gate.gitlab_api import LIST_CAP
from gate.gitlab_context import build_context, fetch_bundle
from gate.gitlab_security import (
    JOB_LIST_CUT,
    NO_SUMMARY,
    NOT_A_REPORT,
    Unreadable,
    collect_security,
    reports_from_dir,
    reports_from_jobs,
)
from gate.policy import evaluate, load_policy
from tests.gitlab_fakes import FakeGitLab, load_recording

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT / "turnike-policy.yml")
PROJECT = "87538697"
PIPELINE_ID = 2947832019
JOBS_PATH = f"projects/{PROJECT}/pipelines/{PIPELINE_ID}/jobs"
SAST_JOB, SECRET_JOB, SECOND_SAST_JOB = 17179289905, 17179289906, 17179289999
SECRET_ARTIFACT = f"projects/{PROJECT}/jobs/{SECRET_JOB}/artifacts/gl-secret-detection-report.json"
SECOND_SAST_ARTIFACT = f"projects/{PROJECT}/jobs/{SECOND_SAST_JOB}/artifacts/gl-sast-report.json"
CLEAN_ENTRY = {"instruction_trust": {"clean": 0.99, "suspicious": 0.01}}
UNREADABLE_RULE = "security_unreadable_escalate"


def _recording(**changes: Any) -> dict[str, Any]:
    return {**load_recording("mr2.json"), **changes}


def _graphql(recording: dict[str, Any], **pipeline_changes: Any) -> dict[str, Any]:
    """The recorded GraphQL answer with fields of its pipeline object replaced."""
    pipeline = recording["graphql"]["project"]["pipeline"]
    return {"project": {"pipeline": {**pipeline, **pipeline_changes}}}


def _cut_page(recording: dict[str, Any]) -> dict[str, Any]:
    findings = {**recording["graphql"]["project"]["pipeline"]["securityReportFindings"], "pageInfo": {"hasNextPage": True}}
    return _graphql(recording, securityReportFindings=findings)


def _jobs_without_scanners(recording: dict[str, Any]) -> list[dict[str, Any]]:
    return [j for j in recording["json"][JOBS_PATH]
            if not any(a.get("file_type") in ("sast", "secret_detection") for a in j["artifacts"])]


def _with_second_sast_job(recording: dict[str, Any], second_copy: Any) -> dict[str, Any]:
    """The pipeline with a second SAST analyzer job whose report copy is `second_copy` (an error marker or text)."""
    jobs = recording["json"][JOBS_PATH]
    second = {**next(j for j in jobs if j["id"] == SAST_JOB), "id": SECOND_SAST_JOB, "name": "bandit-sast"}
    return {**recording, "json": {**recording["json"], JOBS_PATH: [*jobs, second]},
            "bytes": {**recording["bytes"], SECOND_SAST_ARTIFACT: second_copy}}


def _security(recording: dict[str, Any], jobs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    pipeline = recording["json"][f"projects/{PROJECT}/pipelines/{PIPELINE_ID}"]
    return collect_security(FakeGitLab(recording), PROJECT, pipeline,
                            recording["json"][JOBS_PATH] if jobs is None else jobs, "group/showcase")


def _unreadable(security: dict[str, Any]) -> tuple[tuple[str, ...], dict[str, str]]:
    """(report types, {type: why}) from collect_security's `security_unreadable`."""
    types, provenance = security["security_unreadable"]
    return types, json.loads(provenance["quote"]) if provenance else {}


# --- A: a partial artifact read is unreadable

def test_a_partial_artifact_read_is_unreadable_not_the_readable_copies_count() -> None:
    """Two SAST analyzer jobs, one copy readable and one HTTP 404: the type is unreadable and the message keeps the
    count. It used to count the readable copy alone (external audit, 2026-10-20)."""
    recording = _with_second_sast_job(_recording(graphql=None), {"__error__": 404})
    found = reports_from_jobs(FakeGitLab(recording), PROJECT, PIPELINE_ID, recording["json"][JOBS_PATH], "sast")
    assert isinstance(found, Unreadable)
    assert (found.job_id, found.more, found.error) == (SECOND_SAST_JOB, 0, "1 of 2 sast reports could not be read (HTTP 404)")
    assert _unreadable(_security(recording)) == (("sast",), {"sast": "1 of 2 sast reports could not be read (HTTP 404)"})


def test_a_partial_artifact_read_holds_the_decision() -> None:
    """The partial read reaches the evidence and the built-in rule holds the step (2026-10-20)."""
    recording = _with_second_sast_job(_recording(graphql=None), {"__error__": 404})
    context, _ = build_context(fetch_bundle(FakeGitLab(recording), PROJECT, 2), "entry", POLICY)
    assert context.evidence.security_unreadable == ("sast",)
    record = evaluate(context, CLEAN_ENTRY, POLICY, "entry")
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", (UNREADABLE_RULE,))


def test_a_partial_artifact_read_still_takes_the_counts_from_a_summary_that_has_the_type() -> None:
    """The source order is unchanged: with one copy unreadable, GitLab's summary (which covers every job) gives
    the counts, so the type is read through GraphQL, not held (2026-10-20)."""
    security = _security(_with_second_sast_job(_recording(), {"__error__": 404}))
    assert _unreadable(security) == ((), {})
    assert security["sast"][0]["medium"] == 1 and security["sast"][1]["source"].startswith("api /api/graphql")


def test_every_readable_copy_is_still_merged() -> None:
    """Two readable SAST copies are summed, as before (2026-10-20: the partial-read change leaves this alone)."""
    second = json.dumps({"vulnerabilities": [{"severity": "High", "name": "x", "location": {"file": "a.py"}}]})
    security = _security(_with_second_sast_job(_recording(graphql=None), second))
    assert (security["sast"][0]["medium"], security["sast"][0]["high"]) == (1, 1)
    assert security["sast"][1]["source"].endswith("gl-sast-report.json (+1 more jobs)")


# --- B: a JSON object without a vulnerabilities list is not a scanner report

@pytest.mark.parametrize("payload", ['{"version": "15.0.0"}', '{"vulnerabilities": null}', '{"vulnerabilities": {}}'])
def test_a_json_object_without_a_vulnerabilities_list_is_not_a_scanner_report(payload: str) -> None:
    """Any JSON object passed as a report and counted zero at `len(vulnerabilities or [])` (external audit,
    2026-10-20); such a copy is unreadable, so the type is held."""
    recording = _recording(graphql=None, bytes={**load_recording("mr2.json")["bytes"], SECRET_ARTIFACT: payload})
    found = reports_from_jobs(FakeGitLab(recording), PROJECT, PIPELINE_ID, recording["json"][JOBS_PATH], "secret_detection")
    assert isinstance(found, Unreadable) and found.error == NOT_A_REPORT
    assert _unreadable(_security(recording)) == (("secret_detection",), {"secret_detection": NOT_A_REPORT})


def test_a_local_copy_that_is_not_a_scanner_report_gives_no_data(tmp_path: Path) -> None:
    """The `needs: artifacts` copy is checked the same way: a non-report is no source (the next one is asked),
    never zero findings (2026-10-20)."""
    (tmp_path / "gl-sast-report.json").write_text('{"version": "15.0.0"}', encoding="utf-8")
    assert reports_from_dir(str(tmp_path), PIPELINE_ID, "sast") is None


# --- C: only GitLab's own summary can say "no such report"

def test_a_null_summary_does_not_erase_an_unreadable_artifact() -> None:
    """`securityReportSummary: null` (GitLab did not give the summary: an anonymous reader, no licence) used to
    count as "GitLab lists no such report", because any GraphQL answer did (external audit, 2026-10-20)."""
    base = load_recording("mr2.json")
    security = _security(_recording(bytes={}, graphql=_graphql(base, securityReportSummary=None)))
    types, why = _unreadable(security)
    assert types == ("sast", "secret_detection")
    assert why["sast"] == f"HTTP 404; {NO_SUMMARY}" and NO_SUMMARY in security["sast"][1]["quote"]


def test_a_present_summary_that_lists_no_such_report_is_trusted() -> None:
    """GitLab's summary object with the type's key null means the pipeline has no such report: zero findings and
    no hold, as before; since 2026-10-20 the only GraphQL answer that stands in for a failed artifact."""
    base = load_recording("mr2.json")
    summary = {**base["graphql"]["project"]["pipeline"]["securityReportSummary"], "secretDetection": None}
    security = _security(_recording(bytes={}, graphql=_graphql(base, securityReportSummary=summary)))
    assert _unreadable(security) == ((), {})
    assert security["secrets"][0] == 0
    assert security["secrets"][1]["quote"].endswith("GitLab's securityReportSummary lists no such report")


def test_an_answer_without_the_summary_key_is_read_as_before_for_old_recordings() -> None:
    """A field recording made before 2026-10-20 keeps one GraphQL answer for every query: the findings-detail
    answer, which has no `securityReportSummary` key at all (a live answer always echoes the requested field).
    It is read as "no such report", as it was, so the 14 such corpus entries replay unchanged; a null summary
    (the test above) is a different answer and holds."""
    base = load_recording("mr2.json")
    detail_answer = {"project": {"pipeline": {"securityReportFindings": base["graphql"]["project"]["pipeline"]["securityReportFindings"]}}}
    security = _security(_recording(bytes={}, graphql=detail_answer))
    assert _unreadable(security) == ((), {})
    assert "could not be read (HTTP 404); GraphQL answer has no securityReportSummary" in security["sast"][1]["quote"]


# --- D: a cut findings page, a cut job list

def test_a_cut_findings_page_leaves_the_type_unreadable_with_its_partial_counts() -> None:
    """`securityReportFindings(first: 100)` with `hasNextPage` true: the severity counts may miss findings. They
    are shown, the summary total stands, and the type is held as unreadable (external audit, 2026-10-20)."""
    security = _security(_recording(bytes={}, graphql=_cut_page(load_recording("mr2.json"))))
    types, why = _unreadable(security)
    assert types == ("sast", "secret_detection")
    assert why["sast"] == "HTTP 404; findings list is partial: 1 of 1 (page cut)"
    assert security["sast"][0]["medium"] == 1


def test_fewer_listed_findings_than_the_summary_counts_is_partial() -> None:
    """The summary says 3 SAST findings, the page lists 1: the severity split is partial and the type is held,
    where the page used to stand for the whole list (external audit, 2026-10-20)."""
    base = load_recording("mr2.json")
    summary = {**base["graphql"]["project"]["pipeline"]["securityReportSummary"], "sast": {"vulnerabilitiesCount": 3}}
    security = _security(_recording(bytes={}, graphql=_graphql(base, securityReportSummary=summary)))
    assert _unreadable(security) == (("sast",), {"sast": "HTTP 404; findings list is partial: 1 of 3"})
    assert '"vulnerabilitiesCount":3' in security["sast"][1]["quote"]


def test_partial_graphql_counts_without_a_listing_job_name_the_findings_page() -> None:
    """No job of the list produces the report (expired artifacts, a scanner the list does not show) and GraphQL's
    page is cut: the unreadable source is the page itself (2026-10-20)."""
    base = load_recording("mr2.json")
    security = _security(_recording(graphql=_cut_page(base)), _jobs_without_scanners(base))
    types, provenance = security["security_unreadable"]
    assert types == ("sast", "secret_detection")
    assert provenance["source"] == (f"pipeline #{PIPELINE_ID}: GraphQL securityReportFindings (SAST), "
                                    "GraphQL securityReportFindings (SECRET_DETECTION)")


def test_readable_artifacts_win_over_a_cut_findings_page() -> None:
    """Artifact counts come first: a cut GraphQL page does not hold a type whose report was read (2026-10-20)."""
    security = _security(_recording(graphql=_cut_page(load_recording("mr2.json"))))
    assert _unreadable(security) == ((), {})
    assert security["sast"][1]["source"] == f"pipeline #{PIPELINE_ID} job #{SAST_JOB} artifact gl-sast-report.json"


def _filler_jobs(count: int) -> list[dict[str, Any]]:
    return [{"id": 900000 + i, "name": f"shard-{i}", "stage": "test", "status": "success", "artifacts": []}
            for i in range(count)]


def test_a_job_list_that_may_be_cut_makes_every_report_type_unreadable() -> None:
    """GitLabApi.get_json follows at most 20 pages of 100: a list of 2000 jobs may be cut, and a job past the cut
    could produce any report (external audit, 2026-10-20; the same length test gitlab_context applies to its
    diff, commit and note lists)."""
    recording = _recording()
    security = _security(recording, [*recording["json"][JOBS_PATH], *_filler_jobs(LIST_CAP)])
    types, provenance = security["security_unreadable"]
    assert types == ("sast", "secret_detection", "dependency_scanning")
    assert provenance["source"] == f"pipeline #{PIPELINE_ID}: job list"
    assert json.loads(provenance["quote"]) == {ft: JOB_LIST_CUT for ft in types}


def test_a_cut_job_list_keeps_the_counts_it_could_read() -> None:
    """The listed jobs' reports are still read and shown; only the hold is added (2026-10-20)."""
    recording = _recording()
    security = _security(recording, [*recording["json"][JOBS_PATH], *_filler_jobs(LIST_CAP)])
    assert security["sast"][0]["medium"] == 1
    assert security["sast"][1]["source"] == f"pipeline #{PIPELINE_ID} job #{SAST_JOB} artifact gl-sast-report.json"


def test_a_job_list_below_the_page_limit_is_complete() -> None:
    """One job short of the cap cannot have been cut: read as before (2026-10-20)."""
    recording = _recording()
    jobs = recording["json"][JOBS_PATH]
    assert _unreadable(_security(recording, [*jobs, *_filler_jobs(LIST_CAP - len(jobs) - 1)])) == ((), {})
