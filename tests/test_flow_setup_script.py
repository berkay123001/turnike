"""The Duo flow's setup_script (.gitlab/duo/agent-config.yml) run for real: which commit does the gate come from?

Only the commands that fetch and extract the gate run (no venv, no pip), against a local origin, with the trusted
directory moved into tmp_path. Every command runs even after one fails, so the result does not depend on whether the
platform stops at the first failing setup command.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TRUSTED = "/tmp/turnike-trusted"
SHELL = shutil.which("dash") or shutil.which("sh")
pytestmark = pytest.mark.skipif(not shutil.which("git") or not SHELL, reason="needs git and sh")
FILES = ("gate/__init__.py", "report/__init__.py", "report/sci.py", "server/__init__.py", "server/settings.py",
         "ci/turnike_flow_gate.py", "requirements-gate.txt")


def _git(cwd: Path, *args: str) -> None:
    env = {**os.environ, "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)


def _commit_gate(repo: Path, marker: str, message: str) -> None:
    for path in FILES:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("", encoding="utf-8")
    (repo / "gate" / "marker.py").write_text(f"WHO = {marker!r}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _fetch_commands() -> list[str]:
    """The setup commands up to the venv: clear the trusted directory, fetch, extract."""
    config = yaml.safe_load((ROOT / ".gitlab" / "duo" / "agent-config.yml").read_text(encoding="utf-8"))
    commands = []
    for command in config["setup_script"]:
        if "venv" in command:
            break
        commands.append(command)
    assert any("git fetch" in c for c in commands) and any("git archive" in c for c in commands)
    return commands


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """origin: `main` holds the gate; a tag `main` points at another gate. The workspace is a clone of origin."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _commit_gate(origin, "branch", "gate")
    _git(origin, "checkout", "-q", "-b", "loose")
    _commit_gate(origin, "tag", "loose gate")
    _git(origin, "tag", "main")
    _git(origin, "checkout", "-q", "main")
    work = tmp_path / "workspace"
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "mr")
    _commit_gate(work, "mr", "the MR's own gate")
    _git(work, "fetch", "-q", str(work), "mr")  # FETCH_HEAD names the MR head
    return work


def _setup(work: Path, default_branch: str = "main") -> Path:
    trusted = work.parent / "trusted"
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(work.parent), "GIT_CONFIG_NOSYSTEM": "1",
           "CI_DEFAULT_BRANCH": default_branch}
    for command in _fetch_commands():
        subprocess.run([SHELL, "-c", command.replace(TRUSTED, str(trusted))], cwd=work, env=env,
                       capture_output=True, text=True, timeout=60)
    return trusted / "gate" / "marker.py"


def test_the_gate_comes_from_the_default_branch_not_a_same_named_tag(workspace: Path) -> None:
    assert _setup(workspace).read_text(encoding="utf-8") == "WHO = 'branch'\n"


def test_a_failed_fetch_extracts_nothing(workspace: Path) -> None:
    """A stale FETCH_HEAD (here the MR head) is never extracted when the fetch of the default branch fails."""
    assert not _setup(workspace, default_branch="no-such-branch").exists()


ROUTED = ("entry.route", "exit.route", "verify.route", "summary.route", "cleanup.route", "mr_url.txt", "summary.md")


@pytest.mark.parametrize("config", [ROOT / ".gitlab" / "duo" / "agent-config.yml",
                                    ROOT / "component" / "agent-config.foreign.yml"], ids=["own", "foreign"])
def test_setup_first_removes_the_route_files_committed_on_the_mr_branch(tmp_path: Path, config: Path) -> None:
    """A gate step that fails before its Python starts leaves no MR-committed route behind for its router; the
    proposal and the approved plan are not the setup's to remove (the exit step validates / rewrites them)."""
    first = yaml.safe_load(config.read_text(encoding="utf-8"))["setup_script"][0]
    words = first.split()  # only ever run a plain removal of checkout-relative paths here, never the setup's /tmp work
    assert words[:2] == ["rm", "-f"] and all(w.startswith("turnike-flow/") and ".." not in w for w in words[2:])
    flow = tmp_path / "turnike-flow"
    flow.mkdir()
    for name in (*ROUTED, "proposal.json", "approved.json"):
        (flow / name).write_text("ALLOW", encoding="utf-8")
    done = subprocess.run([SHELL, "-c", first], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in flow.iterdir()) == ["approved.json", "proposal.json"]
    shutil.rmtree(flow)  # a checkout without turnike-flow/ at all: nothing to remove, and no failure either
    assert subprocess.run([SHELL, "-c", first], cwd=tmp_path, capture_output=True, timeout=30).returncode == 0
