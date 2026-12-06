"""gate/approve_cli.py (`python -m gate approve`): the manual turnike-approve CI job end to end, offline."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from gate import approve_cli, cli
from gate.approval import parse_approval, proposal_digest
from gate.gitlab_api import GitLabError
from tests.gitlab_fakes import FakeGitLab
from tests.test_approval import COMMIT, JOB, NOW, PIPELINE, POLICY_PATH, PROPOSAL, X7199

PROJECT = "87538697"
P = f"projects/{PROJECT}"
NOTES = f"{P}/merge_requests/8/notes"
MARKER = f"<!-- turnike-receipt stage=approve pipeline={PIPELINE} -->"


def _workspace(tmp_path: Path) -> Path:
    (tmp_path / "decisions").mkdir()
    (tmp_path / "turnike").mkdir()
    shutil.copy(X7199, tmp_path / "decisions" / f"exit-8-{PIPELINE}.json")
    (tmp_path / "turnike" / "exit-proposal.json").write_text(json.dumps(PROPOSAL), encoding="utf-8")
    # The repo file carries min_access_level 30 (showcase project); these tests exercise the library default 40.
    text = POLICY_PATH.read_text(encoding="utf-8")
    assert text.count("  min_access_level: 30\n") == 1
    (tmp_path / "turnike" / "policy.target.yml").write_text(
        text.replace("  min_access_level: 30\n", "  min_access_level: 40\n"), encoding="utf-8")
    return tmp_path


def _args(ws: Path, user: str = "berkay", user_id: str = "101", *extra: str) -> list[str]:
    return ["--record", str(ws / "decisions" / f"exit-8-{PIPELINE}.json"),
            "--proposal", str(ws / "turnike" / "exit-proposal.json"),
            "--policy", str(ws / "turnike" / "policy.target.yml"), "--project", PROJECT, "--mr", "8",
            "--pipeline", str(PIPELINE), "--job-id", str(JOB), "--commit", COMMIT, "--approver", user,
            "--approver-id", user_id, "--environment", "turnike-approval",
            "--out", str(ws / "decisions" / f"approve-8-{PIPELINE}.json"),
            "--receipt", str(ws / "turnike" / "approve-receipt.md"), "--now", NOW, *extra]


def _api(level: int = 40, bot: bool = False, notes: list | None = None, **extra) -> FakeGitLab:
    return FakeGitLab({"json": {
        "users/101": {"id": 101, "username": "berkay", "bot": bot},
        f"{P}/members/all/101": {"id": 101, "username": "berkay", "access_level": level},
        "user": {"id": 77, "username": "turnike-token-user"},
        NOTES: notes if notes is not None else [],
        **extra,
    }})


def _written(ws: Path):
    return parse_approval((ws / "decisions" / f"approve-8-{PIPELINE}.json").read_bytes())


def test_a_maintainer_approval_is_recorded_and_posted(tmp_path: Path, capsys) -> None:
    ws, api = _workspace(tmp_path), _api()
    assert approve_cli.main(_args(ws), api=api) == 0
    rec = _written(ws)
    assert rec.status == "approved" and rec.approver.username == "berkay" and rec.approver.access_level == 40
    assert rec.approves is not None and rec.approves.proposal_sha256 == proposal_digest(PROPOSAL)
    assert rec.environment == "turnike-approval" and rec.timestamp == NOW
    receipt = (ws / "turnike" / "approve-receipt.md").read_text(encoding="utf-8")
    assert len(api.posts) == 1 and api.posts[0] == (NOTES, {"body": receipt}) and MARKER in receipt
    assert "approved by @berkay for X7199" in capsys.readouterr().out


def test_a_retried_job_updates_its_own_note(tmp_path: Path, capsys) -> None:
    ws = _workspace(tmp_path)
    notes = [{"id": 5, "author": {"id": 99}, "body": f"copied {MARKER}"},
             {"id": 6, "author": {"id": 77}, "body": f"old receipt\n{MARKER}"}]
    api = _api(notes=notes)
    assert approve_cli.main(_args(ws), api=api) == 0
    assert api.posts == [] and len(api.puts) == 1 and api.puts[0][0] == f"{NOTES}/6"
    assert "updated" in capsys.readouterr().out


def test_a_developer_is_refused_and_the_job_turns_red(tmp_path: Path) -> None:
    ws, api = _workspace(tmp_path), _api(level=30)
    assert approve_cli.main(_args(ws), api=api) == 1
    rec = _written(ws)
    assert rec.status == "refused" and rec.outcome == "approver_level"
    assert "Not approved." in api.posts[0][1]["body"]


def test_a_bot_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    assert approve_cli.main(_args(ws), api=_api(bot=True)) == 1
    assert _written(ws).outcome == "approver_bot"


def test_unreadable_member_level_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    api = _api()
    api.json_map[f"{P}/members/all/101"] = {"__error__": 403}
    api.json_map["users/101"] = {"__error__": 403}
    assert approve_cli.main(_args(ws), api=api) == 1
    rec = _written(ws)
    assert rec.outcome == "approver_level" and rec.approver.access_level is None


def test_missing_user_variables_are_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    assert approve_cli.main(_args(ws, "", ""), api=_api()) == 1
    assert _written(ws).outcome == "approver_unknown"


def test_missing_exit_artifacts_are_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    (ws / "turnike" / "exit-proposal.json").unlink()
    assert approve_cli.main(_args(ws), api=_api()) == 1
    rec = _written(ws)
    assert rec.outcome == "inputs_missing" and "proposal" in rec.reason and rec.approves is None


def test_an_allow_record_has_nothing_to_approve(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    path = ws / "decisions" / f"exit-8-{PIPELINE}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "decision": "ALLOW", "hard_rules_fired": [], "explanations": []}), encoding="utf-8")
    assert approve_cli.main(_args(ws), api=_api()) == 1
    assert _written(ws).outcome == "nothing_to_approve"


def test_posting_failures_never_change_the_outcome(tmp_path: Path, capsys) -> None:
    class Refusing(FakeGitLab):
        def post_json(self, path, payload):
            raise GitLabError("POST notes: HTTP 403", 403)

    ws = _workspace(tmp_path)
    api = Refusing({"json": _api().json_map})
    api.json_map[NOTES] = {"__error__": 500}
    assert approve_cli.main(_args(ws), api=api) == 0
    assert _written(ws).status == "approved"
    assert "not posted" in capsys.readouterr().err


def test_without_a_token_the_role_cannot_be_read(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    assert approve_cli.main([*_args(ws), "--no-post"]) == 1  # no api: the CI script's no-token path
    rec = _written(ws)
    assert rec.outcome == "approver_level" and rec.approver.username == "berkay" and rec.approver.id == 101


def test_a_forged_login_variable_names_nobody(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    assert approve_cli.main(_args(ws, "x\n/merge @all", "101"), api=_api()) == 1
    rec = _written(ws)
    assert rec.outcome == "approver_unknown" and rec.approver.username == "" and rec.approver.id is None


def test_odd_api_answers_never_turn_an_approval_red(tmp_path: Path, capsys) -> None:
    class Odd(FakeGitLab):
        def post_json(self, path, payload):
            return ["not", "a", "note"]

    ws = _workspace(tmp_path)
    api = Odd({"json": _api(notes=[{"author": {"id": 77}, "body": MARKER}]).json_map})  # a note without an id
    assert approve_cli.main(_args(ws), api=api) == 0
    assert _written(ws).status == "approved" and "not posted (KeyError" in capsys.readouterr().err


def test_no_post_only_writes(tmp_path: Path) -> None:
    ws, api = _workspace(tmp_path), _api()
    assert approve_cli.main([*_args(ws), "--no-post"], api=api) == 0
    assert api.posts == [] and api.puts == [] and (ws / "turnike" / "approve-receipt.md").exists()


def test_unwritable_output_fails_the_job(tmp_path: Path, capsys) -> None:
    ws = _workspace(tmp_path)
    args = _args(ws)
    args[args.index("--out") + 1] = str(ws / "turnike" / "exit-proposal.json" / "nested.json")
    assert approve_cli.main(args, api=_api()) == 1
    assert "not written" in capsys.readouterr().err


def test_the_gate_cli_has_the_approve_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _workspace(tmp_path)
    seen = {}

    def fake_run(args):
        seen["mr"] = args.mr
        return 0

    monkeypatch.setattr(approve_cli, "run", fake_run)
    assert cli.main(["approve", *_args(ws)]) == 0 and seen == {"mr": 8}


def test_ci_job_is_manual_protected_and_bound_to_the_exit_job() -> None:
    root = POLICY_PATH.parent
    ci = yaml.safe_load((root / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["turnike-approve"]
    assert job["extends"] == ".turnike-gate" and job["script"] == ["sh ci/turnike-gate.sh approve"]
    assert job["needs"] == [{"job": "turnike-exit", "artifacts": True}]
    assert job["environment"]["name"] == "turnike-approval"
    rule = job["rules"][0]
    assert rule["when"] == "manual" and rule["allow_failure"] is True
    exit_rule = ci["turnike-exit"]["rules"][0]
    assert rule["if"] == exit_rule["if"] and rule["exists"] == exit_rule["exists"]
    script = (root / "ci" / "turnike-gate.sh").read_text(encoding="utf-8")
    assert "from gate.approve_cli import main" in script
    assert '--approver "${GITLAB_USER_LOGIN:-}" --approver-id "${GITLAB_USER_ID:-}"' in script
    assert '--stage "$HELD" --record "decisions/${HELD}-${IID}-${CI_PIPELINE_ID}.json" $PLAN' in script
    assert 'HELD=exit; PLAN="--proposal turnike/exit-proposal.json"' in script
    assert '[ -n "${TURNIKE_GITLAB_TOKEN:-}" ] || POST="--no-post"' in script
    assert subprocess.run(["sh", "-n", str(root / "ci" / "turnike-gate.sh")], check=False).returncode == 0


def test_ci_entry_approve_job_is_manual_and_bound_to_the_entry_job() -> None:
    """The entry hold's approval point (2026-10-19): on the MR pipeline, needs turnike-entry, same environment."""
    root = POLICY_PATH.parent
    ci = yaml.safe_load((root / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["turnike-approve-entry"]
    assert job["extends"] == ".turnike-gate" and job["script"] == ["sh ci/turnike-gate.sh approve-entry"]
    assert job["needs"] == [{"job": "turnike-entry", "artifacts": True}]
    assert job["environment"]["name"] == "turnike-approval"
    never, manual = job["rules"]
    assert never == ci["turnike-entry"]["rules"][0] and never["when"] == "never"
    assert manual["when"] == "manual" and manual["allow_failure"] is True
    assert manual["if"] == ci["turnike-entry"]["rules"][1]["if"]
    script = (root / "ci" / "turnike-gate.sh").read_text(encoding="utf-8")
    assert 'if [ "$STAGE" = "approve-entry" ]; then HELD=entry; PLAN=""; fi' in script


def test_a_marker_quoted_mid_note_is_not_this_jobs_receipt(tmp_path: Path, capsys) -> None:
    """A gate receipt can republish attacker text that contains the closing marker (quoted in a ground); only a
    note whose LAST line is the marker is this job's own earlier receipt (audit 2026-10-20)."""
    ws = _workspace(tmp_path)
    notes = [{"id": 8, "author": {"id": 77}, "body": f"gate receipt\n```text\nx{MARKER}\n```\n<!-- turnike-receipt stage=exit pipeline=1 -->"}]
    api = _api(notes=notes)
    assert approve_cli.main(_args(ws), api=api) == 0
    assert len(api.posts) == 1 and api.puts == []
    assert "posted" in capsys.readouterr().out
