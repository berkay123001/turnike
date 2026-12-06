"""The trusted state of one flow run: /tmp/turnike-trusted/state, outside the repository workspace.

External audit, 2026-10-20, finding 6: the executor step (an LLM with edit_file in the workspace) can rewrite
anything under turnike-flow/, so a prompt-injected executor could plant `exit.decision.json`, an approval file
or `mr_url.txt` and have the summary note state an invented verdict or approver, or go to another MR. The
executor's file tools reach only the workspace; this directory sits next to the trusted gate install that the
setup_script recreates (`rm -rf /tmp/turnike-trusted`) before every run, so nothing carries over between runs.

Every gate stage writes its result twice: the workspace copy under turnike-flow/ (the flow's routers, the
receipts and the executor's approved plan read it) and the authoritative copy here. Whatever reports or decides
later (the summary note, the verify step's anchor) reads the trusted copy and treats a missing one as "not run";
it never falls back to the workspace copy.

TURNIKE_TRUSTED_DIR moves the whole trusted root (tests, local runs); TURNIKE_TRUSTED_STATE moves only this
directory.
"""
from __future__ import annotations

import os
from pathlib import Path

TRUSTED_ROOT = Path("/tmp/turnike-trusted")
STATE_DIR = "state"
ROOT_ENV = "TURNIKE_TRUSTED_DIR"
STATE_ENV = "TURNIKE_TRUSTED_STATE"


def trusted_root() -> Path:
    """The trusted gate install (venv, gate code, state)."""
    return Path(os.environ.get(ROOT_ENV) or TRUSTED_ROOT)


def trusted_state() -> Path:
    """The authoritative copies of this run's stage results."""
    override = os.environ.get(STATE_ENV)
    return Path(override) if override else trusted_root() / STATE_DIR


def write_state(name: str, text: str, workdir: Path) -> None:
    """Write one stage result: the trusted copy first (authoritative), then the workspace copy."""
    state = trusted_state()
    state.mkdir(parents=True, exist_ok=True)
    (state / name).write_text(text, encoding="utf-8")
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / name).write_text(text, encoding="utf-8")


def drop_state(name: str, workdir: Path) -> None:
    """Remove both copies of a stage result (a stale one must never be read as this run's)."""
    (trusted_state() / name).unlink(missing_ok=True)
    (workdir / name).unlink(missing_ok=True)


def read_trusted(name: str) -> str | None:
    """The trusted copy of a stage result; None when that stage left none (not run, or never finished)."""
    path = trusted_state() / name
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")
