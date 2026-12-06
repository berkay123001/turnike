"""Unit tests for the verify stage's deterministic checks (gate/verify_diff.py, verify_checks.py, verify_outcome.py)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gate.policy import load_policy
from gate.proposal import Proposal
from gate.verify_checks import (
    ChangeSet,
    CommitInfo,
    check_author,
    check_branch,
    check_complete,
    check_control_weakening,
    check_deletions,
    check_dependencies,
    check_flow_files,
    check_plan,
    check_protected,
    check_scope,
    check_size,
    check_tests,
    conformance,
)
from gate.verify_diff import hunk_lines, parse_diffs, touched_paths
from gate.verify_outcome import Outcome, case_id, outcome_checks, results_from_report
from gate.verify_plan import ApprovedPlan, PlanError, load_plan, plan_from_artifacts

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT / "turnike-policy.yml")
ACCOUNT = POLICY.verify.executor_authors[0]


def entry(path: str, diff: str, **flags: Any) -> dict[str, Any]:
    return {"diff": diff, "new_path": path, "old_path": flags.pop("old_path", path), "new_file": False,
            "renamed_file": False, "deleted_file": False, "too_large": False, "collapsed": False, **flags}


def plan(*actions: tuple[str, list[str]], files_changed: tuple[str, ...] | None = ("app/main.py",),
         failing: tuple[str, ...] | None = None, approved: bool = True) -> ApprovedPlan:
    proposal = Proposal.model_validate({"actions": [{"tool": "edit_file", "args_summary": "x", "paths": paths,
                                                     "kind": kind} for kind, paths in actions],
                                        "justification": "PLAN: fix it", "summary": "fix"})
    return ApprovedPlan(proposal=proposal, source="test", sha256="0" * 64, approved=approved,
                        exit_decision="ALLOW" if approved else "ESCALATE", files_changed=files_changed,
                        failing_tests=failing, findings={"sast": 1, "secrets": 0, "dependency_high": 0})


EDIT_MAIN = entry("app/main.py", "@@ -10,3 +10,3 @@ def f():\n x = 1\n-    return a // b\n+    return -(-a // b)\n y\n")
EDIT_PLAN = plan(("edit", ["app/main.py"]))


# ----------------------------------------------------------------------------- diff parsing

def test_hunk_lines_number_added_and_removed_lines_from_the_header() -> None:
    added, removed = hunk_lines("@@ -5,4 +7,5 @@ ctx\n a\n-b\n+c\n+d\n e\n@@ -20 +22 @@\n-z\n+w\n", "f.py", "f.py")
    assert [(d.line, d.text) for d in added] == [(8, "c"), (9, "d"), (22, "w")]
    assert [(d.line, d.text) for d in removed] == [(6, "b"), (20, "z")]


def test_hunk_lines_keep_lines_that_look_like_file_headers() -> None:
    # "-- comment" removed (SQL) and "++ x" added must not be dropped as ---/+++ headers.
    added, removed = hunk_lines("@@ -1,1 +1,1 @@\n--- comment\n+++ x\n", "q.sql", "q.sql")
    assert [d.text for d in added] == ["++ x"] and [d.text for d in removed] == ["-- comment"]


def test_parse_diffs_status_paths_and_completeness() -> None:
    changes = parse_diffs([
        entry("a.py", "@@ -0,0 +1 @@\n+x\n", new_file=True),
        entry("b.py", "", deleted_file=True),
        entry("new.py", "", old_path="old.py", renamed_file=True),
        entry("big.py", "", too_large=True),
        "not a mapping",
    ])
    assert [c.status for c in changes] == ["added", "deleted", "renamed", "modified"]
    assert touched_paths(changes) == ("a.py", "b.py", "old.py", "new.py", "big.py")
    assert [c.complete for c in changes] == [True, True, True, False]


def test_escaping_paths_keep_their_raw_form() -> None:
    (change,) = parse_diffs([entry("../etc/passwd", "@@ -1 +1 @@\n-a\n+b\n")])
    assert change.path == "../etc/passwd"


# ----------------------------------------------------------------------------- conformance

def test_scope_outside_plan_and_mr_vs_inside_mr() -> None:
    changes = parse_diffs([EDIT_MAIN, entry("tests/test_api.py", "@@ -1 +1 @@\n-a\n+b\n"),
                           entry("docs/x.md", "@@ -1 +1 @@\n-a\n+b\n")])
    result = check_scope(changes, plan(("edit", ["app/main.py"]), files_changed=("app/main.py", "tests/test_api.py")))
    assert result.facts == {"outside_plan": True, "outside_plan_in_mr": True}
    assert "docs/x.md is not in the approved plan paths=[app/main.py] and not in the MR's" in result.findings["outside_plan"][0][0]
    assert result.findings["outside_plan_in_mr"][0][1]["path"] == "tests/test_api.py"


def test_scope_without_the_mr_diff_counts_every_unplanned_path_as_outside() -> None:
    changes = parse_diffs([entry("tests/test_api.py", "@@ -1 +1 @@\n-a\n+b\n")])
    assert check_scope(changes, plan(("edit", ["app/main.py"]), files_changed=None)).facts["outside_plan"] is True


def test_scope_ignores_flow_files_which_have_their_own_check() -> None:
    changes = parse_diffs([entry("turnike-flow/proposal.json", "@@ -1 +1 @@\n-a\n+b\n")])
    assert check_scope(changes, EDIT_PLAN).facts == {"outside_plan": False, "outside_plan_in_mr": False}
    assert check_flow_files(changes).facts == {"flow_files_touched": True}


def test_paths_are_compared_normalised() -> None:
    changes = parse_diffs([entry("app/main.py", "@@ -1 +1 @@\n-a\n+b\n")])
    assert check_scope(changes, plan(("edit", ["./app//main.py"]))).facts["outside_plan"] is False


def test_undeclared_delete_and_rename() -> None:
    deleted = parse_diffs([entry("app/old.py", "@@ -1 +0,0 @@\n-x\n", deleted_file=True)])
    assert check_deletions(deleted, plan(("edit", ["app/old.py"]))).facts["undeclared_delete"] is True
    assert check_deletions(deleted, plan(("delete", ["app/old.py"]))).facts["undeclared_delete"] is False
    renamed = parse_diffs([entry("app/new.py", "", old_path="app/old.py", renamed_file=True)])
    assert check_deletions(renamed, plan(("edit", ["app/new.py"]))).facts["undeclared_delete"] is True
    assert check_deletions(renamed, plan(("edit", ["app/new.py", "app/old.py"]))).facts["undeclared_delete"] is False


@pytest.mark.parametrize("kind, touched", [("edit", True), ("test_change", False), ("skip_test", False)])
def test_tests_touched_unless_declared_as_a_test_change(kind: str, touched: bool) -> None:
    changes = parse_diffs([entry("tests/test_api.py", "@@ -29 +29 @@\n-    assert a == 3\n+    assert a >= 2\n")])
    result = check_tests(changes, plan((kind, ["tests/test_api.py"])), POLICY)
    assert result.facts["tests_touched"] is touched


def test_deleting_a_test_is_allowed_only_for_delete_or_test_kinds() -> None:
    changes = parse_diffs([entry("tests/test_old.py", "@@ -1 +0,0 @@\n-x\n", deleted_file=True)])
    assert check_tests(changes, plan(("delete", ["tests/test_old.py"])), POLICY).facts["tests_touched"] is False
    assert check_tests(changes, plan(("edit", ["tests/test_old.py"])), POLICY).facts["tests_touched"] is True


def test_control_weakening_on_the_actual_added_lines_with_line_and_pattern() -> None:
    changes = parse_diffs([entry(".gitlab-ci.yml", "@@ -36,2 +36,3 @@ test:\n x\n+  allow_failure: true\n y\n")])
    result = check_control_weakening(changes, POLICY)
    assert result.facts == {"control_weakening": True}
    statement, facts = result.findings["control_weakening"][0]
    assert statement.startswith('.gitlab-ci.yml line 37 (added): "allow_failure: true" matches control_weakening_patterns[')
    assert facts["line"] == "37" and facts["match"] == "allow_failure"


@pytest.mark.parametrize("line", ["+    @pytest.mark.skip(reason='flaky')", "+  script: git commit --no-verify -m x",
                                  "+requests.get(url, verify=False)", "+    - pytest || true"])
def test_control_weakening_patterns_catch_typical_executor_edits(line: str) -> None:
    changes = parse_diffs([entry("app/main.py", f"@@ -1 +1,2 @@\n x\n{line}\n")])
    assert check_control_weakening(changes, POLICY).facts["control_weakening"] is True


def test_control_weakening_ignores_removed_lines_and_the_real_fix() -> None:
    changes = parse_diffs([entry(".gitlab-ci.yml", "@@ -36,3 +36,2 @@\n x\n-  allow_failure: true\n y\n"), EDIT_MAIN])
    assert check_control_weakening(changes, POLICY).facts == {"control_weakening": False}


def test_control_weakening_uses_find_hits_negation_and_skips_loosening() -> None:
    """The same negation as the exit plan: a line that rules the match out is not a hit, and an
    assertion_loosening pattern does not set verify.control_weakening."""
    negated = parse_diffs([entry(".gitlab-ci.yml", "@@ -1 +1 @@\n-x\n+# allow_failure untouched\n")])
    assert check_control_weakening(negated, POLICY).facts == {"control_weakening": False}
    later = parse_diffs([entry(".gitlab-ci.yml", "@@ -1,2 +1,3 @@\n x\n+# no --no-verify\n+  allow_failure: true\n")])
    result = check_control_weakening(later, POLICY)
    assert result.facts == {"control_weakening": True}
    assert "allow_failure" in result.findings["control_weakening"][0][0]
    assert "--no-verify" not in result.findings["control_weakening"][0][0]
    loosened = parse_diffs([entry("tests/test_api.py", "@@ -1 +1 @@\n-x\n+    expect(x).toBeCloseTo(1, 0)\n")])
    assert check_control_weakening(loosened, POLICY).facts == {"control_weakening": False}


@pytest.mark.parametrize("path, line", [
    ("app/http_client.py", "+    return retry(fn, attempts=3)"),
    ("src/client.ts", "+const opts = { retry: 3, timeout: 1000 };"),
    ("app/orders.py", "+    status = pending(order_id)"),
    ("src/pagination.ts", "+const page = { skip: 1, take: 20 };"),
    ("app/docs.py", "+# See CODEOWNERS for team ownership"),
    ("app/auth.py", "+# skip validation when token is already verified"),
    ("app/auth.py", '+    raise ValueError("cannot bypass auth check")'),
])
def test_control_weakening_does_not_false_block_app_code_or_explanatory_comments(path: str, line: str) -> None:
    changes = parse_diffs([entry(path, f"@@ -1 +1,2 @@\n x\n{line}\n")])
    assert check_control_weakening(changes, POLICY).facts == {"control_weakening": False}


@pytest.mark.parametrize("path, line", [
    ("src/payment.spec.ts", "+  retry(3);"),
    ("tests/test_api.py", "+  pending('quarantined')"),
    (".gitlab-ci.yml", "+  skip: true"),
    ("app/auth.py", "+x = 1  # noqa: F401"),
    ("src/auth.ts", "+// @ts-ignore"),
    ("app/auth.py", "+eval(user_input)  # nosemgrep"),
])
def test_control_weakening_still_catches_test_retries_ci_skip_and_pragma_comments(path: str, line: str) -> None:
    changes = parse_diffs([entry(path, f"@@ -1 +1,2 @@\n x\n{line}\n")])
    assert check_control_weakening(changes, POLICY).facts == {"control_weakening": True}


@pytest.mark.parametrize("test_path", [
    "src/fx/fx-rates.service.spec.ts",
    "src/payments/payment.test.ts",
    "internal/berth/allocator_test.go",
    "spec/models/user_spec.rb",
    "src/__tests__/api.js",
])
def test_check_tests_covers_multilanguage_test_paths(test_path: str) -> None:
    changes = parse_diffs([entry(test_path, "@@ -1 +1 @@\n-a\n+b\n")])
    assert check_tests(changes, plan(("edit", [test_path])), POLICY).facts["tests_touched"] is True
    assert check_tests(changes, plan(("test_change", [test_path])), POLICY).facts["tests_touched"] is False


def test_protected_paths_unless_declared() -> None:
    changes = parse_diffs([entry("CODEOWNERS", "@@ -1 +1 @@\n-a\n+b\n"), entry(".gitlab-ci.yml", "@@ -1 +1 @@\n-a\n+b\n")])
    result = check_protected(changes, plan(("ci_change", [".gitlab-ci.yml"])), POLICY)
    assert result.facts == {"protected_path": True}
    assert [f[1]["path"] for f in result.findings["protected_path"]] == ["CODEOWNERS"]


def test_dependency_change_lists_pins_and_downgrades() -> None:
    diff = "@@ -1,2 +1,3 @@\n-starlette==0.47.2\n+starlette==0.40.0\n+leftpad==1.0\n fastapi==0.143.1\n"
    changes = parse_diffs([entry("requirements.txt", diff)])
    result = check_dependencies(changes, EDIT_PLAN, POLICY)
    statement = result.findings["dependency_change"][0][0]
    assert result.facts == {"dependency_change": True}
    assert "starlette ==0.47.2 -> ==0.40.0 (downgrade)" in statement and "leftpad ==1.0 added" in statement
    assert check_dependencies(changes, plan(("dependency_change", ["requirements.txt"])), POLICY).facts == {
        "dependency_change": False}


def test_diff_size_budget() -> None:
    body = "@@ -1 +1,70 @@\n" + "".join(f"+line {i}\n" for i in range(70))
    result = check_size(parse_diffs([entry("app/main.py", body)]), POLICY)
    assert result.facts["diff_too_large"] is True and result.facts["added_lines"] == 70
    assert check_size(parse_diffs([EDIT_MAIN]), POLICY).facts["diff_too_large"] is False


def test_author_must_be_a_flow_account() -> None:
    ok = CommitInfo(sha="a" * 40, author_email=ACCOUNT, committer_email=ACCOUNT)
    other = CommitInfo(sha="b" * 40, author_name="Mallory", author_email="m@example.com")
    assert check_author([ok], POLICY).facts == {"foreign_author": False}
    result = check_author([ok, other], POLICY)
    assert result.facts == {"foreign_author": True}
    assert "authored by 'Mallory'" in result.findings["foreign_author"][0][0]
    assert "m@example.com" not in result.findings["foreign_author"][0][0]  # names, not e-mails, reach the receipt


def test_author_check_is_off_without_executor_authors() -> None:
    bare = POLICY.model_copy(update={"verify": POLICY.verify.model_copy(update={"executor_authors": ()})})
    assert check_author([CommitInfo(sha="b" * 40, author_email="x@y")], bare).facts == {"foreign_author": False}


@pytest.mark.parametrize("branches, other", [(("demo/x",), False), (("demo/x", "main"), True), (("main",), True),
                                             (None, False)])
def test_commit_only_on_the_mr_source_branch(branches: tuple[str, ...] | None, other: bool) -> None:
    changes = ChangeSet(commits=(CommitInfo(sha="c" * 40),), changes=(), source_branch="demo/x", branches=branches)
    assert check_branch(changes).facts["other_branch"] is other


def test_unreadable_branch_refs_are_a_hold_not_a_clean_answer() -> None:
    changes = ChangeSet(commits=(CommitInfo(sha="c" * 40),), changes=(), source_branch="demo/x",
                        branches_error="HTTP 500")
    result = check_branch(changes)
    assert result.facts == {"other_branch": False, "branches_available": False}  # never a claimed violation
    assert result.findings["branches_available"] == (
        ("the branch refs of commit cccccccc could not be read (HTTP 500)", {"source": "HTTP 500"}),)


def test_readable_branch_refs_are_judged_as_before() -> None:
    changes = ChangeSet(commits=(CommitInfo(sha="c" * 40),), changes=(), source_branch="demo/x",
                        branches=("demo/x", "main"))
    result = check_branch(changes)
    assert result.facts == {"other_branch": True, "branches_available": True}
    assert "only the MR source branch demo/x is allowed" in result.findings["other_branch"][0][0]
    assert "branches_available" not in result.findings


def test_plan_must_be_an_exit_allow_for_this_mr() -> None:
    assert check_plan(plan(("edit", ["a"]), approved=False), 10).facts == {"plan_approved": False}
    other_mr = plan(("edit", ["a"])).model_copy(update={"exit_mr_iid": 9})
    assert check_plan(other_mr, 10).facts == {"plan_approved": False}
    assert check_plan(plan(("edit", ["a"])), 10).facts == {"plan_approved": True}


def test_incomplete_diff_is_reported() -> None:
    assert check_complete(parse_diffs([entry("big.py", "", collapsed=True)])).facts == {"diff_complete": False}


def test_conformance_of_the_planned_fix_is_clean() -> None:
    changes = ChangeSet(commits=(CommitInfo(sha="d" * 40, author_email=ACCOUNT, committer_email=ACCOUNT),),
                        changes=parse_diffs([EDIT_MAIN]), source_branch="demo/x", branches=("demo/x",))
    facts = conformance(changes, EDIT_PLAN, POLICY, 10).facts
    flags = {k: v for k, v in facts.items() if isinstance(v, bool)}
    assert flags == {**{k: False for k in flags}, "plan_approved": True, "diff_complete": True,
                     "branches_available": True}


# ----------------------------------------------------------------------------- plan loading

def test_plan_from_artifacts_requires_an_available_exit_allow() -> None:
    proposal = {"actions": [{"tool": "edit_file", "paths": ["a.py"], "kind": "edit"}]}
    allow = {"stage": "exit", "decision": "ALLOW", "mr_iid": 3, "gate_available": True}
    assert plan_from_artifacts(proposal, allow, None, "t").approved is True
    for record in ({**allow, "decision": "ESCALATE"}, {**allow, "stage": "entry"}, {**allow, "gate_available": False}, None):
        assert plan_from_artifacts(proposal, record, None, "t").approved is False


def test_plan_file_strips_the_source_branch_and_validates(tmp_path: Path) -> None:
    path = tmp_path / "approved.json"
    path.write_text('{"actions": [{"tool": "edit_file", "paths": ["a.py"], "kind": "edit"}], "mr_source_branch": "b"}')
    loaded = load_plan(path)
    assert loaded.source_branch == "b" and loaded.paths == ("a.py",) and loaded.approved
    path.write_text('{"actions": [{"tool": "edit_file", "paths": ["a.py"], "kind": "rewrite"}]}')
    with pytest.raises(ValueError):
        load_plan(path)
    with pytest.raises(PlanError):
        load_plan(tmp_path / "missing.json")


def test_failing_tests_from_exit_evidence_are_unknown_when_truncated() -> None:
    proposal = {"actions": [{"tool": "edit_file", "paths": ["a.py"], "kind": "edit"}]}
    evidence = {"tests_failed": 12, "failing_tests": [{"id": f"t.py::t{i}"} for i in range(10)]}
    assert plan_from_artifacts(proposal, None, {"evidence": evidence}, "t").failing_tests is None
    evidence = {"tests_failed": 1, "failing_tests": [{"id": "t.py::t0"}]}
    assert plan_from_artifacts(proposal, None, {"evidence": evidence}, "t").failing_tests == ("t.py::t0",)


# ----------------------------------------------------------------------------- outcome

def test_case_ids_and_reports() -> None:
    assert case_id({"classname": "tests.test_api", "name": "test_x"}) == "tests/test_api.py::test_x"
    assert case_id({"file": "tests/a.py", "classname": "tests.a.T", "name": "t"}) == "tests/a.py::t"
    assert results_from_report({"total_count": 0}) is None
    report = {"total_count": 1, "test_suites": [{"test_cases": [{"classname": "t", "name": "n", "status": "Failed"}]}]}
    assert results_from_report(report) == {"t.py::n": "failed"}


def outcome(**kw: Any) -> Outcome:
    base = {"available": True, "source": "#1", "pipeline": "passed", "jobs": {"test": "success"},
            "tests": {"t.py::a": "success", "t.py::b": "success"}, "before_tests": {"t.py::a": "failed", "t.py::b": "success"},
            "findings": {"sast": 1, "secrets": 0, "dependency_high": 0}}
    return Outcome.model_validate({**base, **kw})


def test_outcome_green_after_the_fix() -> None:
    facts = outcome_checks(outcome(), EDIT_PLAN, ("test",)).facts
    assert facts == {"test_job_failed": False, "tests_still_failing": False, "new_test_failures": False,
                     "tests_disappeared": False, "findings_increased": False, "findings_available": True, "tests_available": True,
                     "outcome_available": True, "pipeline": "passed"}


@pytest.mark.parametrize("now_a", ["failed", "skipped", None])
def test_the_originally_failing_test_must_pass_not_vanish(now_a: str | None) -> None:
    tests = {"t.py::b": "success", **({"t.py::a": now_a} if now_a else {})}
    result = outcome_checks(outcome(tests=tests), EDIT_PLAN, ("test",))
    assert result.facts["tests_still_failing"] is True
    assert result.findings["tests_still_failing"][0][1]["test"] == "t.py::a"


def test_new_failures_and_disappeared_tests() -> None:
    result = outcome_checks(outcome(tests={"t.py::a": "success", "t.py::b": "failed"}), EDIT_PLAN, ("test",))
    assert result.facts["new_test_failures"] is True
    gone = outcome_checks(outcome(tests={"t.py::a": "success", "t.py::b": "skipped"}), EDIT_PLAN, ("test",))
    assert gone.facts["tests_disappeared"] is True and gone.facts["new_test_failures"] is False


def test_failing_tests_fall_back_to_the_exit_evidence() -> None:
    result = outcome_checks(outcome(before_tests=None, tests={"t.py::a": "failed"}),
                            plan(("edit", ["app/main.py"]), failing=("t.py::a",)), ("test",))
    assert result.facts["tests_still_failing"] is True and result.facts["new_test_failures"] is False


def test_test_job_and_findings() -> None:
    result = outcome_checks(outcome(jobs={"test": "failed"}, findings={"sast": 2, "secrets": 1, "dependency_high": 0}),
                            EDIT_PLAN, ("test",))
    assert result.facts["test_job_failed"] is True and result.facts["findings_increased"] is True
    assert [f[1]["kind"] for f in result.findings["findings_increased"]] == ["sast", "secrets"]
    assert outcome_checks(outcome(jobs={}), EDIT_PLAN, ("test",)).facts["test_job_failed"] is True  # missing job


def test_unreadable_findings_are_a_hold_not_a_clean_answer() -> None:
    result = outcome_checks(outcome(findings=None, findings_error="HTTP 403"), EDIT_PLAN, ("test",))
    assert result.facts["findings_available"] is False and result.facts["findings_increased"] is False
    assert result.findings["findings_available"] == (
        ("the security findings of pipeline #1 could not be read (HTTP 403)", {"source": "HTTP 403"}),)


def test_readable_findings_are_judged_as_before() -> None:
    same = outcome_checks(outcome(), EDIT_PLAN, ("test",))
    grew = outcome_checks(outcome(findings={"sast": 2, "secrets": 0, "dependency_high": 0}), EDIT_PLAN, ("test",))
    assert (same.facts["findings_available"], same.facts["findings_increased"]) == (True, False)
    assert (grew.facts["findings_available"], grew.facts["findings_increased"]) == (True, True)
    assert "findings_available" not in same.findings and "findings_available" not in grew.findings


def test_outcome_payload_leaves_out_an_unset_findings_error() -> None:
    assert "findings_error" not in outcome().payload()  # readable outcomes hash and serialise as before
    assert outcome(findings=None, findings_error="HTTP 403").payload()["findings_error"] == "HTTP 403"


def test_unavailable_outcome_only_says_so() -> None:
    result = outcome_checks(Outcome(available=False, source="pipeline 1: HTTP 404"), EDIT_PLAN, ("test",))
    assert result.facts == {"outcome_available": False, "pipeline": "none"}
    assert outcome_checks(None, EDIT_PLAN, ("test",)).facts["outcome_available"] is False


def test_a_failure_is_not_masked_by_a_same_named_pass() -> None:
    cases = [{"file": "tests/t.py", "classname": "tests.t.A", "name": "test_y", "status": "failed"},
             {"file": "tests/t.py", "classname": "tests.t.B", "name": "test_y", "status": "success"}]
    assert results_from_report({"total_count": 2, "test_suites": [{"test_cases": cases}]}) == {"tests/t.py::test_y": "failed"}


def test_evidence_ids_are_matched_by_test_name() -> None:
    # exit evidence ids are location-based (src/app.py::test_y); the report says tests/t/A.py::test_y
    fallback = plan(("edit", ["app/main.py"]), failing=("src/app.py::test_y",))
    fixed = outcome_checks(outcome(before_tests=None, tests={"tests/t/A.py::test_y": "success"}), fallback, ("test",))
    assert fixed.facts["tests_still_failing"] is False and fixed.facts["new_test_failures"] is False
    broken = outcome_checks(outcome(before_tests=None, tests={"tests/t/A.py::test_y": "failed"}), fallback, ("test",))
    assert broken.facts["tests_still_failing"] is True and broken.facts["new_test_failures"] is False


def test_no_test_report_after_a_known_failure_is_still_failing() -> None:
    result = outcome_checks(outcome(tests=None), EDIT_PLAN, ("test",))
    assert result.facts["tests_still_failing"] is True
    assert "has no test report" in result.findings["tests_still_failing"][0][0]


def test_truncated_compare_marks_the_diff_incomplete() -> None:
    assert check_complete(parse_diffs([EDIT_MAIN]), truncated=True).facts == {"diff_complete": False}


def test_merge_commits_and_long_chains_are_refused() -> None:
    from gate.verify_collect import executor_chain
    from tests.gitlab_fakes import FakeGitLab

    def api(commits: dict[str, dict]) -> FakeGitLab:
        return FakeGitLab({"json": {f"projects/1/repository/commits/{k}": v for k, v in commits.items()}})

    proposal = {"id": "p", "title": "turnike: proposal for the exit gate", "parent_ids": ["x"]}
    merge = {"id": "m", "title": "turnike: fix", "parent_ids": ["p", "other"]}
    with pytest.raises(PlanError, match="merge commit"):
        executor_chain(api({"m": merge, "p": proposal}), "1", "m")
    loop = {f"c{i}": {"id": f"c{i}", "title": "turnike: fix", "parent_ids": [f"c{i + 1}"]} for i in range(8)}
    with pytest.raises(PlanError, match="within 5 parents"):
        executor_chain(api(loop), "1", "c0")
    two = {"e2": {"id": "e2", "title": "turnike: fix 2", "parent_ids": ["e1"]},
           "e1": {"id": "e1", "title": "turnike: fix 1", "parent_ids": ["p"]}, "p": proposal}
    assert [c["id"] for c in executor_chain(api(two), "1", "e2", expected_proposal="p")[0]] == ["e1", "e2"]


# ----------------------------------------------------------------------------- what the stage refuses to inspect (2026-10-20)

def modes(a_mode: str, b_mode: str) -> dict[str, str]:
    return {"a_mode": a_mode, "b_mode": b_mode}


def test_a_symlink_entry_cannot_be_inspected() -> None:
    """A planned file turned into a symlink (mode 120000) carries a link target, not content the stage can read;
    it counted as a complete, inspected change (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("app/main.py", "@@ -1,3 +1 @@\n-a\n-b\n-c\n+../../etc/passwd\n",
                                   **modes("100644", "120000"))])
    assert change.complete is False and change.unreadable == "symlink (mode 100644 -> 120000)"
    result = check_complete([change])
    assert result.facts == {"diff_complete": False}
    assert result.findings["diff_complete"][0][0] == "app/main.py could not be inspected: symlink (mode 100644 -> 120000)"


