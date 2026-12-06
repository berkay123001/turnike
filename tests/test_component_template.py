"""The Turnike CI/CD component (templates/*.yml, component/): structure and parity with the project's own jobs.

No GitLab is reachable offline, so these are structural checks: every template loads as a `spec` header and
a body, every `$[[ inputs.x ]]` names a declared input, and the jobs, resolved through `extends` for every
input option, run the runner script in the image with the same rules and artifacts as `.gitlab-ci.yml`.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = sorted((ROOT / "templates").glob("*.yml"))
COMPONENT = ROOT / "templates" / "turnike.yml"
RUNNER = ROOT / "component" / "turnike-component.sh"
GATE_SCRIPT = ROOT / "ci" / "turnike-gate.sh"
DOCKERFILE = ROOT / "component" / "Dockerfile"
RELEASE = ROOT / "component" / "release.gitlab-ci.yml"
JOBS = {"turnike-entry": "entry", "turnike-exit": "exit", "turnike-verify": "verify", "turnike-approve": "approve",
        "turnike-approve-entry": "approve-entry"}
DECIDING = ("turnike-entry", "turnike-exit", "turnike-verify")  # exit codes 0/10/20/30; approve: 0/1, manual
STAGE_INPUT = {"entry": "entry_stage", "exit": "exit_stage", "verify": "verify_stage", "approve": "exit_stage",
               "approve-entry": "entry_stage"}
REF = re.compile(r"\$\[\[\s*(.*?)\s*\]\]")
INPUT_REF = re.compile(r"^inputs\.([A-Za-z0-9_-]+)(\s*\|.*)?$")
COMPONENT_REF = re.compile(r"^component\.(name|sha|version|reference)$")
COMPONENT_CONTEXT = {"version": "1.2.3", "sha": "0123456789abcdef0123456789abcdef01234567"}


def _documents(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition("\n---\n")
    assert sep, f"{path.name}: no '---' between the spec header and the jobs"
    return yaml.safe_load(head), body


def _inputs(path: Path) -> dict[str, dict]:
    return _documents(path)[0]["spec"]["inputs"]


def _interpolate(body: str, values: dict[str, Any]) -> dict:
    def sub(match: re.Match) -> str:
        expr = match.group(1)
        if expr.startswith("inputs."):
            return str(values[INPUT_REF.match(expr).group(1)])
        return COMPONENT_CONTEXT[expr.split(".", 1)[1]]
    return yaml.safe_load(REF.sub(sub, body))


def _config(**overrides: Any) -> dict:
    defaults = {name: spec.get("default") for name, spec in _inputs(COMPONENT).items()}
    return _interpolate(_documents(COMPONENT)[1], {**defaults, **overrides})


def _merge(base: Any, top: Any) -> Any:
    if isinstance(base, dict) and isinstance(top, dict):
        return {**base, **{k: _merge(base[k], v) if k in base else v for k, v in top.items()}}
    return copy.deepcopy(top)


def _resolve(config: dict, name: str) -> dict:
    """GitLab `extends`: deep merge of hashes, later entries win, the job's own keys win last."""
    job = dict(config[name])
    parents = job.pop("extends", [])
    merged: dict = {}
    for parent in [parents] if isinstance(parents, str) else parents:
        assert parent in config, f"{name} extends the missing {parent}"
        merged = _merge(merged, _resolve(config, parent))
    return _merge(merged, job)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_every_template_has_a_spec_header_with_described_inputs(path: Path) -> None:
    header, body = _documents(path)
    assert set(header) == {"spec"} and isinstance(header["spec"]["inputs"], dict) and header["spec"]["inputs"]
    assert all(str(spec.get("description", "")).strip() for spec in header["spec"]["inputs"].values())
    assert "$[[" not in path.read_text(encoding="utf-8").partition("\n---\n")[0]  # the header is not interpolated
    assert isinstance(yaml.safe_load(REF.sub("x", body)), dict)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_every_reference_names_a_declared_input_or_component_field(path: Path) -> None:
    header, body = _documents(path)
    declared, fields = set(header["spec"]["inputs"]), set(header["spec"].get("component", []))
    refs = REF.findall(body)
    used = {INPUT_REF.match(r).group(1) for r in refs if INPUT_REF.match(r)}
    used_fields = {COMPONENT_REF.match(r).group(1) for r in refs if COMPONENT_REF.match(r)}
    assert all(INPUT_REF.match(r) or COMPONENT_REF.match(r) for r in refs), refs
    assert used <= declared, used - declared
    assert declared <= used, f"unused inputs: {declared - used}"
    assert used_fields <= fields, used_fields - fields


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_input_defaults_satisfy_their_own_regex_and_options(path: Path) -> None:
    for name, spec in _inputs(path).items():
        assert "default" in spec, f"{name} has no default: a single include line must work"
        if "regex" in spec:
            assert re.fullmatch(spec["regex"].strip("/"), str(spec["default"])), name
        if "options" in spec:
            assert spec["default"] in spec["options"], name


