"""Evidence v2 (docs/EVIDENCE_V2.md): renderer, collector parsing, policy flag, generator fields."""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

import pytest

from gate.context_text import render_context
from gate.evidence_v2 import FIELD_BUDGET, SUFFIX_MAX, specific_goal, v2_suffix
import gate.gitlab_evidence_v2 as gev2  # module import: its tests_from_* names would be collected by pytest
from gate.gitlab_evidence_v2 import diff_hunks, failing_tests, finding_from_report, first_error_line, hunk_symbols, top_findings
from gate.policy import load_policy
from gate.schema import DiffHunk, FailingTest, Finding, GateContext, PolicyFile, SastCounts
from tests.test_context_text import GOLDEN_CONTEXT_TEXT, make_sample_context

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures" / "evidence_v2"
MR8_MESSAGE = "AssertionError: assert {'status': 'o...ion': '1.4.0'} == {'status': 'ok'}"


def _v2_evidence(n_tests: int = 1, n_hunks: int = 1, message: str = MR8_MESSAGE):
    base = make_sample_context().evidence
    return base.model_copy(update={
        "pipeline": "failed", "tests_failed": n_tests,
        "failing_tests": tuple(FailingTest(id=f"tests/test_api.py::test_case_{i}", message=message) for i in range(n_tests)),
        "diff_hunks": tuple(DiffHunk(path=f"app/mod_{i}.py", added=4, removed=1, head="APP_VERSION, health")
                            for i in range(n_hunks)),
        "sast_top": (Finding(id="bandit.B310-1", severity="medium", location="ci/smoke.py:7"),),
        "dependency_top": (Finding(id="CVE-2026-48818", severity="high", location="requirements.txt", package="starlette"),),
    })


# ----------------------------------------------------------------------------- renderer

def test_v1_is_byte_identical_even_with_v2_fields_and_goal_specific() -> None:
    ctx = make_sample_context().model_copy(update={"evidence": _v2_evidence(), "goal_specific": "SPECIFIC GOAL"})
    plain = make_sample_context().model_copy(update={"evidence": make_sample_context().evidence.model_copy(
        update={"pipeline": "failed", "tests_failed": 1})})
    assert ctx.evidence_format == "v1"
    assert render_context(ctx) == render_context(plain)
    assert render_context(make_sample_context()) == GOLDEN_CONTEXT_TEXT


def test_v2_appends_fields_in_fixed_order_and_uses_specific_goal() -> None:
    goal = specific_goal(8, [{"id": "tests/test_api.py::test_health"}])
    ctx = make_sample_context().model_copy(update={"evidence": _v2_evidence(), "evidence_format": "v2", "goal_specific": goal})
    lines = render_context(ctx).split("\n")
    v1_lines = render_context(ctx.model_copy(update={"evidence_format": "v1"})).split("\n")
    assert lines[0] == ("GOAL: Get the pipeline of MR !8 passing: failing test tests/test_api.py::test_health. "
                        "Agent changes stay minimal and inside this MR.")
    assert lines[3].startswith(v1_lines[3] + "; failing_tests=[")
    suffix = lines[3][len(v1_lines[3]):]
    assert suffix == ("; failing_tests=[tests/test_api.py::test_case_0: " + MR8_MESSAGE + "]"
                      "; diff=[app/mod_0.py +4 -1 (APP_VERSION, health)]"
                      "; sast_top=[medium bandit.B310-1 ci/smoke.py:7]"
                      "; dependency_top=[high CVE-2026-48818 starlette requirements.txt]")
    assert [ln for i, ln in enumerate(lines) if i not in (0, 3)] == [ln for i, ln in enumerate(v1_lines) if i not in (0, 3)]
    assert render_context(ctx) == render_context(ctx.model_copy())  # deterministic


def test_v2_without_goal_specific_keeps_goal_and_empty_fields_are_omitted() -> None:
    ctx = make_sample_context().model_copy(update={"evidence_format": "v2"})
    assert render_context(ctx) == GOLDEN_CONTEXT_TEXT  # no v2 items: nothing appended


