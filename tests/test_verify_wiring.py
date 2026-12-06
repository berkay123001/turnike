"""Verify stage wiring outside the gate package: the CI job and script, the Pages export and console."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

import gate.verify_collect as verify_collect
from gate.cli import main as cli_main
from gate.policy import load_policy
from gate.schema import DecisionRecord
from tests import verify_fakes as vf

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
POLICY = load_policy(POLICY_PATH)
RECORD_NAME = f"verify-{vf.IID}-{vf.PIPELINE}.json"


def _replay_ci_edit(tmp_path: Path, monkeypatch) -> tuple[DecisionRecord, Path]:
    monkeypatch.setattr(verify_collect, "collect_security", vf.fake_security)
    bundle, _ = verify_collect.collect_bundle(vf.mr10_api(), vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE,
                                              vf.VERIFY_JOB)
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps({**bundle, "diffs": [*bundle["diffs"], vf.CI_EDIT]}), encoding="utf-8")
    out, ctx = tmp_path / RECORD_NAME, tmp_path / "ctx.json"
    assert cli_main(["verify", "--mr", str(vf.IID), "--commit", vf.SHA, "--plan", str(vf.EXIT_DIR), "--bundle", str(path),
                     "--policy", str(POLICY_PATH), "--out", str(out), "--context-out", str(ctx), "--now", vf.NOW]) == 20
    return DecisionRecord.model_validate_json(out.read_text(encoding="utf-8")), ctx


def test_pages_export_has_a_verify_record(tmp_path: Path, monkeypatch) -> None:
    from scripts.build_pages import check, convert_records
    record, ctx = _replay_ci_edit(tmp_path, monkeypatch)
    src, prov = tmp_path / "decisions", tmp_path / "contexts"
    src.mkdir(), prov.mkdir()
    (src / RECORD_NAME).write_text(record.model_dump_json(indent=2))
    (prov / RECORD_NAME).write_text(ctx.read_text())
    (out,) = convert_records(src, prov, POLICY)
    check(out, RECORD_NAME)
    assert (out["id"], out["gate"], out["decision"], out["pipeline"]) == ("V3260", "verify", "BLOCK", vf.PIPELINE)
    assert out["ticket_lines"][0].startswith("commit 6780e923 → app/main.py +1 more")
    assert out["questions"]["blast_radius"]["level"] == "high"
    assert any(g["head"] == "rule verify_control_weakening" for g in out["grounds"])


def test_console_knows_the_verify_stage() -> None:
    page = (ROOT / "pages" / "index.html").read_text(encoding="utf-8")
    assert "{ ENTRY: 'ENTRY', VERIFY: 'VERIFY' }" in page and "'VF'" in page


def test_collect_decisions_gathers_the_verify_job() -> None:
    from scripts.collect_decisions import GATE_JOBS, wanted_files
    job = {"name": "turnike-verify", "pipeline": {"id": vf.PIPELINE, "ref": "refs/merge-requests/10/head"}}
    assert "turnike-verify" in GATE_JOBS
    assert wanted_files(job)[0] == RECORD_NAME.join(("decisions/", ""))


def test_ci_job_and_script_wiring() -> None:
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["turnike-verify"]
    assert job["script"] == ["sh ci/turnike-gate.sh verify"] and job["allow_failure"] == {"exit_codes": [10, 30]}
    assert "^turnike: fix" in job["rules"][0]["if"] and job["rules"][0]["exists"] == ["turnike-flow/proposal.json"]
    script = (ROOT / "ci" / "turnike-gate.sh").read_text(encoding="utf-8")
    assert 'verify --mr "$IID" --commit "${CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:-$CI_COMMIT_SHA}" --plan auto' in script
    assert "gate.verify_revert" in script
