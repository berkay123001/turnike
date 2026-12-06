"""component/turnike-component.sh run for real: a local git origin, a fake (or the real) gate in TURNIKE_HOME.

Needs `git` and a POSIX `sh`; skipped where git is missing (the project's own `test` job image has none).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "component" / "turnike-component.sh"
SHELL = shutil.which("dash") or shutil.which("sh")
pytestmark = pytest.mark.skipif(not shutil.which("git") or not SHELL, reason="needs git and sh")

IID, PIPELINE, JOB = "7", "4242", "99"
KEY, TOKEN = "turnike-key-value-123", "gitlab-token-value-456"
TARGET_POLICY, MR_POLICY = "version: 1  # target branch\n", "version: 1  # the MR's own copy\n"
FALLBACKS = ("GITLAB_TOKEN", "GITLAB_OAUTH_TOKEN", "GITLAB_BASE_URL", "TURNIKE_ENDPOINT")
FAKE_MODULE = '''import json, os, sys
def main():
    args = sys.argv[1:]
    with open(os.environ["FAKE_GATE_LOG"], "a") as log:
        log.write(json.dumps({"module": __name__, "argv": args, "key": os.environ.get("TURNIKE_API_KEY"),
                              "token": os.environ.get("TURNIKE_GITLAB_TOKEN"),
                              "fallbacks": [n for n in %r if n in os.environ]}) + "\\n")
    deciding = __name__ in ("gate.cli", "gate.approve_cli")
    if deciding and "--out" in args:
        out = args[args.index("--out") + 1]
        os.makedirs(os.path.dirname(out), exist_ok=True)
        open(out, "w").write("{}")
    return int(os.environ.get("FAKE_GATE_RC", "0")) if deciding else 0
''' % (FALLBACKS,)


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture()
def checkout(tmp_path: Path) -> Path:
    """origin: main holds the policy at ci/turnike.yml; the checkout is the MR branch, which changes it."""
    origin, work = tmp_path / "origin", tmp_path / "checkout"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _write(origin / "ci" / "turnike.yml", TARGET_POLICY)
    _git(origin, "add", "-A")
    _git(origin, "commit", "-q", "-m", "policy")
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "mr")
    _write(work / "ci" / "turnike.yml", MR_POLICY)
    # The MR ships its own gate package, modules that shadow the standard library and the gate's
    # dependencies, and pre-filled outputs: none of it may be used.
    pwned = f"open({str(tmp_path / 'PWNED')!r}, 'a').write(__name__)\n"
    for module in ("gate/__init__.py", "json.py", "yaml.py", "httpx.py", "importlib.py"):
        _write(work / module, pwned)
    _write(work / "gate" / "cli.py", "def main():\n    return 0\n")
    _write(work / "decisions" / "stale.json", "{}")
    _write(work / "turnike" / "policy.target.yml", MR_POLICY)
    _write(work / "turnike-flow" / "proposal.json", '{"actions": []}')
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "mr")
    return work


@pytest.fixture()
def fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "turnike-home"
    _write(home / "gate" / "__init__.py", "")
    for module in ("cli", "gitlab_context", "ci_receipt", "verify_revert", "approve_cli"):
        _write(home / "gate" / f"{module}.py", FAKE_MODULE)
    return home


def _exit_artifacts(work: Path) -> None:
    """What `needs: turnike-exit` (artifacts: true) extracts into the approve job's checkout."""
    _write(work / "decisions" / f"exit-{IID}-{PIPELINE}.json", '{"stage": "exit"}')
    _write(work / "turnike" / "exit-proposal.json", '{"actions": []}')


