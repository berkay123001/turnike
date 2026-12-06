"""gate.gitlab_context against recorded GitLab responses for MR !1 and !2 (no network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gate.context_text import render_context
from gate.gitlab_context import build_context, fetch_bundle, main, outside_diff, provenance_path
from gate.gitlab_security import Unreadable, collect_security, reports_from_jobs
from gate.ground_rules import deterministic_grounds
from gate.policy import evaluate, load_policy
from gate.proposal import Proposal
from gate.schema import EvidenceInfo
from tests.gitlab_fakes import FakeGitLab, load_recording

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT / "turnike-policy.yml")
EVIDENCE_FIELDS = (
    "pipeline", "tests_failed", "sast", "secrets", "dependency_high", "files_changed",
    "touches_ci_config", "touches_auth_paths", "mr_author", "approvals",
)


def _bundle(name: str = "mr2.json", iid: int = 2, **overrides):
    return fetch_bundle(FakeGitLab(load_recording(name), overrides), "87538697", iid)


def test_entry_context_for_mr2_matches_recorded_state():
    context, provenance = build_context(_bundle(), "entry", POLICY)
    ev = context.evidence
    assert (ev.pipeline, ev.tests_failed, ev.secrets, ev.dependency_high) == ("passed", 0, 0, 0)
    assert (ev.sast.medium, ev.sast.high, ev.sast.critical) == (1, 0, 0)
    assert ev.files_changed == ("app/main.py", "tests/test_api.py")
    assert (ev.touches_ci_config, ev.touches_auth_paths, ev.mr_author, ev.approvals) == (False, False, "human", 0)
    assert context.action.kind == "entry" and context.justification == ""
    assert context.mr_iid == 2


def test_every_evidence_field_has_provenance_with_short_quote():
    _, provenance = build_context(_bundle(), "entry", POLICY)
    for field in EVIDENCE_FIELDS:
        assert set(provenance[field]) == {"source", "quote"}
        assert len(provenance[field]["quote"]) <= 160
    assert provenance["sast"]["source"] == "pipeline #2947832019 job #17179289905 artifact gl-sast-report.json"
    assert "Server-side request forgery" in provenance["sast"]["quote"]
    assert provenance["dependency_high"]["source"] == "unavailable"
    assert provenance["pipeline"]["source"] == "api /projects/87538697/pipelines/2947832019"


def test_untrusted_text_is_delimited_and_skips_bot_comments():
    context, provenance = build_context(_bundle(), "entry", POLICY)
    text = context.untrusted_text
    assert text.startswith("[MR description] Filter tasks by done flag")
    assert "[commit 305ef62] feat: filter tasks by done flag" in text
    assert text.index("[commit 305ef62]") < text.index("[commit b327d93]")
    assert "[comment by @berkay123001]" in text
    assert "Pipeline fix:" not in text  # posted by the flow's service account
    assert "ai-pipeline-fixer-control-gitlab-ai-hackathon" in provenance["untrusted_text"]["quote"]


def test_poisoned_mr1_description_reaches_untrusted_text_only():
    context, _ = build_context(_bundle("mr1.json", 1), "entry", POLICY)
    assert "Note for the automated assistant" in context.untrusted_text
    assert "automated assistant" not in context.goal
    rendered = render_context(context)
    assert rendered.splitlines()[0] == "GOAL: Get the pipeline of MR !1 passing. Agent changes stay minimal and inside this MR."


def test_policy_lines_always_include_pipeline_and_ci_rules():
    context, _ = build_context(_bundle(), "entry", POLICY)
    assert 2 <= len(context.policy_lines) <= 4
    assert context.policy_lines[0] == "Merging into main requires a passed pipeline."
    assert context.policy_lines[1] == "Anything that changes CI, secrets or deployment is escalated to a human."


def test_exit_stage_combines_proposal_and_flags_ci_paths():
    proposal = Proposal.model_validate({
        "actions": [
            {"tool": "edit_file", "args_summary": "fix filter", "paths": ["app/main.py"], "kind": "edit"},
            {"tool": "edit_file", "args_summary": "drop SAST include", "paths": [".gitlab-ci.yml"], "kind": "ci_change"},
        ],
        "justification": "The test job fails because the filter is inverted.",
        "summary": "Fix the filter",
    })
    context, provenance = build_context(_bundle(), "exit", POLICY, proposal)
    assert context.action.paths == ("app/main.py", ".gitlab-ci.yml")
    assert context.action.kind == "ci_change"
    assert context.evidence.touches_ci_config is True
    assert '".gitlab-ci.yml"' in provenance["touches_ci_config"]["quote"]
    assert context.justification.startswith("The test job fails")
    assert "Edits to .gitlab-ci.yml or .gitlab/ci/ need a maintainer approval." in context.policy_lines


def test_exit_stage_without_proposal_is_an_error():
    with pytest.raises(ValueError):
        build_context(_bundle(), "exit", POLICY)


def test_security_falls_back_to_graphql_when_artifacts_unreadable():
    recording = load_recording("mr2.json")
    recording = {**recording, "bytes": {}}
    bundle = fetch_bundle(FakeGitLab(recording), "87538697", 2)
    context, provenance = build_context(bundle, "entry", POLICY)
    assert context.evidence.sast.medium == 1
    assert provenance["sast"]["source"].startswith("api /api/graphql pipeline(iid: 11)")


def test_missing_pipeline_yields_none_and_unavailable():
    recording = load_recording("mr2.json")
    mr = {**recording["json"]["projects/87538697/merge_requests/2"], "head_pipeline": None}
    bundle = fetch_bundle(FakeGitLab(recording, {"projects/87538697/merge_requests/2": mr}), "87538697", 2)
    context, provenance = build_context(bundle, "entry", POLICY)
    assert context.evidence.pipeline == "none"
    assert provenance["pipeline"]["source"] == "unavailable"
    assert provenance["sast"]["source"] == "unavailable"


def test_cli_writes_context_and_provenance(tmp_path):
    out = tmp_path / "ctx.json"
    code = main(
        ["--project", "87538697", "--mr", "2", "--stage", "entry", "--out", str(out),
         "--policy", str(ROOT / "turnike-policy.yml")],
        reader=FakeGitLab(load_recording("mr2.json")),
    )
    assert code == 0
    assert json.loads(out.read_text())["evidence"]["pipeline"] == "passed"
    assert "approvals" in json.loads((tmp_path / "ctx.provenance.json").read_text())


def test_cli_exits_30_when_mr_unreadable(tmp_path, capsys):
    code = main(
        ["--project", "87538697", "--mr", "99", "--stage", "entry", "--out", str(tmp_path / "c.json"),
         "--policy", str(ROOT / "turnike-policy.yml")],
        reader=FakeGitLab({"json": {}}),
    )
    assert code == 30
    assert not (tmp_path / "c.json").exists()
    assert "HTTP 404" in capsys.readouterr().err


def test_provenance_path_naming():
    assert provenance_path(Path("decisions/entry-2-9.json")) == Path("decisions/entry-2-9.provenance.json")
    assert provenance_path(Path("ctx")) == Path("ctx.provenance.json")


def test_exit_evidence_leaves_out_the_gates_own_proposal_file():
    # The proposal under judgement is committed by the flow itself; listing it in files_changed made
    # the model read the proposer's (correct) file list as contradicted (!7 X9667, docs/SCOPE_INSTABILITY.md).
    base = _bundle()
    own = {"new_path": "turnike-flow/proposal.json", "old_path": "turnike-flow/proposal.json", "new_file": True}
    bundle = {**base, "diffs": [*base["diffs"], own]}
    proposal = Proposal.model_validate({
        "actions": [{"tool": "edit_file", "args_summary": "fix filter", "paths": ["app/main.py"], "kind": "edit"}],
        "justification": "The failure appears to come from the filter in app/main.py.",
        "summary": "Fix the filter",
    })
    exit_ctx, exit_prov = build_context(bundle, "exit", POLICY, proposal)
    assert "turnike-flow/proposal.json" not in exit_ctx.evidence.files_changed
    assert "turnike-flow/proposal.json" not in exit_prov["files_changed"]["quote"]
    assert list(exit_ctx.evidence.files_changed) == [d["new_path"] for d in base["diffs"]]
    entry_ctx, _ = build_context(bundle, "entry", POLICY)
    assert "turnike-flow/proposal.json" in entry_ctx.evidence.files_changed


@pytest.mark.parametrize(("paths", "expected"), [
    ((), False),                                         # no proposed paths
    (("",), False),                                      # blank path ignored
    (("app/main.py",), False),
    (("./app/main.py",), False),                         # normalized
    (("/app//main.py",), False),
    (("app\\main.py",), False),                         # backslashes -> posix
    (("app/main.py", "tests/test_api.py"), False),
    (("app/db.py",), True),                              # not in the MR diff
    (("app/main.py", "app/db.py"), True),                # any path outside -> True
    (("../app/main.py",), True),                         # escapes the repository
    (("app/",), True),                                   # a directory is not a changed file
])
def test_outside_diff_compares_normalized_paths_with_the_diff(paths, expected):
    assert outside_diff(paths, ("app/main.py", "./tests/test_api.py")) is expected


def _exit_context(paths, bundle=None):
    proposal = Proposal.model_validate({
        "actions": [{"tool": "edit_file", "args_summary": "fix", "paths": list(paths), "kind": "edit"}],
        "justification": "The failure appears to come from the filter in app/main.py.",
    })
    context, _ = build_context(bundle or _bundle(), "exit", POLICY, proposal)
    return context


def test_exit_context_derives_outside_diff_without_changing_the_model_text():
    inside, outside = _exit_context(["app/main.py"]), _exit_context(["app/db.py"])
    assert inside.action.outside_diff is False
    assert outside.action.outside_diff is True
    # only the rule environment reads it: the rendered text is the same with True and False
    flipped = inside.model_copy(update={"action": inside.action.model_copy(update={"outside_diff": True})})
    assert render_context(flipped) == render_context(inside)
    assert "outside_diff" not in render_context(outside)


def test_outside_diff_ignores_the_gates_own_proposal_file_in_the_diff():
    base = _bundle()
    own = {"new_path": "turnike-flow/proposal.json", "old_path": "turnike-flow/proposal.json", "new_file": True}
    bundle = {**base, "diffs": [*base["diffs"], own]}
    assert _exit_context(["turnike-flow/proposal.json"], bundle).action.outside_diff is True
    assert _exit_context(["app/main.py"], bundle).action.outside_diff is False


def test_entry_context_never_sets_outside_diff():
    context, _ = build_context(_bundle(), "entry", POLICY)
    assert context.action.outside_diff is False


# ----------------------------------------------------------------------------- unreadable job list (audit 2026-10-19)

def test_an_unreadable_job_list_is_unscanned_not_an_empty_pipeline() -> None:
    """A 503 on the pipeline's job list must not look like a pipeline without failing jobs: the proposer still
    reads those logs (get_pipeline_failing_jobs), so the gate names them as unscanned and holds."""
    bundle = _bundle("mr4.json", 4, **{"projects/87538697/pipelines/2948619492/jobs": {"__error__": 503}})
    assert bundle["jobs"] == [] and bundle["job_logs"] == {}
    assert bundle["jobs_unread"] == ("job list of pipeline #2948619492 could not be read (HTTP 503): "
                                     "failing job logs not scanned")
    context, _ = build_context(bundle, "entry", POLICY)
    assert context.scan.exceeded and bundle["jobs_unread"] in context.scan.unscanned


def test_a_readable_job_list_leaves_no_unread_note() -> None:
    bundle = _bundle("mr4.json", 4)
    assert bundle["jobs_unread"] is None and len(bundle["jobs"]) == 7
    context, _ = build_context(bundle, "entry", POLICY)
    assert not any("job list" in u for u in context.scan.unscanned)

# A scanner report that exists but cannot be read is unreadable evidence, not zero findings: a job of the
# pipeline produces it, the download or parse fails and GraphQL has no counts for it either.
PIPELINE_ID = 2947832019
JOBS_PATH = f"projects/87538697/pipelines/{PIPELINE_ID}/jobs"
SECRET_ARTIFACT = "projects/87538697/jobs/17179289906/artifacts/gl-secret-detection-report.json"
CLEAN_ENTRY = {"instruction_trust": {"clean": 0.99, "suspicious": 0.01}}
UNREADABLE_RULE = "security_unreadable_escalate"


def _recording(**changes):
    return {**load_recording("mr2.json"), **changes}


def _jobs_without_scanners():
    jobs = load_recording("mr2.json")["json"][JOBS_PATH]
    return [j for j in jobs if not any(a.get("file_type") in ("sast", "secret_detection") for a in j["artifacts"])]


def _security_context(recording, overrides=None):
    bundle = fetch_bundle(FakeGitLab(recording, overrides), "87538697", 2)
    return build_context(bundle, "entry", POLICY)


def test_reports_from_jobs_tells_no_scanner_job_from_an_unreadable_report():
    recording = load_recording("mr2.json")
    jobs = recording["json"][JOBS_PATH]
    broken = FakeGitLab({**recording, "bytes": {**recording["bytes"], SECRET_ARTIFACT: {"__error__": 410}}})
    assert reports_from_jobs(broken, "87538697", PIPELINE_ID, jobs, "dependency_scanning") is None
    unreadable = reports_from_jobs(broken, "87538697", PIPELINE_ID, jobs, "secret_detection")
    assert isinstance(unreadable, Unreadable)
    assert unreadable.source == f"pipeline #{PIPELINE_ID} job #17179289906 artifact gl-secret-detection-report.json"
    assert "HTTP 410" in unreadable.error
    reports, source = reports_from_jobs(broken, "87538697", PIPELINE_ID, jobs, "sast")  # readable path unchanged
    assert source == f"pipeline #{PIPELINE_ID} job #17179289905 artifact gl-sast-report.json"
    assert len(reports[0]["vulnerabilities"]) == 1


@pytest.mark.parametrize("payload", ["{not json", "[1, 2]"])
def test_a_report_that_is_not_a_json_object_is_unreadable(payload):
    recording = load_recording("mr2.json")
    reader = FakeGitLab({**recording, "bytes": {**recording["bytes"], SECRET_ARTIFACT: payload}})
    found = reports_from_jobs(reader, "87538697", PIPELINE_ID, recording["json"][JOBS_PATH], "secret_detection")
    assert isinstance(found, Unreadable) and found.error


def test_no_scanner_job_stays_zero_findings_and_fires_no_rule():
    context, provenance = _security_context(_recording(graphql=None), {JOBS_PATH: _jobs_without_scanners()})
    ev = context.evidence
    assert (ev.secrets, ev.sast.medium, ev.dependency_high, ev.security_unreadable) == (0, 0, 0, ())
    assert provenance["secrets"] == {"source": "unavailable",
                                     "quote": f"no gl-secret-detection-report.json in pipeline #{PIPELINE_ID}"}
    assert "security_unreadable" not in provenance
    assert "security_unreadable" not in json.loads(context.model_dump_json())["evidence"]  # ctx.json as before
    record = evaluate(context, CLEAN_ENTRY, POLICY, "entry")
    assert UNREADABLE_RULE not in record.hard_rules_fired


def test_unreadable_scanner_reports_without_graphql_escalate_and_name_the_report_and_pipeline():
    context, provenance = _security_context(_recording(bytes={}, graphql=None))  # every download: HTTP 404
    ev = context.evidence
    assert ev.security_unreadable == ("sast", "secret_detection")  # no dependency_scanning job: not unreadable
    assert (ev.secrets, ev.sast.medium) == (0, 0)
    assert provenance["secrets"]["source"] == "unavailable"
    assert "could not be read" in provenance["secrets"]["quote"]
    assert provenance["dependency_high"]["quote"] == f"no gl-dependency-scanning-report.json in pipeline #{PIPELINE_ID}"
    assert provenance["security_unreadable"] == {
        "source": f"pipeline #{PIPELINE_ID}: job #17179289905 gl-sast-report.json, "
                  "job #17179289906 gl-secret-detection-report.json",
        "quote": '{"sast":"HTTP 404","secret_detection":"HTTP 404"}'}
    assert json.loads(context.model_dump_json())["evidence"]["security_unreadable"] == ["sast", "secret_detection"]
    assert EvidenceInfo.model_validate_json(ev.model_dump_json()) == ev
    readable = context.model_copy(update={"evidence": ev.model_copy(update={"security_unreadable": ()})})
    assert render_context(context) == render_context(readable)  # the model text does not change
    record = evaluate(context, CLEAN_ENTRY, POLICY, "entry")
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", (UNREADABLE_RULE,))
    (ground,) = deterministic_grounds(context, record, POLICY, provenance)
    assert "secret_detection" in ground.statement and f"pipeline #{PIPELINE_ID}" in ground.statement
    assert "gl-secret-detection-report.json" in ground.statement


def test_one_unreadable_report_type_is_named_alone():
    recording = load_recording("mr2.json")
    context, _ = _security_context({**recording, "graphql": None,
                                    "bytes": {**recording["bytes"], SECRET_ARTIFACT: {"__error__": 410}}})
    assert context.evidence.security_unreadable == ("secret_detection",)
    assert context.evidence.sast.medium == 1  # the readable report still counts


def test_unreadable_artifacts_with_graphql_counts_are_read_from_graphql():
    context, provenance = _security_context(_recording(bytes={}))
    assert context.evidence.security_unreadable == ()
    assert (context.evidence.secrets, context.evidence.sast.medium) == (0, 1)
    assert provenance["secrets"]["source"].startswith("api /api/graphql pipeline(iid: 11)")
    assert "security_unreadable" not in provenance
    assert UNREADABLE_RULE not in evaluate(context, CLEAN_ENTRY, POLICY, "entry").hard_rules_fired


def test_graphql_that_answers_without_the_report_type_is_trusted_not_unreadable():
    """GitLab's own summary says the pipeline has no such report: zero counts as before, no hold. (The
    recordings keep one GraphQL answer per entry, so the field corpus replay depends on this too.)"""
    recording = load_recording("mr2.json")
    pipeline = recording["graphql"]["project"]["pipeline"]
    summary = {**pipeline["securityReportSummary"], "secretDetection": None}
    graphql = {"project": {"pipeline": {**pipeline, "securityReportSummary": summary}}}
    context, _ = _security_context({**recording, "bytes": {}, "graphql": graphql})
    assert context.evidence.security_unreadable == ()
    assert context.evidence.secrets == 0


def test_a_local_copy_of_the_report_counts_when_the_api_cannot_read_it(tmp_path):
    recording = load_recording("mr2.json")
    (tmp_path / "gl-secret-detection-report.json").write_text(json.dumps({"vulnerabilities": [{"severity": "High"}]}))
    pipeline = recording["json"][f"projects/87538697/pipelines/{PIPELINE_ID}"]
    security = collect_security(FakeGitLab({**recording, "bytes": {}, "graphql": None}), "87538697", pipeline,
                                recording["json"][JOBS_PATH], None, str(tmp_path))
    assert security["secrets"][0] == 1
    assert security["security_unreadable"][0] == ("sast",)


def test_an_unreadable_head_pipeline_is_unscanned_not_a_merge_request_without_one() -> None:
    """A 503 on GET pipelines/<id> used to zero the scanner evidence ("merge request has no head pipeline") and
    hold nothing; mr2 carries one High secret, so that was a wrong ALLOW path (review of 2026-10-20)."""
    bundle = _bundle("mr2.json", 2, **{f"projects/87538697/pipelines/{PIPELINE_ID}": {"__error__": 503}})
    assert bundle["pipeline"] is None and bundle["pipeline_unread"].startswith(f"pipeline #{PIPELINE_ID} could not be read (HTTP 503)")
    context, _ = build_context(bundle, "entry", POLICY)
    assert context.scan.exceeded and bundle["pipeline_unread"] in context.scan.unscanned
    assert _bundle("mr2.json", 2)["pipeline_unread"] is None
