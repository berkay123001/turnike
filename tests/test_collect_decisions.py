"""scripts/collect_decisions.py: fetch exactly the gate's files from MR gate jobs, never other paths."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from gate.gitlab_api import GitLabError
from tests.gitlab_fakes import FakeGitLab

ROOT = Path(__file__).resolve().parent.parent
RECORD = (ROOT / "tests" / "fixtures" / "sample_decisions" / "entry-102-20261014T180500Z.json").read_text(encoding="utf-8")
_spec = importlib.util.spec_from_file_location("collect_decisions", ROOT / "scripts" / "collect_decisions.py")
collect_decisions = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect_decisions)


class Files(FakeGitLab):
    def __init__(self, jobs, files):
        super().__init__({"json": {"projects/1/jobs": jobs}})
        self.files = files
        self.asked: list[str] = []

    def get_bytes(self, path: str) -> bytes:
        self.asked.append(path)
        if path not in self.files:
            raise GitLabError("HTTP 404", 404)
        return self.files[path].encode("utf-8")


def _job(jid, name, ref="refs/merge-requests/3/head", pid=99, artifacts=True):
    return {"id": jid, "name": name, "pipeline": {"id": pid, "ref": ref},
            "artifacts_file": {"filename": "artifacts.zip"} if artifacts else None}


def test_collects_the_three_gate_files_per_job(tmp_path: Path) -> None:
    jobs = [_job(5, "turnike-entry"), _job(6, "test"), _job(7, "turnike-exit", artifacts=False),
            _job(8, "turnike-exit", ref="main")]
    base = "projects/1/jobs/5/artifacts/"
    api = Files(jobs, {
        base + "decisions/entry-3-99.json": RECORD,
        base + "decisions/entry-3-99.provenance.json": "{}",
        base + "turnike/contexts/entry-3-99.json": "[1, 2]",  # not an object: skipped
    })
    assert collect_decisions.main(["--project", "1", "--out", str(tmp_path)], api=api) == 0
    got = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.json"))
    assert got == ["decisions/entry-3-99.json", "decisions/entry-3-99.provenance.json"]
    assert all(p.startswith(base) for p in api.asked)


def test_api_failure_leaves_empty_decisions(tmp_path: Path) -> None:
    api = FakeGitLab({})  # every path is a 404
    assert collect_decisions.main(["--project", "1", "--out", str(tmp_path)], api=api) == 0
    assert (tmp_path / "decisions").is_dir() and not any((tmp_path / "decisions").iterdir())


def test_forged_or_design_shaped_files_are_rejected(tmp_path: Path, capsys) -> None:
    base = "projects/1/jobs/5/artifacts/"
    design = {"id": "../../x", "gate": "entry", "decision": "ALLOW", "questions": {}, "at": "x", "mr": 3}
    api = Files([_job(5, "turnike-entry")], {
        base + "decisions/entry-3-99.json": json.dumps(design),
        base + "decisions/entry-3-99.provenance.json": "{}",
        base + "turnike/contexts/entry-3-99.json": json.dumps({"stage": "entry"}),
    })
    assert collect_decisions.main(["--project", "1", "--out", str(tmp_path)], api=api) == 0
    got = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.json"))
    assert got == ["decisions/entry-3-99.provenance.json"]
    err = capsys.readouterr().err
    assert "decisions/entry-3-99.json: rejected" in err and "turnike/contexts/entry-3-99.json: rejected" in err
