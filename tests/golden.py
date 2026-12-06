"""Golden files: read them, and write them only when asked to (TURNIKE_REGEN_GOLDEN=1).

A golden file that is missing fails the test. Writing it silently would make the test compare the output with
itself and pass, so a deleted or misnamed golden could never catch a change.

    TURNIKE_REGEN_GOLDEN=1 python -m pytest -q tests/test_export_design.py   # rewrite, then review the diff
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

REGEN_ENV = "TURNIKE_REGEN_GOLDEN"


def regenerating() -> bool:
    """Read at call time, so a test can set or clear it with monkeypatch."""
    return os.environ.get(REGEN_ENV) == "1"


def golden_text(target: Path, actual: str) -> str:
    """The golden file's text. With TURNIKE_REGEN_GOLDEN=1 it is (re)written from `actual` first."""
    if regenerating():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(actual, encoding="utf-8")
    elif not target.exists():
        pytest.fail(f"golden file {target} is missing: run the test with {REGEN_ENV}=1 to write it, "
                    "then review and commit it", pytrace=False)
    return target.read_text(encoding="utf-8")
