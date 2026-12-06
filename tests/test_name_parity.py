"""Names and formulas that live in more than one place must agree.

Job names, the proposal commit title, the short receipt id and the approval artifact path are copied between
the Python modules, the two CI configurations (.gitlab-ci.yml, templates/turnike.yml) and the two runner scripts
(ci/turnike-gate.sh, component/turnike-component.sh). A copy that drifts breaks the flow only on GitLab, so the
copies are compared here offline.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from gate import approval, approval_carry, ci_receipt, flow_gate, gitlab_context, verify_collect
from gate.approval_receipt import ticket
from gate.approval_schema import Approver
from scripts import collect_decisions
from tests.test_component_template import _config, _resolve

ROOT = Path(__file__).resolve().parents[1]
PROJECT_CI = ROOT / ".gitlab-ci.yml"
HELD_STAGES = ("exit", "entry")  # the stages an approval exists for
# Each CI configuration with the runner script its jobs call.
CONFIGS = {"project": (PROJECT_CI, ROOT / "ci" / "turnike-gate.sh"),
           "component": (ROOT / "templates" / "turnike.yml", ROOT / "component" / "turnike-component.sh")}
PIPELINES = (0, 7, 9999, 10000, 12345, 2950057199, 2964622340)
NOW = "2026-10-19T12:00:00+00:00"


def _project_config() -> dict:
    return yaml.safe_load(PROJECT_CI.read_text(encoding="utf-8"))


def _loaded(which: str) -> dict:
    return _project_config() if which == "project" else _config()


def _jobs(config: dict) -> set[str]:
    return {name for name in config if name.startswith("turnike-")}


def _runner_stage(job: dict, script: Path) -> str:
    """The stage argument the job passes to its runner script (`sh .../turnike-gate.sh approve-entry`)."""
    (line,) = [step for step in job["script"] if script.name in step]
    return line.split()[-1]


def _expand(pattern: str, values: dict[str, str]) -> str:
    """A shell word with every `${VAR}` replaced; fails on a variable the test did not give."""
    out = re.sub(r"\$\{([A-Z_]+)\}", lambda m: values[m.group(1)], pattern)
    assert "$" not in out, out
    return out


def _approve_block(script: Path) -> str:
    """The runner's approve / approve-entry branch: the `if ... fi` block that calls gate.approve_cli."""
    text = script.read_text(encoding="utf-8")
    (block,) = [part for part in text.split("\nfi\n") if "gate.approve_cli" in part]
    return block


# ----------------------------------------------------------------------------- a. job names

def _python_job_names() -> dict[str, set[str]]:
    return {
        "approval.GATE_JOBS": set(approval.GATE_JOBS.values()),
        "approval.APPROVE_JOBS": {approval.APPROVE_JOB, *approval.APPROVE_JOBS.values()},
        "approval_carry.ENTRY_JOB": {approval_carry.ENTRY_JOB},
        "flow_gate.CI_JOBS": set(flow_gate.CI_JOBS.values()),
        "verify_collect.GATE_JOBS": set(verify_collect.GATE_JOBS) | {verify_collect.EXIT_JOB},
        "collect_decisions.GATE_JOBS": set(collect_decisions.GATE_JOBS),
        "gitlab_context.GATE_JOB_NAMES": set(gitlab_context.GATE_JOB_NAMES),
    }


@pytest.mark.parametrize("which", sorted(CONFIGS))
@pytest.mark.parametrize("source", sorted(_python_job_names()))
def test_every_job_name_in_python_is_a_job_of_both_ci_configurations(which: str, source: str) -> None:
    jobs = _jobs(_loaded(which))
    names = _python_job_names()[source]
    assert names and names <= jobs, f"{source} names {sorted(names - jobs)}, not a job of the {which} CI"


def test_the_per_stage_job_maps_agree() -> None:
    for stage in HELD_STAGES:
        assert approval.GATE_JOBS[stage] == flow_gate.CI_JOBS[stage], stage
        assert approval.approve_job_name(stage) == approval.APPROVE_JOBS[stage], stage
    assert approval_carry.ENTRY_JOB == approval.GATE_JOBS["entry"]
    assert verify_collect.EXIT_JOB == approval.GATE_JOBS["exit"]
    assert approval.APPROVE_JOB == approval.APPROVE_JOBS["exit"]
    assert set(gitlab_context.GATE_JOB_NAMES) == set(approval.GATE_JOBS.values())
    assert set(collect_decisions.GATE_JOBS) == set(flow_gate.CI_JOBS.values())


@pytest.mark.parametrize("which", sorted(CONFIGS))
@pytest.mark.parametrize("stage", HELD_STAGES)
def test_each_approve_job_needs_the_gate_job_of_its_stage(which: str, stage: str) -> None:
    config = _loaded(which)
    job = _resolve(config, approval.approve_job_name(stage))
    assert job["needs"] == [{"job": approval.GATE_JOBS[stage], "artifacts": True}]


# ----------------------------------------------------------------------------- b. proposal commit

def test_the_proposal_commit_title_and_file_have_one_value() -> None:
    assert verify_collect.PROPOSAL_COMMIT == flow_gate.PROPOSAL_COMMIT
    assert verify_collect.PROPOSAL_FILE == flow_gate.PROPOSAL.as_posix() == gitlab_context.GATE_PROPOSAL_PATH