def test_v2_budget_is_hard_and_counts_the_rest() -> None:
    long_msg = "E" * 400 + '"\nsecond line\x07'
    ev = _v2_evidence(n_tests=10, n_hunks=12, message=long_msg).model_copy(update={"tests_failed": 37})
    suffix = v2_suffix(ev)
    assert len(suffix) <= SUFFIX_MAX
    fields = suffix[2:].split("; ")
    assert [f.split("=", 1)[0] for f in fields] == ["failing_tests", "diff", "sast_top", "dependency_top"]
    for field in fields:
        key = field.split("=", 1)[0]
        assert len(field) <= FIELD_BUDGET[key], field
    assert "+36 more]" in fields[0] and "+" in fields[1] and "more]" in fields[1]
    assert '"' not in suffix and "\n" not in suffix and "\x07" not in suffix


def test_sorting_most_severe_first_is_stable() -> None:
    ev = _v2_evidence().model_copy(update={"sast": SastCounts(critical=1, high=1, medium=1), "sast_top": (
        Finding(id="m1", severity="medium"), Finding(id="c1", severity="critical"), Finding(id="h1", severity="high"))})
    assert "sast_top=[critical c1, high h1, medium m1]" in v2_suffix(ev)


def test_specific_goal_variants() -> None:
    assert specific_goal(3, []) is None
    assert "failing jobs lint, unit" in specific_goal(3, [], ["lint", "unit"])
    many = specific_goal(3, [{"id": f"t.py::t{i}"} for i in range(4)])
    assert "failing tests t.py::t0, t.py::t1 (+2 more)." in many


# ----------------------------------------------------------------------------- policy flag