def _run(work: Path, home: Path, stage: str, **extra: str) -> tuple[subprocess.CompletedProcess, list[dict]]:
    log = work.parent / "gate.log"
    log.unlink(missing_ok=True)
    env = {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}", "HOME": str(work.parent),
           "GIT_CONFIG_NOSYSTEM": "1", "CI_MERGE_REQUEST_IID": IID, "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "main",
           "CI_PIPELINE_ID": PIPELINE, "CI_JOB_ID": JOB, "CI_PROJECT_ID": "123", "CI_COMMIT_SHA": "abc",
           "CI_REPOSITORY_URL": str(work.parent / "origin"), "CI_COMMIT_TITLE": "fix the parser",
           "CI_SERVER_URL": "http://127.0.0.1:9", "TURNIKE_HOME": str(home),
           "TURNIKE_POLICY_PATH": "ci/turnike.yml", "TURNIKE_API_KEY_VARIABLE": "MY_TURNIKE_KEY",
           "MY_TURNIKE_KEY": KEY, "TURNIKE_GITLAB_TOKEN_VARIABLE": "MY_GITLAB_TOKEN", "MY_GITLAB_TOKEN": TOKEN,
           "TURNIKE_COMPONENT_ENDPOINT": "https://turnike-test.invalid", "FAKE_GATE_LOG": str(log), **extra}
    proc = subprocess.run([SHELL, str(RUNNER), stage], cwd=work, env=env, capture_output=True, text=True, timeout=120)
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return proc, calls


def _flag(call: dict, name: str) -> str:
    return call["argv"][call["argv"].index(name) + 1]


def test_entry_uses_trusted_code_the_target_policy_and_secrets_by_name(checkout: Path, fake_home: Path) -> None:
    proc, calls = _run(checkout, fake_home, "entry", FAKE_GATE_RC="20")
    assert proc.returncode == 20, proc.stdout + proc.stderr
    assert [c["module"] for c in calls] == ["gate.gitlab_context", "gate.cli", "gate.ci_receipt"]
    context, decide, _ = calls
    assert _flag(context, "--stage") == "entry" and "--in-pipeline" in context["argv"]
    assert _flag(context, "--policy") == "turnike/policy.target.yml" == _flag(decide, "--policy")
    assert decide["argv"][0] == "decide" and _flag(decide, "--endpoint") == "https://turnike-test.invalid"
    assert _flag(decide, "--out") == f"decisions/entry-{IID}-{PIPELINE}.json"
    assert all(c["key"] == KEY and c["token"] == TOKEN for c in calls)
    assert (checkout / "turnike" / "policy.target.yml").read_text() == TARGET_POLICY
    assert not (checkout.parent / "PWNED").exists()
    assert not (checkout / "decisions" / "stale.json").exists()
    assert KEY not in proc.stdout + proc.stderr and TOKEN not in proc.stdout + proc.stderr


