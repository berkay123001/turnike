"""Outcome checks: what the MR pipeline of the executor's commit says (no model).

Input is an `Outcome` (gate/verify_collect.py builds it from the API in CI; tests and replays load it
from JSON). Facts:

* `test_job_failed`: a job named in `verify.test_jobs` did not succeed (or did not run);
* `tests_still_failing`: a test that failed before the change (the exit pipeline's JUnit report, else the
  exit evidence's failing tests, matched by test name) did not pass now: failed, errored, skipped, gone,
  or the pipeline has no test report at all;
* `new_test_failures`: a test fails now that did not fail before;
* `tests_disappeared`: a test that passed before is now skipped or missing (needs the before report). A
  report that answers with no test case at all (HTTP 200, `tests` None, no read error) after a baseline that
  had cases is this fact for every test that passed before, not a silent skip (external audit, 2026-10-20);
  without cases on either side (a project with no JUnit report) nothing is flagged and `tests_available`
  stays true;
* `findings_increased`: SAST (critical+high+medium), secret or dependency (critical+high) counts grew;
* `findings_available`: false when the scanner counts could not be read (`Outcome.findings_error`), so an
  unread count is never taken for "did not grow";
* `tests_available`: false when the JUnit report could not be read (`Outcome.tests_error`).

`outcome_available` is false when the pipeline could not be read; the other facts then flag nothing.
"""
from __future__ import annotations

from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict

from gate.evidence_v2 import classname_path
from gate.verify_checks import CheckResult, Finding, listing
from gate.verify_plan import ApprovedPlan

FAILED = frozenset({"failed", "error"})
STATUS_RANK = {"success": 1, "skipped": 2, "failed": 3, "error": 3}
FINDING_KEYS = ("sast", "secrets", "dependency_high")


class Outcome(BaseModel):
    """The executor commit's pipeline as the verify stage sees it (JSON-serialisable for replays)."""

    model_config = ConfigDict(frozen=True)

    available: bool = False
    source: str = ""
    pipeline: str = "none"
    jobs: dict[str, str] = {}
    tests: dict[str, str] | None = None
    before_tests: dict[str, str] | None = None
    findings: dict[str, int] | None = None
    findings_error: str | None = None  # why `findings` could not be read (None: read, or not asked)
    tests_error: str | None = None  # why `tests` (the JUnit report) could not be read (None: read, or not asked)

    def payload(self) -> dict[str, Any]:
        """JSON form for the bundle and the input hash; without an unset `findings_error` / `tests_error`, so
        readable outcomes serialise and hash as before."""
        unset = {k for k in ("findings_error", "tests_error") if getattr(self, k) is None}
        return self.model_dump(exclude=unset or None)


def case_id(case: Mapping[str, Any]) -> str:
    """`path::name` from a JUnit case: `file` when GitLab has it, else the dotted classname as a path."""
    name = str(case.get("name") or "")
    path = str(case.get("file") or "")
    if not path:
        path = classname_path(str(case.get("classname") or ""))
    return f"{path}::{name}" if path else name


def results_from_report(report: Mapping[str, Any] | None) -> dict[str, str] | None:
    """{test id: status} from a GitLab pipeline test report; None without any test case. Two cases with the
    same id (same test name in two classes of one file) keep the worse status, so a failure is never masked."""
    if not report or int(report.get("total_count") or 0) <= 0:
        return None
    results: dict[str, str] = {}  # local accumulator
    for suite in report.get("test_suites") or ():
        for case in suite.get("test_cases") or ():
            tid, status = case_id(case), str(case.get("status") or "").lower()
            if _rank(status) >= _rank(results.get(tid)):
                results[tid] = status
    return results


def _rank(status: str | None) -> int:
    """failed/error/unknown > skipped > success > absent."""
    return 0 if status is None else STATUS_RANK.get(status, 3)


def _name(tid: str) -> str:
    return tid.rsplit("::", 1)[-1]


def _failing(tests: Mapping[str, str]) -> set[str]:
    return {tid for tid, status in tests.items() if status in FAILED}


def _test_jobs(outcome: Outcome, names: tuple[str, ...]) -> list[Finding]:
    bad = [(name, outcome.jobs.get(name, "missing")) for name in names if outcome.jobs.get(name) != "success"]
    return [(f"job {name} is {status} in pipeline {outcome.source}", {"job": name, "status": status})
            for name, status in bad]


def _pipeline_failed(outcome: Outcome) -> list[Finding]:
    """The ground of `verify_pipeline_failed` (`verify.pipeline == 'failed'`): which non-gate jobs failed or were
    canceled, so the receipt names them (a job outside `verify.test_jobs`, e.g. lint, held nothing before the
    external audit of 2026-10-20)."""
    if outcome.pipeline != "failed":
        return []
    bad = sorted(name for name, status in outcome.jobs.items() if status in ("failed", "canceled"))
    shown = ", ".join(bad[:6]) + (f" (+{len(bad) - 6} more)" if len(bad) > 6 else "")
    return [(f"pipeline {outcome.source} failed: {shown or 'a job did not succeed'}", {"jobs": shown})]


def _before_failing(outcome: Outcome, plan: ApprovedPlan) -> tuple[set[str] | None, bool]:
    """(ids that failed before, loose): loose = the ids come from the exit evidence, whose id convention can
    differ from the report's (location-based path), so they are matched by test name."""
    if outcome.before_tests is not None:
        return _failing(outcome.before_tests), False
    return (set(plan.failing_tests), True) if plan.failing_tests is not None else (None, False)