def test_defaults_name_variables_and_carry_no_secret_or_tunnel_url() -> None:
    inputs = _inputs(COMPONENT)
    assert inputs["endpoint"]["default"] == "$TURNIKE_ENDPOINT"
    assert inputs["api_key_variable"]["default"] == "TURNIKE_API_KEY"
    assert inputs["gitlab_token_variable"]["default"] == "TURNIKE_GITLAB_TOKEN"
    for name in ("api_key_variable", "gitlab_token_variable"):
        assert not re.fullmatch(inputs[name]["regex"], "glpat-abc.def") and not re.fullmatch(inputs[name]["regex"], "A B")
    for path in (COMPONENT, RUNNER, DOCKERFILE, RELEASE):
        text = path.read_text(encoding="utf-8").lower()
        assert not re.search(r"glpat-|trycloudflare|ngrok|x-turnike-key:", text), path.name
        hosts = set(re.findall(r"https?://([a-z0-9.-]+)", text))
        assert hosts <= {"gitlab.com", "registry.gitlab.com", "turnike-endpoint-not-configured.invalid"}, hosts


def test_the_component_defines_exactly_the_five_gate_jobs_the_flow_looks_up() -> None:
    from gate.approval import APPROVE_JOBS
    from gate.flow_gate import CI_JOBS
    from gate.verify_collect import EXIT_JOB, GATE_JOBS
    from scripts.collect_decisions import GATE_JOBS as COLLECTED
    own = {n for n in yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")) if n.startswith("turnike-")}
    jobs = {name for name in _config() if not name.startswith(".")}
    assert jobs == set(JOBS) == own == set(GATE_JOBS)
    # The flow's CI wait and the Pages collector know the three deciding jobs; approvals go by APPROVE_JOBS[stage].
    assert set(CI_JOBS.values()) <= jobs and set(COLLECTED) <= jobs and {EXIT_JOB, *APPROVE_JOBS.values()} <= jobs


@pytest.mark.parametrize("source", _inputs(COMPONENT)["gate_source"]["options"])
@pytest.mark.parametrize("mode", _inputs(COMPONENT)["fail_mode"]["options"])
def test_every_job_runs_the_runner_in_the_image_for_every_option(source: str, mode: str) -> None:
    inputs = _inputs(COMPONENT)
    stages = {"entry_stage": "gate-a", "exit_stage": "gate-b", "verify_stage": "gate-c"}
    config = _config(gate_source=source, fail_mode=mode, policy="ci/policy.yml", api_key_variable="MY_KEY", **stages)
    for name, stage in JOBS.items():
        job = _resolve(config, name)
        assert job["script"] == [f'sh "$TURNIKE_HOME/component/turnike-component.sh" {stage}']
        assert job["stage"] == stages[STAGE_INPUT[stage]]
        if name in DECIDING:
            assert job["allow_failure"] == {"exit_codes": [10, 30] if mode == "open" else [10]}
        else:
            assert "allow_failure" not in job  # the manual rule carries allow_failure: true
        assert job["variables"]["TURNIKE_HOME"] == "/opt/turnike"
        assert job["variables"]["TURNIKE_POLICY_PATH"] == "ci/policy.yml"
        assert job["variables"]["TURNIKE_API_KEY_VARIABLE"] == "MY_KEY"
        assert job["variables"]["TURNIKE_COMPONENT_ENDPOINT"] == "$TURNIKE_ENDPOINT"
        assert job["inherit"] == {"default": ["tags", "timeout", "retry", "interruptible"]}
        if source == "image":
            assert job["image"] == f"{inputs['image']['default']}:{inputs['image_tag']['default']}"  # latest, pin per consumer
            assert "before_script" not in job
        else:
            assert job["image"] == "python:3.12-slim"
            assert job["variables"]["TURNIKE_GATE_REVISION"] == inputs["gate_revision"]["default"] == "main"
            assert job["variables"]["TURNIKE_GATE_REPOSITORY"] == inputs["gate_repository"]["default"]
            steps = "\n".join(job["before_script"])
            assert 'fetch -q --depth=1 "$TURNIKE_GATE_REPOSITORY" "$TURNIKE_GATE_REVISION"' in steps
            assert '-r "$TURNIKE_HOME/requirements-gate.txt"' in steps


def test_rules_artifacts_and_exit_codes_match_the_projects_own_jobs() -> None:
    own = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    config = _config()
    for name in JOBS:
        job, mine = _resolve(own, name), _resolve(config, name)
        assert mine["rules"] == job["rules"], name
        assert mine["artifacts"] == job["artifacts"], name
        assert mine.get("allow_failure") == job.get("allow_failure"), name  # fail_mode open = the project's jobs
        assert mine.get("needs") == job.get("needs"), name
        assert mine.get("environment") == job.get("environment"), name  # approval_environment default
        assert mine["variables"].get("TURNIKE_PROPOSAL_PATH") == job["variables"].get("TURNIKE_PROPOSAL_PATH")


def test_the_approve_job_is_manual_bound_to_the_exit_artifacts_and_named_by_the_input() -> None:
    inputs = _inputs(COMPONENT)
    assert inputs["approval_environment"]["default"] == "turnike-approval"
    config = _config(approval_environment="team/approval", exit_stage="gate-b", fail_mode="closed")
    job = _resolve(config, "turnike-approve")
    assert job["environment"] == {"name": "team/approval", "deployment_tier": "other"}
    assert job["needs"] == [{"job": "turnike-exit", "artifacts": True}]
    assert job["stage"] == _resolve(config, "turnike-exit")["stage"] == "gate-b"  # needs within one stage
    (rule,) = job["rules"]
    assert rule["when"] == "manual" and rule["allow_failure"] is True
    assert rule["if"] == _resolve(config, "turnike-exit")["rules"][0]["if"]  # the proposal commit's pipeline
    assert rule["exists"] == ["turnike-flow/proposal.json"]
    assert "allow_failure" not in job and job["artifacts"]["paths"] == ["decisions/", "turnike/"]
    assert not any(e.startswith(".turnike-component-fail-") for e in config["turnike-approve"]["extends"])
    for bad in ("", "-x", "a b", "$X"):
        assert not re.fullmatch(inputs["approval_environment"]["regex"], bad), bad


def test_the_entry_approve_job_is_manual_bound_to_the_entry_artifacts_on_the_mr_pipeline() -> None:
    """An entry hold is approved on the MR pipeline that held it (2026-10-19): same environment as turnike-approve,
    the entry job's artifacts, never on the flow's own proposal/fix commits (they have no entry record)."""
    config = _config(approval_environment="team/approval", entry_stage="gate-a", fail_mode="closed")
    job, entry = _resolve(config, "turnike-approve-entry"), _resolve(config, "turnike-entry")
    assert job["environment"] == {"name": "team/approval", "deployment_tier": "other"}
    assert job["needs"] == [{"job": "turnike-entry", "artifacts": True}]
    assert job["stage"] == entry["stage"] == "gate-a"
    never, manual = job["rules"]
    assert never == entry["rules"][0] and never["when"] == "never"
    assert manual["if"] == entry["rules"][1]["if"] and manual["when"] == "manual" and manual["allow_failure"] is True
    assert "allow_failure" not in job and job["artifacts"]["paths"] == ["decisions/", "turnike/"]
    assert not any(e.startswith(".turnike-component-fail-") for e in config["turnike-approve-entry"]["extends"])


def _flags(text: str) -> set[str]:
    return set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text))