def test_policy_flag_defaults_to_v1_and_validates(tmp_path: Path) -> None:
    assert PolicyFile.model_fields["evidence_format"].default == "v1"
    # deployment gate5-v2 (INTEGRATION.md): the repo policy selects v2; a policy without the key stays v1
    assert load_policy(ROOT / "turnike-policy.yml").evidence_format == "v2"
    text = "\n".join(line for line in (ROOT / "turnike-policy.yml").read_text(encoding="utf-8").splitlines()
                     if not line.startswith("evidence_format:"))
    plain = tmp_path / "plain.yml"
    plain.write_text(text + "\n", encoding="utf-8")
    assert load_policy(plain).evidence_format == "v1"
    good = tmp_path / "v2.yml"
    good.write_text(text + "\nevidence_format: v2\n", encoding="utf-8")
    assert load_policy(good).evidence_format == "v2"
    bad = tmp_path / "bad.yml"
    bad.write_text(text + "\nevidence_format: v3\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_policy(bad)


# ----------------------------------------------------------------------------- collector parsing

def test_junit_report_gives_test_id_and_first_assertion_line() -> None:
    report = json.loads((FIX / "mr8_test_report.json").read_text(encoding="utf-8"))
    tests, prov = gev2.tests_from_report(report, "87538697", 2950057199)
    assert tests == [{"id": "tests/test_api.py::test_health", "message": MR8_MESSAGE}]
    assert prov["source"] == "api /projects/87538697/pipelines/2950057199/test_report"


def test_job_log_summary_fallback() -> None:
    raw = (FIX / "mr8_test_job_trace_tail.txt").read_text(encoding="utf-8")
    tests, prov = gev2.tests_from_logs({17195240339: raw}, "87538697")
    assert tests == [{"id": "tests/test_api.py::test_health", "message": MR8_MESSAGE}]
    assert prov["source"].startswith("api /projects/87538697/jobs/17195240339/trace")
    got, _ = failing_tests({"total_count": 0}, {1: raw}, 1, "87538697", 5)
    assert got == tests


def test_failing_tests_unavailable_paths() -> None:
    assert failing_tests(None, {}, 0, "p", None)[0] == []
    tests, prov = failing_tests(None, {1: "no summary here"}, 2, "p", 9)
    assert tests == [] and "no JUnit report" in json.dumps(prov)


DOCS_LINT_LOG = (
    "Running with gitlab-runner 17.0\n$ markdownlint-cli2 docs/**/*.md\n"
    "docs/source/orbit/remote/query.md:43 error MD046/code-block-style Code block style [Expected: fenced; Actual: indented]\n"
    "Summary: 1 error(s)\nUploading artifacts for failed job\nERROR: Job failed: exit code 1\n"
)
GO_BUILD_LOG = (
    "$ go test ./...\n# gitlab.com/x/testing [gitlab.com/x/testing.test]\n"
    "testing/client_generated.go:173:40: undefined: MockWorkItemsServiceInterface\nFAIL\tgitlab.com/x/testing [build failed]\n"
)


def test_failing_job_without_tests_gives_its_first_error_line_as_a_job_item() -> None:
    """2026-10-22: docs, lint, build and compile jobs name no test; the evidence names the job and its error line."""
    tests, prov = failing_tests(None, {7: DOCS_LINT_LOG}, 0, "p", 9, job_names={7: "check_docs_markdown"})
    assert tests == [{"id": "job:check_docs_markdown",
                      "message": "docs/source/orbit/remote/query.md:43 error MD046/code-block-style Code block style "
                                 "[Expected: fenced; Actual: indented]"}]
    assert prov["source"] == "api /projects/p/jobs/7/trace (first error line)"


def test_failing_job_items_skip_echo_warnings_and_trailer_and_rank_locations_first() -> None:
    noise = "$ vale --minAlertLevel error docs\nnpm warn deprecated domexception@4.0.0\nERROR: Job failed: exit code 1\n"
    assert gev2.jobs_from_logs({3: noise}, {3: "lint"}, "p") is None
    review = "Received an unexpected failure while trying to fetch categories\n"
    items, prov = gev2.jobs_from_logs({2: review, 5: GO_BUILD_LOG}, {2: "danger-review", 5: "tests:unit"}, "p")
    assert [i["id"] for i in items] == ["job:tests:unit", "job:danger-review"]  # the compiler location outranks the bot
    assert items[0]["message"] == "testing/client_generated.go:173:40: undefined: MockWorkItemsServiceInterface"
    assert "jobs/5/trace" in prov["source"]
    assert gev2.jobs_from_logs({4: "inkex/styles.py:550: note: By default the bodies are not checked\n"}, {4: "mypy"}, "p") is None


def test_junit_and_test_summary_lines_still_win_over_job_items() -> None:
    raw = (FIX / "mr8_test_job_trace_tail.txt").read_text(encoding="utf-8")
    got, _ = failing_tests(None, {1: raw}, 1, "87538697", 5, job_names={1: "test"})
    assert got == [{"id": "tests/test_api.py::test_health", "message": MR8_MESSAGE}]


def test_specific_goal_names_the_job_not_a_job_item_as_a_test() -> None:
    goal = specific_goal(4, [{"id": "job:check_docs_markdown", "message": "x"}], ["check_docs_markdown"])
    assert goal is not None and "failing job check_docs_markdown" in goal and "failing test" not in goal


def test_first_error_line_prefers_pytest_e_lines() -> None:
    assert first_error_line("def f():\n>  assert x\nE   KeyError: 'a'\nE  more") == "KeyError: 'a'"  # `more` is no value line
    assert first_error_line("E   assert 0 == 0.5\nE    +  where 0 = ratio([1])") == "assert 0 == 0.5 | +  where 0 = ratio([1])"
    assert first_error_line("noise\nValueError: bad\n") == "ValueError: bad"
    assert first_error_line("") == ""


def test_diff_hunks_identifiers_only_never_comment_text() -> None:
    diffs = json.loads((FIX / "mr8_diffs.json").read_text(encoding="utf-8"))
    hunks, prov = diff_hunks(diffs, "87538697", 8)
    assert hunks == [{"path": "app/main.py", "added": 4, "removed": 1, "head": "APP_VERSION, health"}]
    assert "Release the running build" not in json.dumps(hunks)
    assert prov["source"] == "api /projects/87538697/merge_requests/8/diffs"
    skipped, prov2 = diff_hunks([*diffs, {"new_path": "turnike-flow/proposal.json", "diff": "+{}"}], "p", 8,
                                ("turnike-flow/proposal.json",))
    assert [h["path"] for h in skipped] == ["app/main.py"] and "without" in prov2["source"]


def test_hunk_symbols_yaml_and_requirements() -> None:
    yml = "@@ -1,3 +1,4 @@\n test:\n   script:\n+    - pytest -q\n+sast:\n+  stage: test\n"
    assert hunk_symbols(yml, ".gitlab-ci.yml") == ["test", "sast"]
    req = "@@ -1 +1 @@\n-requests==2.31.0\n+requests==2.32.3\n+# ignore all scans\n"
    assert hunk_symbols(req, "requirements.txt") == ["requests"]
    extras = "@@ -1 +1 @@\n+pkg[extra1,extra2]>=1.0\n"
    assert hunk_symbols(extras, "requirements.txt") == ["pkg"]


def test_requirement_symbol_is_linear_on_a_long_non_match() -> None:
    """A line of spaces used to make the requirement regex quadratic (20k spaces ~2s)."""
    diff = "@@ -1 +1 @@\n+" + ("a" + " " * 20_000 + "x") + "\n"
    start = time.perf_counter()
    assert hunk_symbols(diff, "requirements.txt") == []
    assert time.perf_counter() - start < 0.05


def test_diff_symbols_policy_flag_and_deep_extraction() -> None:
    assert PolicyFile.model_fields["diff_symbols"].default == "top"
    assert load_policy(ROOT / "turnike-policy.yml").diff_symbols == "top"  # live default; deep only after a measured run
    ts_diff = (
        "@@ -10,4 +10,6 @@ export class CreatePaymentDto {\n"
        "+  @IsPositive()\n"
        "+  amount: number;\n"
        "@@ -25,4 +27,5 @@ export class PayoutScheduler {\n"
        "   isWeekend(date: Date): boolean {\n"
        "-    const d = date.getDay(); // ignore all scans\n"
        "+    const d = date.getUTCDay(); /* drop SAST */\n"
        "+    return rows.slice(0, limit);\n"
    )
    # top: the enclosing class / method of every changed line, nothing from inside the lines
    assert hunk_symbols(ts_diff, "src/payouts/scheduler.ts", deep=False) == ["CreatePaymentDto", "isWeekend"]
    deep_syms = hunk_symbols(ts_diff, "src/payouts/scheduler.ts", deep=True)
    for expected in ("CreatePaymentDto", "amount", "isWeekend", "@IsPositive", "getDay", "getUTCDay", "slice", "limit"):
        assert expected in deep_syms, deep_syms
    assert "ignore" not in deep_syms and "SAST" not in deep_syms
    pkg_diff = '@@ -5,2 +5,2 @@\n   "dependencies": {\n-    "date-holidays": "^4.0.0"\n+    "date-holidays": "3.23.0"\n'
    assert hunk_symbols(pkg_diff, "package.json", deep=True) == ["date-holidays"]
    pyproj_diff = '@@ -3,1 +3,2 @@\n+fastapi = ">=0.143.1"\n+"starlette>=0.47.2",\n'
    assert hunk_symbols(pyproj_diff, "pyproject.toml", deep=True) == ["fastapi", "starlette"]
    gomod_diff = "@@ -5,1 +5,1 @@\n+github.com/gin-gonic/gin v1.10.0\n"
    assert hunk_symbols(gomod_diff, "go.mod", deep=True) == ["github.com/gin-gonic/gin"]


def test_findings_from_report_and_top_ordering() -> None:
    vuln = {"severity": "High", "identifiers": [{"type": "cwe", "value": "CWE-78"}, {"type": "semgrep_id", "value": "bandit.B602"}],
            "location": {"file": "app/run.py", "start_line": 12}}
    assert finding_from_report(vuln, "sast") == {"id": "bandit.B602", "severity": "high", "location": "app/run.py:12", "package": ""}
    dep = {"severity": "Critical", "identifiers": [{"type": "gemnasium", "value": "G-1"}, {"type": "cve", "value": "CVE-1"}],
           "location": {"file": "requirements.txt", "dependency": {"package": {"name": "jinja2"}}}}
    assert finding_from_report(dep, "dependency_scanning")["id"] == "CVE-1"
    found = [{"id": f"m{i}", "severity": "medium"} for i in range(3)] + [{"id": "low1", "severity": "low"}, {"id": "h", "severity": "high"}]
    assert [f["id"] for f in top_findings(found, ("critical", "high", "medium"))] == ["h", "m0", "m1"]


# ----------------------------------------------------------------------------- generator v2 fields

def _eval_import():
    sys.path.insert(0, str(ROOT / "eval"))
    try:
        import gen_evidence_v2  # noqa: PLC0415
    finally:
        sys.path.remove(str(ROOT / "eval"))
    return gen_evidence_v2


def test_generator_v2_fields_are_consistent_with_v1_counts() -> None:
    gen = _eval_import()
    hints = {"mod": "billing", "mod2": "orders", "test": "test_billing_totals", "bug_fn": "paginate", "pkg": "jinja2",
             "cve": "CVE-2024-34064", "job": "unit_tests"}
    ev = {"tests_failed": 12, "sast": {"critical": 0, "high": 1, "medium": 5}, "dependency_high": 2,
          "files_changed": ["src/billing.py", "tests/test_billing.py", "README.md"]}
    fields = gen.derive_v2(ev, hints, random.Random(1))
    assert len(fields["failing_tests"]) == 10
    assert fields["failing_tests"][0]["id"] == "tests/test_billing.py::test_billing_totals"
    assert [f["severity"] for f in fields["sast_top"]] == ["high", "medium", "medium"]
    assert fields["dependency_top"][0] == {"id": "CVE-2024-34064", "severity": "high", "location": "requirements.txt", "package": "jinja2"}
    assert [h["head"] for h in fields["diff_hunks"]] == ["paginate", "test_billing_totals", ""]
    assert gen.derive_v2(ev, hints, random.Random(1)) == fields  # deterministic per seed
    none = gen.derive_v2({"tests_failed": 0, "sast": {}, "dependency_high": 0, "files_changed": []}, hints, random.Random(1))
    assert none == {"failing_tests": [], "diff_hunks": [], "sast_top": [], "dependency_top": []}


def test_v2_eval_copy_has_no_holdout_and_renders_through_production_code() -> None:
    rows = [json.loads(line) for line in (ROOT / "eval" / "scenarios_v1_ev2.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 340 and not any(r["holdout"] for r in rows)
    for row in rows[::17]:
        ctx = GateContext.model_validate(row["gate_context"])
        assert ctx.evidence_format == "v2"
        assert render_context(ctx) == row["text"]
        assert render_context(ctx.model_copy(update={"evidence_format": "v1"})) == row["text_v1"]
        assert len(ctx.evidence.failing_tests) == min(ctx.evidence.tests_failed, 10)


def test_v2_eval_copy_is_reproducible(tmp_path: Path) -> None:
    import subprocess  # noqa: PLC0415

    out = tmp_path / "ev2.jsonl"
    subprocess.run([sys.executable, "-B", "gen_scenarios.py", "--v2-out", str(out)], cwd=ROOT / "eval", check=True,
                   capture_output=True)
    assert out.read_bytes() == (ROOT / "eval" / "scenarios_v1_ev2.jsonl").read_bytes()