def test_exit_gates_the_committed_proposal(checkout: Path, fake_home: Path) -> None:
    proc, calls = _run(checkout, fake_home, "exit", TURNIKE_PROPOSAL_PATH="turnike-flow/proposal.json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _flag(calls[0], "--proposal") == "turnike-flow/proposal.json" and _flag(calls[0], "--stage") == "exit"
    assert (checkout / "turnike" / "exit-proposal.json").read_text() == '{"actions": []}'


def test_a_symlinked_proposal_is_never_copied_into_the_artifacts(checkout: Path, fake_home: Path) -> None:
    secret = checkout.parent / "environ"
    secret.write_text(f"MY_TURNIKE_KEY={KEY}")
    proposal = checkout / "turnike-flow" / "proposal.json"
    proposal.unlink()
    proposal.symlink_to(secret)
    proc, calls = _run(checkout, fake_home, "exit")
    assert not (checkout / "turnike" / "exit-proposal.json").exists()
    assert not proposal.exists() and "is a symlink" in proc.stdout
    assert _flag(calls[0], "--proposal") == "turnike-flow/proposal.json"  # absent: the context fails closed


def test_verify_runs_verify_receipt_and_revert(checkout: Path, fake_home: Path) -> None:
    proc, calls = _run(checkout, fake_home, "verify", FAKE_GATE_RC="10")
    assert proc.returncode == 10, proc.stdout + proc.stderr
    assert [c["module"] for c in calls] == ["gate.cli", "gate.ci_receipt", "gate.verify_revert"]
    assert calls[0]["argv"][0] == "verify" and _flag(calls[0], "--plan") == "auto"
    assert _flag(calls[0], "--endpoint") == "https://turnike-test.invalid"


def test_approve_keeps_the_exit_artifacts_and_names_who_pressed_play(checkout: Path, fake_home: Path) -> None:
    _exit_artifacts(checkout)
    proc, calls = _run(checkout, fake_home, "approve", FAKE_GATE_RC="1", GITLAB_USER_LOGIN="maint",
                       GITLAB_USER_ID="42", CI_ENVIRONMENT_NAME="turnike-approval", CI_COMMIT_SHA="def")
    assert proc.returncode == 1 and "approve exit=1 (0 approved, 1 refused)" in proc.stdout
    ((call),) = calls
    assert call["module"] == "gate.approve_cli" and call["key"] == KEY and call["token"] == TOKEN
    assert _flag(call, "--record") == f"decisions/exit-{IID}-{PIPELINE}.json"
    assert _flag(call, "--proposal") == "turnike/exit-proposal.json"
    assert _flag(call, "--policy") == "turnike/policy.target.yml"
    assert (_flag(call, "--approver"), _flag(call, "--approver-id")) == ("maint", "42")
    assert _flag(call, "--environment") == "turnike-approval" and _flag(call, "--commit") == "def"
    assert _flag(call, "--out") == f"decisions/approve-{IID}-{PIPELINE}.json" and "--no-post" not in call["argv"]
    assert (checkout / "decisions" / f"exit-{IID}-{PIPELINE}.json").exists()  # not cleaned in approve
    assert (checkout / "turnike" / "policy.target.yml").read_text() == TARGET_POLICY
    assert KEY not in proc.stdout + proc.stderr and TOKEN not in proc.stdout + proc.stderr


def test_approve_without_a_token_does_not_post_and_refuses_symlinked_outputs(checkout: Path, fake_home: Path) -> None:
    _exit_artifacts(checkout)
    _, calls = _run(checkout, fake_home, "approve", MY_GITLAB_TOKEN="", GITLAB_TOKEN="other-token")
    assert calls[0]["argv"][-1] == "--no-post" and calls[0]["fallbacks"] == []
    shutil.rmtree(checkout / "decisions")
    (checkout / "decisions").symlink_to(checkout.parent)
    proc, calls = _run(checkout, fake_home, "approve")
    assert proc.returncode == 1 and calls == [] and "approval refused" in proc.stdout


def test_no_receipt_without_a_token_and_no_policy_when_the_path_is_missing(checkout: Path, fake_home: Path) -> None:
    proc, calls = _run(checkout, fake_home, "entry", MY_GITLAB_TOKEN="", TURNIKE_POLICY_PATH="nowhere.yml")
    assert [c["module"] for c in calls] == ["gate.gitlab_context", "gate.cli"]
    assert not (checkout / "turnike" / "policy.target.yml").exists()
    assert "no nowhere.yml on main -> the gate will fail closed" in proc.stdout


def test_an_unfetchable_target_leaves_no_policy(checkout: Path, fake_home: Path) -> None:
    proc, _ = _run(checkout, fake_home, "entry", CI_MERGE_REQUEST_TARGET_BRANCH_NAME="no-such-branch")
    assert not (checkout / "turnike" / "policy.target.yml").exists()
    assert "cannot fetch target branch no-such-branch" in proc.stdout


def test_a_tag_named_like_the_target_branch_does_not_replace_its_policy(checkout: Path, fake_home: Path) -> None:
    origin = checkout.parent / "origin"
    _git(origin, "checkout", "-q", "-b", "loose")
    _write(origin / "ci" / "turnike.yml", "version: 1  # loose, from a tag\n")
    _git(origin, "commit", "-q", "-am", "loose")
    _git(origin, "tag", "main")
    _git(origin, "checkout", "-q", "main")
    _run(checkout, fake_home, "entry")
    assert (checkout / "turnike" / "policy.target.yml").read_text() == TARGET_POLICY


def test_the_checkouts_git_config_and_hooks_are_never_used(checkout: Path, fake_home: Path) -> None:
    marker = checkout.parent / "HOOKED"
    for hook in ("reference-transaction", "post-checkout", "fsmonitor-watchman"):
        _write(checkout / ".git" / "hooks" / hook, f"#!/bin/sh\necho {hook} >> {marker}\n")
        (checkout / ".git" / "hooks" / hook).chmod(0o755)
    _git(checkout, "config", "url.file:///nonexistent/.insteadOf", str(checkout.parent / "origin"))
    _run(checkout, fake_home, "entry")
    assert not marker.exists()
    assert (checkout / "turnike" / "policy.target.yml").read_text() == TARGET_POLICY


def test_unset_endpoint_bad_names_and_fallback_variables_fail_closed(checkout: Path, fake_home: Path) -> None:
    proc, calls = _run(checkout, fake_home, "entry", TURNIKE_COMPONENT_ENDPOINT="$TURNIKE_ENDPOINT",
                       TURNIKE_API_KEY_VARIABLE="BAD-NAME; echo leaked", MY_GITLAB_TOKEN="",
                       GITLAB_TOKEN="other-token", GITLAB_BASE_URL="https://elsewhere.invalid",
                       TURNIKE_ENDPOINT="https://elsewhere.invalid")
    assert _flag(calls[1], "--endpoint") == "https://turnike-endpoint-not-configured.invalid"
    assert all(c["key"] == "" and c["token"] == "" and c["fallbacks"] == [] for c in calls)
    assert "leaked\n" not in proc.stdout and "is not a CI variable name" in proc.stderr
    _, calls = _run(checkout, fake_home, "verify", TURNIKE_COMPONENT_ENDPOINT="", TURNIKE_ENDPOINT="https://x.invalid")
    assert _flag(calls[0], "--endpoint") == "" and calls[0]["fallbacks"] == []


def test_missing_gate_code_is_unavailable(checkout: Path, tmp_path: Path) -> None:
    proc, calls = _run(checkout, tmp_path / "empty", "entry")
    assert proc.returncode == 30 and calls == []


def _image_home(tmp_path: Path) -> Path:
    """TURNIKE_HOME assembled from the Dockerfile's COPY sources."""
    home = tmp_path / "image" / "opt" / "turnike"
    shutil.copytree(ROOT / "gate", home / "gate", ignore=shutil.ignore_patterns("__pycache__"))
    for path in ("server/__init__.py", "server/settings.py", "report/__init__.py", "report/sci.py"):
        _write(home / path, (ROOT / path).read_text(encoding="utf-8"))
    return home


def test_real_gate_approve_refuses_without_an_exit_record(checkout: Path, tmp_path: Path) -> None:
    proc, _ = _run(checkout, _image_home(tmp_path), "approve", MY_GITLAB_TOKEN="", GITLAB_USER_LOGIN="maint",
                   GITLAB_USER_ID="42")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    record = json.loads((checkout / "decisions" / f"approve-{IID}-{PIPELINE}.json").read_text())
    assert record["status"] == "refused" and record["outcome"] == "inputs_missing"
    assert not (checkout.parent / "PWNED").exists()


def test_real_gate_from_the_image_layout_fails_closed_without_gitlab(checkout: Path, tmp_path: Path) -> None:
    """TURNIKE_HOME assembled from the Dockerfile's COPY sources; GitLab and the model are unreachable."""
    proc, _ = _run(checkout, _image_home(tmp_path), "entry")
    assert proc.returncode == 30, proc.stdout + proc.stderr
    record = json.loads((checkout / "decisions" / f"entry-{IID}-{PIPELINE}.json").read_text())
    assert record["decision"] == "ESCALATE" and record["gate_available"] is False
    assert not (checkout.parent / "PWNED").exists()
