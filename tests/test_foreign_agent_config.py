"""component/agent-config.foreign.yml: the flow's trusted setup for a project that is not the Turnike repository."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
OWN = ROOT / ".gitlab" / "duo" / "agent-config.yml"
FOREIGN = ROOT / "component" / "agent-config.foreign.yml"


def _archive_paths(text: str) -> list[str]:
    """The gate files the own config extracts (git archive) or the foreign config downloads (one archive per path)."""
    own = re.search(r"archive FETCH_HEAD ([^|]+)\| tar", text)
    return own.group(1).split() if own else re.search(r"for p in ([^;]+); do", text).group(1).split()


def test_foreign_setup_pins_one_turnike_commit_and_never_reads_the_project_under_review() -> None:
    text = FOREIGN.read_text(encoding="utf-8")
    pins = set(re.findall(r"\b[0-9a-f]{40}\b", text))
    assert len(pins) == 1, pins  # one full object id, in the comment and in both fetch and check
    (sha,) = pins
    steps = yaml.safe_load(text)["setup_script"]
    download = next(s for s in steps if "repository/archive.tar" in s)
    assert f"archive.tar?sha={sha}&path=$p" in download  # every archive is cut from the pin ...
    assert f"case \"$top\" in showcase-{sha}-{sha}-*) ;; *)" in download  # ... and checked to be, before extraction
    assert "--strip-components=1" in download and "|| exit 1" in download
    assert "origin" not in download and "CI_DEFAULT_BRANCH" not in text  # not the project under review, not a moving ref
    assert "refs/tags" not in text and "refs/heads" not in text


def test_foreign_setup_extracts_the_same_files_and_builds_the_same_venv_as_the_own_config() -> None:
    own, foreign = OWN.read_text(encoding="utf-8"), FOREIGN.read_text(encoding="utf-8")
    assert _archive_paths(own) == _archive_paths(foreign)
    own_steps, foreign_steps = (yaml.safe_load(t)["setup_script"] for t in (own, foreign))
    assert own_steps[-3:] == foreign_steps[-3:]  # venv, pip install, import check are identical


# The archive's top directory name says which commit GitLab claims to have cut, not what the bytes are (Codex audit
# 2026-10-19, finding 2): the file carries the content digest of the pinned files, written with the pin.
sys.path.insert(0, str(ROOT / "scripts"))
import foreign_pin  # noqa: E402

_PLACEHOLDER = "0" * 64
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git needed (the CI test image has none)")


def _pin_is_local(pin: str) -> bool:
    return subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{pin}^{{commit}}"], capture_output=True).returncode == 0


def test_foreign_setup_checks_the_content_digest_before_declaring_the_files_ready() -> None:
    text = FOREIGN.read_text(encoding="utf-8")
    digest = foreign_pin.read_digest(text)
    assert digest != _PLACEHOLDER
    download = next(s for s in yaml.safe_load(text)["setup_script"] if "repository/archive.tar" in s)
    check = download.index("xargs sha256sum | sha256sum")
    assert download.index("done; ") < check < download.index(f'[ "$sum" = "{digest}" ] ||') < download.index("exit 1; }")
    assert check < download.index("turnike gate files from commit")  # the ready line comes after the check
    assert "find gate report server ci requirements-gate.txt -type f | LC_ALL=C sort" in download
    tops = {p.split("/")[0] for p in foreign_pin.archive_paths(text)}
    assert tops == {"gate", "report", "server", "ci", "requirements-gate.txt"}  # the find list covers every path


@needs_git
def test_foreign_setup_digest_is_that_of_the_pinned_commit() -> None:
    text = FOREIGN.read_text(encoding="utf-8")
    pin = foreign_pin.read_pin(text)
    if not _pin_is_local(pin):
        pytest.skip(f"pinned commit {pin[:8]} is not in this (shallow) clone")
    assert foreign_pin.tree_digest(pin, foreign_pin.archive_paths(text)) == foreign_pin.read_digest(text)
    assert foreign_pin.check()


@pytest.mark.skipif(any(shutil.which(t) is None for t in ("git", "sha256sum", "find", "xargs", "tar")), reason="git and coreutils needed")
def test_tree_digest_agrees_with_the_sandbox_pipeline(tmp_path: Path) -> None:
    """The Python digest (git archive, tarfile) and the shell pipeline the setup runs give the same value for HEAD."""
    text = FOREIGN.read_text(encoding="utf-8")
    paths = foreign_pin.archive_paths(text)
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", "HEAD", *paths], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(tmp_path)], input=tar, check=True)
    pipeline = ("find gate report server ci requirements-gate.txt -type f | LC_ALL=C sort | xargs sha256sum | sha256sum "
                "| cut -d' ' -f1")
    shell = subprocess.run(["sh", "-c", pipeline], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()
    assert shell == foreign_pin.tree_digest("HEAD", paths)
    (tmp_path / "gate" / "__init__.py").write_bytes(b"# tampered\n")  # one changed byte changes the digest
    assert subprocess.run(["sh", "-c", pipeline], cwd=tmp_path, capture_output=True, text=True).stdout.strip() != shell


@needs_git
def test_update_rewrites_pin_and_digest_together(tmp_path: Path) -> None:
    copy = tmp_path / "agent-config.foreign.yml"
    copy.write_text(FOREIGN.read_text(encoding="utf-8"), encoding="utf-8")
    pin, digest = foreign_pin.update("HEAD", path=copy)
    text = copy.read_text(encoding="utf-8")
    assert pin == foreign_pin.resolve_commit("HEAD") and foreign_pin.read_pin(text) == pin
    assert foreign_pin.read_digest(text) == digest == foreign_pin.tree_digest("HEAD", foreign_pin.archive_paths(text))
    assert text.count(pin) == FOREIGN.read_text(encoding="utf-8").count(foreign_pin.read_pin(FOREIGN.read_text(encoding="utf-8")))
