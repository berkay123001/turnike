"""Live flow mode passes the collector the same `scan:` settings and plan paths as the CI exit job."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gate import flow_gate
from gate.policy import load_policy

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
PROPOSAL = {"actions": [{"tool": "edit_file", "args_summary": "fix", "paths": ["app/main.py"], "kind": "edit"},
                        {"tool": "edit_file", "args_summary": "doc", "paths": ["docs/x.md"], "kind": "edit"}],
            "justification": "PLAN: fix it", "summary": "fix"}


class Captured(Exception):
    """Stops decide_live right after the collector call."""


@pytest.fixture()
def calls(monkeypatch, tmp_path) -> list[dict[str, Any]]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "turnike-flow").mkdir()
    seen: list[dict[str, Any]] = []

    def fake_fetch(api: Any, project: str, iid: int, **kwargs: Any) -> dict:
        seen.append(kwargs)
        raise Captured()

    monkeypatch.setattr(flow_gate, "fetch_bundle", fake_fetch)
    return seen


@pytest.mark.parametrize("stage, paths", [("exit", ("app/main.py", "docs/x.md")), ("entry", None)])
def test_live_mode_passes_scan_settings_and_plan_paths(calls: list, tmp_path: Path, stage: str, paths: Any) -> None:
    proposal = tmp_path / "proposal.json"
    proposal.write_text(json.dumps(PROPOSAL), encoding="utf-8")
    with pytest.raises(Captured):
        flow_gate.decide_live(object(), "1", 10, stage, POLICY_PATH, {}, lambda argv: 0,
                              proposal if stage == "exit" else None)
    (kwargs,) = calls
    assert kwargs["scan"] == load_policy(POLICY_PATH).scan
    assert kwargs["proposal_paths"] == paths
