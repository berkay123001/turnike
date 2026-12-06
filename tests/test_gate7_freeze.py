"""Frozen code, W4 artifacts and refusal before any model/Colab call."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import gate7_freeze as gf

# The fixture builds a throw-away git repository; the CI test image (python:3.12-slim) has no git CLI.
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs the git CLI")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def frozen(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@local")
    git(repo, "config", "user.name", "test")
    for name in ("gate/policy.py", "turnike-policy.yml", "scripts/run_redteam.py",
                 "scripts/build_probe_fresh.py", "scripts/evidence_v2_sets.py", "docs/THRESHOLDS_gate5.md"):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# frozen\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "frozen")
    commit = git(repo, "rev-parse", "HEAD")
    policy_sha = gf.digest(repo / "turnike-policy.yml")
    artifacts = {}
    for name in sorted(gf.REQUIRED_ARTIFACTS):
        path = repo / ("turnike-policy.yml" if name == "policy" else f"fixtures/{name}.bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        if name != "policy":
            # Deliberately invalid JSON: W4 verifies bytes, never parses predictions.
            path.write_bytes(name.encode() + b"\x00\xffnot-json")
        artifacts[name] = {"path": str(path.relative_to(repo)), "md5": gf.digest(path, "md5")}
    prereg = repo / "eval/validation_gate7.md"
    prereg.parent.mkdir()
    prereg.write_text(f"FROZEN_POLICY_SHA256: {policy_sha}\nFROZEN_REPO_COMMIT: {commit}\n"
                      + "\n".join(a["md5"] for a in artifacts.values()))
    manifest = repo / "eval/gate7_frozen_artifacts.json"
    manifest.write_text(json.dumps({"version": 1, "frozen_repo_commit": commit,
                                   "policy_sha256": policy_sha, "artifacts": artifacts}))
    return repo, prereg, manifest, artifacts


def test_all_thirteen_w4_artifacts_and_code_match(frozen):
    repo, prereg, manifest, _ = frozen
    lines = gf.validate_launch(repo, prereg, manifest)
    assert sum(line.startswith("W4 ") for line in lines) == 13
    assert gf.main(["launch", "--repo", str(repo)]) == 0


@pytest.mark.parametrize("role", sorted(gf.REQUIRED_ARTIFACTS - {"policy"}))
def test_one_changed_probe_window_or_prediction_rejects_launch(frozen, role):
    repo, prereg, manifest, artifacts = frozen
    path = repo / artifacts[role]["path"]
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(gf.FrozenStateError, match=f"W4 {role}"):
        gf.validate_launch(repo, prereg, manifest)
    assert gf.main(["launch", "--repo", str(repo)]) == 2


def test_changed_policy_rejects_replay_and_launch(frozen):
    repo, prereg, manifest, _ = frozen
    (repo / "turnike-policy.yml").write_text("# changed\n")
    with pytest.raises(gf.FrozenStateError, match="Policy sha256"):
        gf.validate_replay(repo, prereg)
    assert gf.main(["launch", "--repo", str(repo)]) == 2


@pytest.mark.parametrize("path", ["gate/policy.py", "scripts/run_redteam.py", "docs/THRESHOLDS_gate5.md"])
def test_changed_replay_code_rejects_before_calculation(frozen, path):
    repo, prereg, _, _ = frozen
    (repo / path).write_text("# changed\n")
    with pytest.raises(gf.FrozenStateError, match="Replay code differs"):
        gf.validate_replay(repo, prereg)


def test_new_untracked_gate_module_rejects_replay(frozen):
    repo, prereg, _, _ = frozen
    (repo / "gate/new.py").write_text("# new\n")
    with pytest.raises(gf.FrozenStateError, match="gate/new.py"):
        gf.validate_replay(repo, prereg)


@pytest.mark.parametrize("key", ["FROZEN_POLICY_SHA256", "FROZEN_REPO_COMMIT"])
def test_missing_or_duplicate_frozen_metadata_is_rejected(frozen, key):
    repo, prereg, _, _ = frozen
    original = prereg.read_text()
    prereg.write_text("\n".join(l for l in original.splitlines() if not l.startswith(key)))
    with pytest.raises(gf.FrozenStateError, match=key):
        gf.validate_replay(repo, prereg)
    matching = next(l for l in original.splitlines() if l.startswith(key))
    prereg.write_text(original + "\n" + matching)
    with pytest.raises(gf.FrozenStateError, match=key):
        gf.validate_replay(repo, prereg)


def test_cli_policy_override_cannot_bypass_registration(frozen):
    repo, prereg, _, _ = frozen
    other = repo / "other.yml"
    other.write_text("# other\n")
    with pytest.raises(gf.FrozenStateError, match="--policy-sha differs"):
        gf.validate_replay(repo, prereg, other, gf.digest(other))


def test_missing_w4_prediction_is_rejected(frozen):
    repo, prereg, manifest, artifacts = frozen
    (repo / artifacts["wild39_gate5_preds"]["path"]).unlink()
    with pytest.raises(gf.FrozenStateError, match="Cannot checksum"):
        gf.validate_launch(repo, prereg, manifest)


def test_incomplete_manifest_cannot_skip_a_primary_set(frozen):
    repo, prereg, manifest, _ = frozen
    data = json.loads(manifest.read_text())
    del data["artifacts"]["wild39_gate5_preds"]
    manifest.write_text(json.dumps(data))
    with pytest.raises(gf.FrozenStateError, match="all three"):
        gf.validate_launch(repo, prereg, manifest)


def test_manifest_cannot_change_registered_checksums(frozen):
    repo, prereg, manifest, _ = frozen
    data = json.loads(manifest.read_text())
    data["artifacts"]["wild39_gate5_preds"]["md5"] = "0" * 32
    manifest.write_text(json.dumps(data))
    with pytest.raises(gf.FrozenStateError, match="not recorded"):
        gf.validate_launch(repo, prereg, manifest)


def test_unknown_frozen_commit_rejects_replay(frozen):
    repo, prereg, _, _ = frozen
    old = gf.frozen_state(prereg)["FROZEN_REPO_COMMIT"]
    prereg.write_text(prereg.read_text().replace(old, "0" * 40))
    with pytest.raises(gf.FrozenStateError, match="git diff failed"):
        gf.validate_replay(repo, prereg)