@pytest.mark.parametrize("which", sorted(CONFIGS))
@pytest.mark.parametrize("name", [approval.GATE_JOBS["exit"], approval.APPROVE_JOBS["exit"]])
def test_the_ci_rules_of_the_proposal_pipeline_match_the_flows_commit_title(which: str, name: str) -> None:
    (rule,) = [r for r in _resolve(_loaded(which), name)["rules"] if "CI_COMMIT_TITLE" in r.get("if", "")]
    (title_re,) = re.findall(r"\$CI_COMMIT_TITLE =~ /(.+?)/", rule["if"])
    assert re.search(title_re, flow_gate.PROPOSAL_COMMIT), (title_re, flow_gate.PROPOSAL_COMMIT)
    assert not re.search(title_re, flow_gate.CLEANUP_COMMIT), (title_re, flow_gate.CLEANUP_COMMIT)


# ----------------------------------------------------------------------------- c. receipt ids

@pytest.mark.parametrize("pipeline", [*PIPELINES, *map(str, PIPELINES), None, "x1", ""])
@pytest.mark.parametrize("stage", HELD_STAGES)
def test_the_receipt_id_formula_is_the_same_in_ci_receipt_and_approval(stage: str, pipeline) -> None:
    assert ci_receipt.receipt_id(stage, pipeline) == approval.held_receipt_id(stage, pipeline)


@pytest.mark.parametrize("pipeline", PIPELINES)
@pytest.mark.parametrize("stage", HELD_STAGES)
def test_the_receipt_id_letter_is_the_same_letter(stage: str, pipeline: int) -> None:
    assert ci_receipt.STAGE_LETTER[stage] == approval.HELD_LETTERS[stage]
    assert approval.held_receipt_id(stage, pipeline) == f"{approval.HELD_LETTERS[stage]}{pipeline % 10000:04d}"


# ----------------------------------------------------------------------------- d. approval artifact path

@pytest.mark.parametrize("which", sorted(CONFIGS))
@pytest.mark.parametrize("stage", HELD_STAGES)
def test_the_runner_writes_the_approval_where_python_reads_it(which: str, stage: str) -> None:
    """approval_check reads `approval_name(iid, pipeline, stage)` from the approve job's artifacts; the runner
    writes `--out "${NAME}.json"` with NAME="decisions/${STAGE}-${IID}-${CI_PIPELINE_ID}" and STAGE the
    approve job's runner argument (approve, approve-entry)."""
    ci_path, script = CONFIGS[which]
    iid, pipeline = 103, 2961234567
    runner = _runner_stage(_resolve(_loaded(which), approval.approve_job_name(stage)), script)
    text = script.read_text(encoding="utf-8")
    (name_pattern,) = re.findall(r'^NAME="([^"]+)"$', text, flags=re.MULTILINE)
    block = _approve_block(script)
    (out_pattern,) = re.findall(r'--out "([^"]+)"', block)
    values = {"STAGE": runner, "IID": str(iid), "CI_PIPELINE_ID": str(pipeline)}
    name = _expand(name_pattern, values)
    assert _expand(out_pattern, {**values, "NAME": name}) == approval.approval_name(iid, pipeline, stage), ci_path.name


@pytest.mark.parametrize("which", sorted(CONFIGS))
@pytest.mark.parametrize("stage", HELD_STAGES)
def test_the_runner_hands_the_approve_job_the_held_record_of_its_stage(which: str, stage: str) -> None:
    """`--stage "$HELD" --record "decisions/${HELD}-${IID}-${CI_PIPELINE_ID}.json"`: HELD is entry for the
    approve-entry runner stage, the record is the CI record ci_receipt names E/X + digits, as the approval does."""
    _, script = CONFIGS[which]
    iid, pipeline = 103, 2961234567
    runner = _runner_stage(_resolve(_loaded(which), approval.approve_job_name(stage)), script)
    block = _approve_block(script)
    assert re.search(r'^\s*HELD=exit;', block, flags=re.MULTILINE)
    assert re.search(r'if \[ "\$STAGE" = "approve-entry" \]; then HELD=entry;', block)
    held = "entry" if runner == "approve-entry" else "exit"
    assert held == stage
    assert re.search(r'--stage "\$HELD"', block)
    (record_pattern,) = re.findall(r'--record "([^"]+)"', block)
    record = _expand(record_pattern, {"HELD": held, "IID": str(iid), "CI_PIPELINE_ID": str(pipeline)})
    assert record == f"decisions/{stage}-{iid}-{pipeline}.json"
    assert ci_receipt.ids_from_record_name(record) == (approval.held_receipt_id(stage, pipeline), pipeline)


# ----------------------------------------------------------------------------- e. approve job in the receipt

@pytest.mark.parametrize("stage", HELD_STAGES)
def test_the_approval_receipt_names_the_approve_job_of_its_stage(stage: str) -> None:
    inp = approval.ApprovalInput(mr_iid=8, pipeline=12345, job_id=17, commit="", approver=Approver(), record=None,
                                 record_name=f"decisions/{stage}-8-12345.json", proposal=None, policy=None,
                                 stage=stage)
    rec = approval.decide_approval(inp, NOW)
    assert rec.stage == stage
    last = ticket(rec).splitlines()[-1]
    (job,) = re.findall(r"APPROVED · (\S+) job 17 · ", last)
    assert job == approval.approve_job_name(stage)