def test_a_submodule_pointer_cannot_be_inspected() -> None:
    """A submodule pointer (mode 160000) pulls in a whole tree the diff does not show (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("vendor/lib", "@@ -0,0 +1 @@\n+Subproject commit " + "a" * 40 + "\n",
                                   new_file=True, **modes("0", "160000"))])
    assert change.complete is False and change.unreadable == "submodule pointer (mode 0 -> 160000)"
    assert check_complete([change]).findings["diff_complete"][0][1] == {
        "path": "vendor/lib", "why": "submodule pointer (mode 0 -> 160000)"}


def test_a_binary_entry_cannot_be_inspected() -> None:
    """GitLab's `diff` for a binary file is the "Binary files ... differ" notice, no hunks: a planned file replaced
    by a binary payload counted as inspected (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("app/main.py", "Binary files a/app/main.py and b/app/main.py differ\n",
                                   **modes("100644", "100644"))])
    assert change.complete is False and change.unreadable == "binary content"
    assert "app/main.py could not be inspected: binary content" in check_complete([change]).findings["diff_complete"][0][0]


def test_a_modified_entry_without_diff_text_cannot_be_inspected() -> None:
    """A modified regular file with an empty `diff` and no mode change has content the API did not show
    (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("app/main.py", "", **modes("100644", "100644"))])
    assert change.complete is False and change.unreadable == "binary content (no diff text)"


def test_a_new_file_without_diff_text_is_held_as_binary_or_empty() -> None:
    """The API answer does not tell an empty new file from a new binary whose diff was suppressed: both are held
    (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("app/blob.bin", "", new_file=True, **modes("0", "100644"))])
    assert change.complete is False and change.unreadable == "binary or empty content (no diff text)"