def _gate_calls(text: str, call: str) -> list[tuple[str, set[str]]]:
    """Each gate call in order: (entry point [+ subcommand], its flags). `"$@"` adds the `set --` flags."""
    calls, pending = [], set()
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("set --"):
            pending |= _flags(line)
        match = re.search(call, line)
        if match:
            sub = re.search(r"(?:\"\$CODE\"|gate\.cli)\s+(verify|decide)\b", line)
            name = f"{match.group(1)} {sub.group(1)}" if sub else match.group(1)
            calls.append((name, _flags(line) | (pending if '"$@"' in line else set())))
    return calls


def test_runner_calls_the_same_gate_entry_points_with_the_same_flags() -> None:
    project, runner = GATE_SCRIPT.read_text(encoding="utf-8"), RUNNER.read_text(encoding="utf-8")
    theirs = _gate_calls(project, r"from (gate\.[a-z_]+) import main")
    mine = _gate_calls(runner, r"run_gate (gate\.[a-z_]+)")
    assert [name for name, _ in theirs] == [name for name, _ in mine]
    assert {"gate.approve_cli", "gate.cli verify", "gate.cli decide", "gate.gitlab_context",
            "gate.verify_revert"} <= {n for n, _ in mine}
    approve = dict(mine)["gate.approve_cli"]
    assert {"--stage", "--record", "--approver", "--approver-id", "--environment", "--receipt"} <= approve
    for text in (project, runner):  # the proposal flag is the exit hold's only (approve-entry has no plan)
        assert 'HELD=exit; PLAN="--proposal turnike/exit-proposal.json"' in text
        assert 'if [ "$STAGE" = "approve-entry" ]; then HELD=entry; PLAN=""; fi' in text
    for (name, flags), (_, my_flags) in zip(theirs, mine):
        assert flags <= my_flags, (name, flags - my_flags)
    for output in ("decisions/${STAGE}-${IID}-${CI_PIPELINE_ID}", "turnike/exit-proposal.json",
                   "turnike/contexts/$(basename \"$NAME\").json", "turnike/${STAGE}-receipt.md"):
        assert output in project and output in runner


