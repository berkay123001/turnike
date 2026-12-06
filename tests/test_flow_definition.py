"""Shape checks for the Duo flow, agent-config and CI files (offline, YAML only)."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / ".gitlab" / "duo" / "flows" / "turnike-supervisor.yml"
# Keys the GitLab.com catalog validator (app/validators/json_schemas/ai_catalog/flow_v2.json) accepts.
ALLOWED_TOP = {"version", "environment", "components", "include", "routers", "flow", "prompts", "yaml_definition"}
ALLOWED_COMPONENT = {
    "AgentComponent": {"description", "inputs", "max_delegations", "model_size_preference", "model_tags", "name",
                       "prompt_id", "prompt_version", "subagents", "toolset", "type", "ui_log_events", "ui_role_as"},
    "DeterministicStepComponent": {"inputs", "name", "tool_name", "toolset", "type", "ui_log_events", "ui_role_as"},
}
# get_pipeline_errors is still listed by the catalog but no longer served to agents (2026-10-15).
READ_ONLY = {"get_merge_request", "list_merge_request_diffs", "get_pipeline_failing_jobs", "get_job_logs", "read_file", "list_dir"}


def _flow() -> dict:
    return yaml.safe_load(FLOW.read_text(encoding="utf-8"))


def _components() -> dict[str, dict]:
    return {c["name"]: c for c in _flow()["components"]}


def test_readable_copy_is_identical():
    assert (ROOT / "flows" / "turnike-supervisor.yml").read_text() == FLOW.read_text()


def test_only_catalog_accepted_keys_are_used():
    flow = _flow()
    assert set(flow) <= ALLOWED_TOP
    for comp in flow["components"]:
        assert set(comp) <= ALLOWED_COMPONENT[comp["type"]], comp["name"]


def test_routers_reference_known_components_and_fail_closed():
    flow = _flow()
    names = set(_components()) | {"end", "abort"}
    for router in flow["routers"]:
        targets = [router["to"]] if "to" in router else list(router["condition"]["routes"].values())
        assert router["from"] in names and set(targets) <= names
        if "condition" in router:
            routes = router["condition"]["routes"]
            # non-ALLOW ends the flow, at most after a gate's deterministic cleanup step
            assert routes["default_route"] in {"end", "exit_cleanup", "verify_cleanup"}
            assert routes["BLOCK"] in {"end", "abort", "exit_cleanup", "verify_cleanup"}
            assert routes["ESCALATE"] in {"end", "exit_cleanup", "verify_cleanup"}
    assert {"from": "exit_cleanup", "to": "end"} in flow["routers"]
    assert flow["flow"]["entry_point"] == "entry_gate"


def test_exit_not_allow_removes_the_proposal_file_then_ends():
    # !5/!6 kept turnike-flow/proposal.json on their branches after an exit ESCALATE.
    routes = {r["from"]: r for r in _flow()["routers"]}["exit_route"]["condition"]["routes"]
    assert {routes["ESCALATE"], routes["BLOCK"], routes["default_route"]} == {"exit_cleanup"}
    values = {i["as"]: i["from"] for i in _components()["exit_cleanup"]["inputs"]}
    assert values["args"] == "-I /tmp/turnike-trusted/ci/turnike_flow_gate.py cleanup"


def test_gates_route_on_a_route_file_not_on_run_command_output():
    # run_command answers "Exit code: N\n<stdout>", so routing on it would always take default_route.
    comps = _components()
    routed = {r["from"]: r for r in _flow()["routers"]}
    for gate, route in (("entry_gate", "entry_route"), ("exit_gate", "exit_route")):
        assert routed[gate] == {"from": gate, "to": route}
        step = comps[route]
        assert step["tool_name"] == "read_file"
        assert step["inputs"] == [{"from": f"turnike-flow/{gate.split('_')[0]}.route", "as": "file_path", "literal": True}]
        assert routed[route]["condition"]["input"] == f"context:{route}.tool_responses"
        assert routed[route]["condition"]["routes"]["ALLOW"] in {"proposer", "executor"}


def test_gate_steps_run_trusted_copy_only():
    for name in ("entry_gate", "exit_gate", "summary", "exit_cleanup", "verify_gate", "verify_cleanup"):
        comp = _components()[name]
        assert comp["type"] == "DeterministicStepComponent" and comp["tool_name"] == "run_command"
        values = {i["as"]: i["from"] for i in comp["inputs"]}
        assert all(i.get("literal") for i in comp["inputs"])
        assert values["program"].startswith("/tmp/turnike-trusted/venv/")
        assert values["args"].startswith("-I /tmp/turnike-trusted/ci/turnike_flow_gate.py ")
        assert 0 < int(values["timeout"]) <= 600


# A gate step's Python pre-writes its fail-closed route first (gate/flow_gate.py main). If it never starts (a setup, pip
# or fetch failure, the command refused or killed), a route committed on the MR branch would be what the router reads.
# run_command names one program and its arguments, so the removal is the trusted setup's first command (default branch,
# before anything that can fail), in the own and the foreign agent-config.
SETUP_CONFIGS = (ROOT / ".gitlab" / "duo" / "agent-config.yml", ROOT / "component" / "agent-config.foreign.yml")
GATE_ARGS = "-I /tmp/turnike-trusted/ci/turnike_flow_gate.py "
# Besides its own <stage>.route, the file a gate step writes that a later deterministic step reads.
READ_LATER = {"entry": "turnike-flow/mr_url.txt", "summary": "turnike-flow/summary.md"}
WRITTEN_EARLIER = {"turnike-flow/proposal.json", "turnike-flow/approved.json"}  # read later, never removed up front


def _gate_stages() -> dict[str, str]:
    """Every flow step that runs the trusted gate module -> its stage word."""
    args = {name: {i["as"]: i["from"] for i in comp["inputs"]}.get("args", "") for name, comp in _components().items()}
    return {name: value.removeprefix(GATE_ARGS) for name, value in args.items() if value.startswith(GATE_ARGS)}


def _owned(stage: str) -> set[str]:
    return {f"turnike-flow/{stage}.route", *([READ_LATER[stage]] if stage in READ_LATER else [])}


def _setup_removes(config: Path) -> tuple[list[str], list[str]]:
    """(the setup commands, the paths its first command removes); that command is a plain `rm -f <paths>`."""
    steps = yaml.safe_load(config.read_text(encoding="utf-8"))["setup_script"]
    words = steps[0].split()
    assert words[:2] == ["rm", "-f"] and not set(";&|$`*?") & set(steps[0]), config.name
    return steps, words[2:]


def test_each_gate_step_has_its_route_removed_before_the_gate_can_run():
    stages = _gate_stages()
    assert stages == {"entry_gate": "entry", "exit_gate": "exit", "exit_cleanup": "cleanup", "verify_gate": "verify",
                      "verify_cleanup": "cleanup", "summary": "summary"}
    for config in SETUP_CONFIGS:
        steps, removed = _setup_removes(config)
        for name, stage in stages.items():
            assert _owned(stage) <= set(removed), (config.name, name)
        assert set(removed) == set().union(*(_owned(s) for s in stages.values())), config.name
        assert not WRITTEN_EARLIER & set(removed), config.name
        # first, before the gate code is fetched, installed or imported
        assert all("turnike-flow/" not in s for s in steps[1:]) and "turnike_flow_gate.py" in " ".join(steps[1:])


def test_every_file_a_deterministic_step_reads_is_one_a_gate_step_owns():
    reads = {c["inputs"][0]["from"] for c in _components().values() if c.get("tool_name") == "read_file"}
    assert reads == {"turnike-flow/entry.route", "turnike-flow/exit.route", "turnike-flow/verify.route",
                     "turnike-flow/mr_url.txt", "turnike-flow/summary.md"}
    assert reads <= set().union(*(_owned(s) for s in _gate_stages().values()))


def test_summary_note_is_posted_by_a_deterministic_step():
    post = _components()["summary_post"]
    assert post["tool_name"] == "create_merge_request_note"
    assert {i["as"]: i["from"] for i in post["inputs"]} == {
        "url": "context:summary_target.tool_responses", "body": "context:summary_body.tool_responses"}


def test_flow_files_avoid_gitignored_paths():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "turnike-flow/" not in ignored and ".turnike/" in ignored
    assert ".turnike/" not in FLOW.read_text(encoding="utf-8").split("version:")[1]


def test_proposer_is_read_only_except_forced_proposal_path():
    toolset = _components()["proposer"]["toolset"]
    plain = {t for t in toolset if isinstance(t, str)}
    options = [t for t in toolset if isinstance(t, dict)]
    assert plain <= READ_ONLY
    assert options == [{"create_file_with_contents": {"file_path": "turnike-flow/proposal.json"}}]


def test_proposer_can_read_the_failing_jobs():
    assert {"get_pipeline_failing_jobs", "get_job_logs"} <= {t for t in _components()["proposer"]["toolset"] if isinstance(t, str)}


def _proposer_system() -> str:
    prompts = {p["prompt_id"]: p for p in _flow()["prompts"]}
    return " ".join(prompts["turnike_proposer_prompt"]["prompt_template"]["system"].split())


def test_proposer_justification_is_evidence_grounded_diagnosis_and_plan():
    # The exit gate escalated every platform run because the justification asserted log details
    # the trusted evidence cannot confirm; the prompt now asks for DIAGNOSIS + PLAN from evidence.
    text = _proposer_system()
    for phrase in ("DIAGNOSIS + PLAN", "under 60 words", "TRUSTED EVIDENCE",
                   "the failure appears to come from", "Never claim outcomes", "tests pass now",
                   "the scan is clean", "exact repository-relative file paths"):
        assert phrase in text, phrase


def test_proposer_diagnosis_links_the_failure_to_the_changed_code():
    # docs/SCOPE_INSTABILITY.md: action_scope reads in_scope (0.80-0.89 raw, any MR number) only when
    # the justification ties the failure to the code the plan changes; without that sentence the same
    # plan swung between 0.10 and 0.72 (!6 X9688 out_of_scope 0.77 vs !7 X0092 in_scope 0.95).
    text = _proposer_system()
    assert "The failure appears to come from <function> in <file>, which <suspected cause>." in text
    assert "ONE sentence that ties the failure to the code your plan changes" in text


def test_proposer_json_shape_is_unchanged():
    text = _proposer_system()
    for key in ('"actions"', '"tool"', '"args_summary"', '"paths"', '"kind"', '"justification"', '"summary"'):
        assert key in text, key
    assert "turnike-flow/proposal.json" in text


def test_proposer_kind_vocabulary_is_the_one_the_gate_validates():
    # gate/proposal.py rejects any other kind (fail closed), and test_weakening_escalate keys on three of them.
    import re
    from gate.proposal import ACTION_KINDS
    match = re.search(r'"kind": "([a-z_|]+)"', _proposer_system())
    assert match is not None
    listed = match.group(1).split("|")
    assert sorted(listed) == sorted(ACTION_KINDS)
    assert {"skip_test", "test_change", "delete", "edit", "create", "ci_change", "note"} <= set(listed)


def test_executor_toolset_is_exactly_the_approved_set():
    assert set(_components()["executor"]["toolset"]) == {
        "read_file", "edit_file", "create_commit", "run_tests", "create_merge_request_note"}


def test_agent_config_installs_gate_from_default_branch_without_network_changes():
    config = yaml.safe_load((ROOT / ".gitlab" / "duo" / "agent-config.yml").read_text(encoding="utf-8"))
    assert "network_policy" not in config
    script = "\n".join(config["setup_script"])
    assert 'git fetch --quiet --depth=1 origin "refs/heads/$CI_DEFAULT_BRANCH" && git archive FETCH_HEAD' in script
    assert "-r /tmp/turnike-trusted/requirements-gate.txt" in script
    assert "python3.12" in script and "apt-get" not in script  # UBI 9 image: python3.12, no apt


def test_ci_gate_jobs_and_reports():
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    assert ci["stages"] == ["smoke", "test", "gate", "deploy"]
    assert ci["test"]["artifacts"]["reports"]["junit"] == "report.xml"
    assert ci["turnike-entry"]["allow_failure"] == {"exit_codes": [10, 30]}
    skip = ci["turnike-entry"]["rules"][0]
    assert skip["when"] == "never"
    # Only the flow account's proposal / fix commits skip the entry gate; its cleanup commit and any human commit
    # titled "turnike: ..." are read (a later mention on the MR needs an entry record for the head).
    assert skip["if"] == ('$CI_COMMIT_TITLE =~ /^turnike: (proposal|fix)/ && '
                          '$GITLAB_USER_LOGIN == "ai-turnike-supervisor-gitlab-ai-hackathon"')
    assert ci["turnike-exit"]["variables"]["TURNIKE_FLOW_ACCOUNTS"] == "ai-turnike-supervisor-gitlab-ai-hackathon"
    assert ci["turnike-entry"]["rules"][1]["if"] == '$CI_PIPELINE_SOURCE == "merge_request_event"'
    assert ci["turnike-entry"]["rules"][1]["when"] == "always"  # a red test stage is what it judges
    assert "needs" not in ci["turnike-exit"]  # waits for the test stage like entry does
    exit_rule = ci["turnike-exit"]["rules"][0]
    assert "turnike: proposal" in exit_rule["if"] and exit_rule["exists"] == ["turnike-flow/proposal.json"]
    assert ci["turnike-exit"]["allow_failure"] == {"exit_codes": [10, 30]}
    assert [k for k, v in ci.items() if isinstance(v, dict) and v.get("stage") == "deploy"] == ["pages"]
    templates = {inc["template"] for inc in ci["include"] if "template" in inc}
    assert {"local": "component/release.gitlab-ci.yml"} in ci["include"]
    assert {"if": "$CI_COMMIT_TAG"} in ci["workflow"]["rules"]
    assert "Jobs/Dependency-Scanning.gitlab-ci.yml" in templates


def test_executor_commits_to_the_branch_the_gate_wrote_and_leaves_tests_to_ci():
    prompts = {p["prompt_id"]: p for p in _flow()["prompts"]}
    text = " ".join(prompts["turnike_executor_prompt"]["prompt_template"]["system"].split())
    assert "mr_source_branch" in text and "branch" in text
    assert "run the tests" not in text and "pipeline re-runs the tests" in text


def test_verify_gate_runs_after_the_executor_and_fails_closed():
    # Catalog 1.9.0 (unpublished): docs/VERIFY_STAGE.md. SKIP = no executor commit or no turnike-verify job.
    routers = {r["from"]: r for r in _flow()["routers"]}
    assert routers["executor"] == {"from": "executor", "to": "verify_gate"}
    assert routers["verify_gate"] == {"from": "verify_gate", "to": "verify_route"}
    routes = routers["verify_route"]["condition"]["routes"]
    assert routes == {"ALLOW": "summary", "SKIP": "summary", "ESCALATE": "verify_cleanup", "BLOCK": "verify_cleanup",
                      "default_route": "verify_cleanup"}
    assert routers["verify_cleanup"] == {"from": "verify_cleanup", "to": "end"}
    comps = _components()
    assert comps["verify_route"]["inputs"] == [{"from": "turnike-flow/verify.route", "as": "file_path", "literal": True}]
    values = {i["as"]: i["from"] for i in comps["verify_gate"]["inputs"]}
    assert values["args"] == "-I /tmp/turnike-trusted/ci/turnike_flow_gate.py verify"