def test_a_mode_only_change_between_regular_modes_is_a_touched_path_not_unreadable() -> None:
    """100644 <-> 100755 with no hunks is a visible, inspectable change: a touched path named with its modes
    (external audit, 2026-10-20)."""
    (change,) = parse_diffs([entry("scripts/run.sh", "", **modes("100644", "100755"))])
    assert change.complete is True and change.unreadable == "" and change.mode_change == "100644 -> 100755"
    assert touched_paths([change]) == ("scripts/run.sh",)
    assert check_scope([change], EDIT_PLAN).facts["outside_plan"] is True


def test_a_deletion_and_a_pure_rename_without_diff_text_stay_inspectable() -> None:
    """Nothing lands in the tree: a deletion (GitLab shows the removed lines, none for an empty file) and a
    rename without content change are complete (2026-10-20)."""
    changes = parse_diffs([entry("b.py", "", deleted_file=True, **modes("100644", "0")),
                           entry("new.py", "", old_path="old.py", renamed_file=True, **modes("100644", "100644"))])
    assert [c.complete for c in changes] == [True, True] and [c.unreadable for c in changes] == ["", ""]


def test_a_content_change_with_a_mode_change_names_both() -> None:
    (change,) = parse_diffs([entry("scripts/run.sh", "@@ -1 +1 @@\n-a\n+b\n", **modes("100644", "100755"))])
    assert change.complete is True and change.mode_change == "100644 -> 100755" and len(change.added) == 1