def test_runner_never_takes_gate_code_from_the_checkout() -> None:
    runner = RUNNER.read_text(encoding="utf-8")
    assert "git archive" not in runner and 'CODE="$PWD"' not in runner
    assert 'CODE="${TURNIKE_HOME:-/opt/turnike}"' in runner
    calls = re.findall(r"^\s*(?:\[.*\] && )?(python\S*(?: \S+)?)", runner, flags=re.M)
    assert calls and all(c.startswith("python -I") for c in calls), calls
    assert "eval" not in runner.split() and "printenv" in runner


def test_dockerfile_ships_the_files_the_project_script_extracts() -> None:
    docker = DOCKERFILE.read_text(encoding="utf-8")
    archived = re.search(r' archive --output=\S+ "\$REV" ([^&|]+?) 2>', GATE_SCRIPT.read_text(encoding="utf-8")).group(1).split()
    copies = re.findall(r"^COPY (.+)$", docker, flags=re.M)
    shipped = set()
    for line in copies:
        *sources, dest = line.split()
        shipped |= {f"{dest.rstrip('/')}/{Path(s.rstrip('/')).name}" if dest.endswith("/") and not s.endswith("/")
                    else dest.rstrip("/") for s in sources}
    for path in archived:
        assert f"/opt/turnike/{path.rstrip('/')}" in shipped, path
    assert "/opt/turnike/component/turnike-component.sh" in shipped
    assert "/opt/turnike/requirements-gate.txt" in shipped
    allowed = {line[1:] for line in (DOCKERFILE.parent / "Dockerfile.dockerignore").read_text().splitlines()
               if line.startswith("!")}
    for line in copies:
        assert set(line.split()[:-1]) <= allowed, line  # the build context holds every COPY source
    assert re.findall(r"^FROM (\S+)", docker, flags=re.M) == ["python:3.12-slim"]
    assert "TURNIKE_HOME=/opt/turnike" in docker and "install -y --no-install-recommends git" in docker
    assert "requirements-server" not in docker and not re.search(r"^RUN .*torch", docker, flags=re.M)


def test_release_jobs_publish_the_image_the_component_pulls() -> None:
    release = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))
    inputs = _inputs(COMPONENT)
    image_job, release_job = (_resolve(release, n) for n in ("turnike-component-image", "turnike-component-release"))
    pattern = image_job["rules"][0]["if"].split("=~", 1)[1].strip().strip("/")
    for tag, ok in (("1.0.0", True), ("2.10.3-rc.1", True), ("v1.0.0", False), ("main", False), ("1.0", False)):
        assert bool(re.fullmatch(pattern, tag)) is ok, tag
    assert release_job["rules"] == image_job["rules"]
    assert image_job["variables"]["TURNIKE_IMAGE"] == "$CI_REGISTRY_IMAGE/turnike-gate:$CI_COMMIT_TAG"
    assert any("-f component/Dockerfile" in step for step in image_job["script"])
    assert release_job["needs"] == ["turnike-component-image"]
    assert release_job["release"]["tag_name"] == "$CI_COMMIT_TAG"
    project = inputs["gate_repository"]["default"].removeprefix("https://gitlab.com/").removesuffix(".git")
    assert inputs["image"]["default"] == f"registry.gitlab.com/{project}/turnike-gate"
    assert not set(release) & set(JOBS)  # the release file must not redefine the project's gate jobs


def test_gate_revision_input_pins_the_git_source_when_included_by_project_path() -> None:
    """The consumer pins the Turnike commit as gate_revision; the template itself carries no catalog placeholder."""
    pinned = "a" * 40
    config = _config(gate_source="git", gate_revision=pinned)
    job = _resolve(config, "turnike-entry")
    assert job["variables"]["TURNIKE_GATE_REVISION"] == pinned
    assert _inputs(COMPONENT)["gate_revision"]["default"] == "main"


def test_no_catalog_placeholder_so_a_project_path_include_works() -> None:
    """`include: project:` rejects `$[[ component.* ]]` ("unknown interpolation provided: version in component.version",
    seen live on the inkscape-extensions copy, 2026-10-19); only inputs are interpolated there."""
    assert "$[[ component." not in COMPONENT.read_text(encoding="utf-8")