def _status(now: Mapping[str, str], tid: str, loose: bool) -> str:
    if tid in now:
        return now[tid]
    same = [status for t, status in now.items() if loose and _name(t) == _name(tid)]
    return max(same, key=_rank) if same else "missing"


def _still_failing(now: Mapping[str, str] | None, before: set[str], loose: bool) -> list[Finding]:
    if now is None:
        return [(f"{len(before)} test(s) failed before and the executor commit's pipeline has no test report",
                 {"tests": listing(sorted(before))})] if before else []
    stuck = sorted((t, _status(now, t, loose)) for t in before)
    return [(f"{t} failed before the change and is {status} now", {"test": t, "status": status})
            for t, status in stuck if status != "success"]


def _new_failures(now: Mapping[str, str], before: set[str] | None, loose: bool) -> list[Finding]:
    if before is None:
        return []
    known = {_name(t) for t in before} if loose else before
    fresh = sorted(t for t in _failing(now) if (_name(t) if loose else t) not in known)
    if not fresh:
        return []
    return [(f"{len(fresh)} test(s) fail now that did not fail before: {listing(fresh, 4)}",
             {"tests": listing(fresh)})]


def _disappeared(outcome: Outcome) -> list[Finding]:
    """Passing tests of the baseline that are skipped or missing now; with a report that has no cases at all,
    every one of them is missing and the statement says so."""
    before_tests, now = outcome.before_tests, outcome.tests or {}
    if before_tests is None:
        return []
    gone = sorted(t for t, status in before_tests.items() if status == "success"
                  and now.get(t, "missing") in ("skipped", "missing"))
    if not gone:
        return []
    if outcome.tests is None:
        return [(f"the test report of pipeline {outcome.source} has no test cases; {len(gone)} test(s) that passed "
                 f"before are missing: {listing(gone, 4)}", {"tests": listing(gone)})]
    return [(f"{len(gone)} test(s) that passed before are skipped or missing now: {listing(gone, 4)}",
             {"tests": listing(gone)})]


def _tests_known(outcome: Outcome) -> bool:
    """Whether the report can be judged: it has cases, or it was read (no error) with none while the baseline had
    some (then every baseline test is missing). None on either side is a project without JUnit reports."""
    return outcome.tests is not None or (outcome.tests_error is None and bool(outcome.before_tests))


def _findings(now: Mapping[str, int] | None, before: Mapping[str, int] | None) -> list[Finding]:
    if now is None or before is None:
        return []
    grew = [k for k in FINDING_KEYS if int(now.get(k) or 0) > int(before.get(k) or 0)]
    return [(f"{k} findings rose from {int(before.get(k) or 0)} to {int(now.get(k) or 0)}",
             {"kind": k, "before": str(int(before.get(k) or 0)), "now": str(int(now.get(k) or 0))}) for k in grew]


def _tests_read(outcome: Outcome) -> CheckResult:
    """`tests_available` false when the JUnit report could not be read: never "no new failures"."""
    if outcome.tests_error is None:
        return CheckResult({"tests_available": True})
    found = ((f"the test report of pipeline {outcome.source} could not be read ({outcome.tests_error})",
              {"source": outcome.tests_error}),)
    return CheckResult({"tests_available": False}, {"tests_available": found})


def _findings_read(outcome: Outcome) -> CheckResult:
    if outcome.findings_error is None:
        return CheckResult({"findings_available": True})
    found = ((f"the security findings of pipeline {outcome.source} could not be read ({outcome.findings_error})",
              {"source": outcome.findings_error}),)
    return CheckResult({"findings_available": False}, {"findings_available": found})


def _flagged(**found: list[Finding]) -> CheckResult:
    return CheckResult({k: bool(v) for k, v in found.items()}, {k: tuple(v) for k, v in found.items() if v})


def outcome_checks(outcome: Outcome | None, plan: ApprovedPlan, test_jobs: tuple[str, ...]) -> CheckResult:
    """Outcome facts and findings; an unavailable outcome only sets `outcome_available` false."""
    if outcome is None or not outcome.available:
        reason = (outcome.source if outcome is not None and outcome.source else "no pipeline data")
        return CheckResult({"outcome_available": False, "pipeline": "none"},
                           {"outcome_available": ((f"the pipeline of the executor commit could not be read ({reason})",
                                                   {"source": reason}),)})
    now = outcome.tests or {}
    before, loose = _before_failing(outcome, plan)
    tests_known = _tests_known(outcome)
    result = _flagged(
        pipeline=_pipeline_failed(outcome),
        test_job_failed=_test_jobs(outcome, test_jobs),
        tests_still_failing=_still_failing(outcome.tests, before, loose) if before else [],
        new_test_failures=_new_failures(now, before, loose) if tests_known else [],
        tests_disappeared=_disappeared(outcome) if tests_known else [],
        findings_increased=_findings(outcome.findings, plan.findings),
    )
    read, tests_read = _findings_read(outcome), _tests_read(outcome)
    return CheckResult({**result.facts, **read.facts, **tests_read.facts, "outcome_available": True,
                        "pipeline": outcome.pipeline},
                       {**result.findings, **read.findings, **tests_read.findings})