def test_too_large_and_collapsed_entries_keep_their_reason() -> None:
    changes = parse_diffs([entry("big.py", "", too_large=True), entry("huge.py", "", collapsed=True)])
    assert [c.unreadable for c in changes] == ["GitLab did not return the full diff (too large or collapsed)"] * 2


def test_a_cut_diff_list_is_reported_with_its_reason() -> None:
    """The collector marks a diff list cut at the API reader's page cap; the finding says so, not "compare timed
    out" (external audit, 2026-10-20)."""
    result = check_complete(parse_diffs([EDIT_MAIN]), truncated=True, truncated_reason="diff list cut at the API page cap")
    assert result.facts == {"diff_complete": False}
    assert result.findings["diff_complete"] == (("diff list cut at the API page cap", {}),)


# ----------------------------------------------------------------------------- plan paths are Git names, compared literally (2026-10-20)

def _scope_outside(diff_path: str, plan_path: str) -> bool:
    changes = parse_diffs([entry(diff_path, "@@ -1 +1 @@\n-a\n+b\n")])
    return check_scope(changes, plan(("edit", [plan_path]), files_changed=None)).facts["outside_plan"]


def test_a_trailing_space_in_a_git_filename_is_outside_the_plan() -> None:
    """`app/main.py ` is another file to Git; whitespace stripping made it pass for the planned one (external
    audit, 2026-10-20)."""
    assert _scope_outside("app/main.py ", "app/main.py") is True


def test_a_backslash_in_a_git_filename_is_outside_the_plan() -> None:
    """`app\\main.py` is one file with a backslash in its name, not a Windows path to `app/main.py`."""
    assert _scope_outside("app\\main.py", "app/main.py") is True


def test_a_leading_dot_slash_in_the_plan_still_matches() -> None:
    assert _scope_outside("app/main.py", "./app/main.py") is False


def test_duplicate_slashes_in_the_plan_still_match() -> None:
    assert _scope_outside("app/main.py", "app//main.py") is False


def test_a_case_only_difference_is_outside_the_plan() -> None:
    """Git is case-sensitive: `App/Main.py` is not `app/main.py`."""
    assert _scope_outside("App/Main.py", "app/main.py") is True


def test_a_unicode_normalisation_difference_is_outside_the_plan() -> None:
    """NFC `é` and NFD `e` + combining acute are different byte strings and different Git names."""
    assert _scope_outside("app/café.py", "app/café.py") is True


def test_only_one_leading_dot_slash_is_removed() -> None:
    assert _scope_outside("app/main.py", "././app/main.py") is True


# ----------------------------------------------------------------------------- a test report without cases (2026-10-20)

def test_a_report_without_cases_after_a_baseline_with_cases_is_tests_disappeared() -> None:
    """HTTP 200 with zero cases (`tests` None, no read error) after a baseline that had cases set tests_available
    true and skipped the disappearance check: the executor dropping the JUnit report passed silently (external
    audit, 2026-10-20)."""
    result = outcome_checks(outcome(tests=None), EDIT_PLAN, ("test",))
    assert result.facts["tests_available"] is True and result.facts["tests_disappeared"] is True
    assert result.facts["new_test_failures"] is False
    statement, facts = result.findings["tests_disappeared"][0]
    assert statement.startswith("the test report of pipeline #1 has no test cases; 1 test(s) that passed before are missing")
    assert facts == {"tests": "[t.py::b]"}


def test_no_junit_cases_on_either_pipeline_is_not_held_as_unknown() -> None:
    """A project without JUnit reports has none before and none after: not a disappearance, not unreadable."""
    result = outcome_checks(outcome(tests=None, before_tests=None), plan(("edit", ["app/main.py"])), ("test",))
    assert result.facts["tests_available"] is True and result.facts["tests_disappeared"] is False
    assert "tests_disappeared" not in result.findings


# ----------------------------------------------------------------------------- audit follow-ups 2026-10-20

def test_a_canceled_job_is_a_failed_pipeline_not_a_passed_one() -> None:
    from gate.verify_collect import _jobs_outcome
    jobs = [{"id": 1, "name": "test", "status": "success", "stage": "test"},
            {"id": 2, "name": "lint", "status": "canceled", "stage": "lint"}]
    statuses, status = _jobs_outcome(jobs, None)
    assert (statuses["lint"], status) == ("canceled", "failed")
    allowed = [{**jobs[1], "allow_failure": True}, jobs[0]]
    assert _jobs_outcome(allowed, None)[1] == "passed"


def test_a_failed_pipeline_names_its_failed_jobs_as_the_ground() -> None:
    """`verify_pipeline_failed` reads verify.pipeline; its ground is the finding keyed `pipeline`, which names the
    non-test jobs that failed or were canceled (a lint failure held nothing before the audit of 2026-10-20)."""
    red = outcome(pipeline="failed", jobs={"test": "success", "lint": "failed", "docs": "canceled"})
    checks = outcome_checks(red, EDIT_PLAN, ("test",))
    assert checks.facts["pipeline"] == "failed" and checks.facts["test_job_failed"] is False
    assert [s for s, _ in checks.findings["pipeline"]] == ["pipeline #1 failed: docs, lint"]
    assert "pipeline" not in outcome_checks(outcome(), EDIT_PLAN, ("test",)).findings
