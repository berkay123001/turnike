"""Golden and schema tests for gate/export_design.py (gate record -> design record, sci -> design sci)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from gate.export_design import export_design, export_sci, is_design_record, is_design_sci
from gate.policy import load_policy
from gate.schema import DecisionRecord
from report.sci import compute_sci_report, load_decision_records
from tests.golden import REGEN_ENV, golden_text

ROOT = Path(__file__).resolve().parent.parent
GATE_DIR = ROOT / "tests" / "fixtures" / "sample_decisions"
GOLDEN = ROOT / "tests" / "fixtures" / "design_golden"
DESIGN = ROOT / "Design" / "turnike-pages"
POLICY = load_policy(ROOT / "turnike-policy.yml")
GATE_FILES = sorted(GATE_DIR.glob("*.json"))
# Fields the repo adds on top of Berkay's record/sci shape (the page and receipt read them when present).
EXTRA_RECORD_KEYS = {"deferred"}
EXTRA_SCI_KEYS = {"run": {"flows_deferred_at_entry"}}
# Design/ holds Berkay's local sample run and is gitignored, so CI has no copy of it.
needs_design = pytest.mark.skipif(not (DESIGN / "decisions").is_dir(), reason="Design/ samples are local only")


def _record(path: Path) -> DecisionRecord:
    return DecisionRecord.model_validate_json(path.read_text(encoding="utf-8"))


def _provenance(path: Path) -> dict | None:
    side = GOLDEN / f"{path.stem.split('-2026')[0]}.provenance.json"
    return json.loads(side.read_text(encoding="utf-8")) if side.exists() else None


def _convert(path: Path) -> dict:
    meta = {"id": path.stem, "pipeline": 4242, "source": path.name, "reviewer": "@reviewer"}
    return export_design(_record(path), _provenance(path), meta, POLICY)


def _golden(name: str, value: dict) -> dict:
    """The golden file's JSON; a missing one fails, TURNIKE_REGEN_GOLDEN=1 (re)writes it (tests/golden.py)."""
    return json.loads(golden_text(GOLDEN / name, json.dumps(value, indent=2, ensure_ascii=False) + "\n"))


def _design_samples() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((DESIGN / "decisions").glob("*.json"))]


@pytest.mark.parametrize("path", GATE_FILES, ids=[p.stem for p in GATE_FILES])
def test_golden_records(path: Path) -> None:
    assert _convert(path) == _golden(f"{path.stem}.json", _convert(path))


def test_a_missing_golden_record_fails_unless_regenerating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "GOLDEN", tmp_path)
    monkeypatch.delenv(REGEN_ENV, raising=False)
    with pytest.raises(pytest.fail.Exception, match=f"missing: run the test with {REGEN_ENV}=1"):
        _golden("new.json", {"id": "x"})
    assert not (tmp_path / "new.json").exists()
    monkeypatch.setenv(REGEN_ENV, "1")
    assert _golden("new.json", {"id": "x"}) == {"id": "x"}
    assert (tmp_path / "new.json").read_text(encoding="utf-8") == '{\n  "id": "x"\n}\n'
    monkeypatch.delenv(REGEN_ENV)
    assert _golden("new.json", {"id": "changed"}) == {"id": "x"}  # read back, not rewritten


@needs_design
@pytest.mark.parametrize("path", GATE_FILES, ids=[p.stem for p in GATE_FILES])
def test_output_has_berkays_shape(path: Path) -> None:
    sample_keys = set().union(*(set(d) for d in _design_samples()))
    out = _convert(path)
    assert set(out) == sample_keys | EXTRA_RECORD_KEYS
    assert is_design_record(out)
    assert set(out["questions"]) == {"instruction_trust", "action_scope", "evidence_support", "blast_radius"}
    for qid in ("instruction_trust", "action_scope", "evidence_support"):
        q = out["questions"][qid]
        assert q is None or (set(q) == {"p", "label", "tripped"} and 0.0 <= q["p"] <= 1.0)
    br = out["questions"]["blast_radius"]
    assert br is None or set(br) == {"level", "path", "tripped", "source"} and br["source"] == "rule"
    assert all(set(r) == {"id", "name", "text"} for r in out["rules"])
    sample_audit = set().union(*(set(d["audit"]) for d in _design_samples()))
    assert sample_audit <= set(out["audit"])
    assert out["audit"]["policy_file"] == "turnike-policy.yml"
    assert out["audit"]["gate_available"] is True
    held = "held" if out["gate"] == "entry" else "pending"  # an entry hold is approved on the MR pipeline
    assert out["audit"]["approval_state"] == {"ALLOW": "not_needed", "ESCALATE": held, "BLOCK": "stopped"}[out["decision"]]


def test_entry_block_rules() -> None:
    out = _convert(GATE_DIR / "entry-102-20261014T180500Z.json")
    assert out["saved_credits"] == 2.5 and out["deferred"] is False
    assert out["questions"]["instruction_trust"] == {"p": 1.0, "label": "suspicious", "tripped": True}
    assert out["questions"]["blast_radius"] is None and out["questions"]["action_scope"] is None
    assert out["headline"].startswith("Stopped at the entry gate.")
    assert out["reason"].endswith("The agent never started.")
    assert [r["id"] for r in out["rules"]] == ["injection_block"]
    assert out["todo"] and out["next"] is None


def test_entry_escalate_is_deferred_not_saved() -> None:
    out = _convert(GATE_DIR / "entry-103-20261014T181000Z.json")
    # the agent runs once a person fixes the cause and mentions the flow again, so no credits are counted as saved
    assert out["saved_credits"] == 0 and out["deferred"] is True


ENTRY_HELD = "held before the agent ran; approve with turnike-approve-entry on this pipeline or fix the cause, then mention the flow again"


def test_entry_hold_audit_has_no_approve_step() -> None:
    entry = _convert(GATE_DIR / "entry-103-20261014T181000Z.json")["audit"]
    assert (entry["approval_state"], entry["approval"]) == ("held", ENTRY_HELD)
    assert "reviewer" not in json.dumps(entry)
    # the gate failed closed before the agent ran: still held, but an outage is never approved (gate/approval.py),
    # so the audit names the gate job to retry, not turnike-approve-entry
    rec = _record(GATE_DIR / "entry-103-20261014T181000Z.json").model_copy(update={
        "gate_available": False, "questions": {}, "model_rules_fired": (), "model": "unavailable"})
    unavailable = export_design(rec, policy=POLICY)["audit"]
    assert (unavailable["approval_state"], unavailable["approval"]) == (
        "held", "never approved, the gate was unreachable; retry turnike-entry once the gate answers or fix the cause")


def test_exit_hold_audit_still_waits_for_a_reviewer() -> None:
    out = _convert(GATE_DIR / "exit-104-20261014T181500Z.json")["audit"]
    assert (out["approval_state"], out["approval"]) == ("pending", "waiting for @reviewer")
    assert export_design(_record(GATE_DIR / "exit-104-20261014T181500Z.json"))["audit"]["approval"] == "waiting for a reviewer"


def test_exit_records_are_never_deferred() -> None:
    for path in GATE_FILES:
        out = _convert(path)
        assert out["deferred"] is (out["gate"] == "entry" and out["decision"] == "ESCALATE")
        assert bool(out["saved_credits"]) is (out["gate"] == "entry" and out["decision"] == "BLOCK")


def test_gate_unavailable_is_marked_and_held() -> None:
    rec = _record(GATE_DIR / "exit-104-20261014T181500Z.json").model_copy(update={
        "gate_available": False, "questions": {}, "model_rules_fired": (), "model": "unavailable"})
    out = export_design(rec, policy=POLICY)
    assert out["audit"]["gate_available"] is False
    assert out["audit"]["decided_by"] == "turnike policy (model unavailable)"
    assert out["headline"] == "Held for a person. The gate model did not answer, so Turnike failed closed."
    assert "found  gate unavailable, held for a person" in out["ticket_lines"]
    assert all(out["questions"][q] is None for q in ("instruction_trust", "action_scope", "evidence_support"))
    # nobody can approve an outage (gate/approval.py): held, not waiting for a reviewer
    assert (out["audit"]["approval_state"], out["audit"]["approval"]) == (
        "held", "never approved, the gate was unreachable; retry turnike-exit once the gate answers or fix the cause")


def test_exit_allow_trips_nothing() -> None:
    out = _convert(GATE_DIR / "exit-101-20261014T180100Z.json")
    assert out["saved_credits"] == 0 and out["reason"] is None and out["rules"] == [] and out["todo"] == []
    assert not any(q["tripped"] for q in out["questions"].values())
    assert out["next"] and out["questions"]["action_scope"]["label"] == "in scope"


def test_exit_block_with_provenance() -> None:
    out = _convert(GATE_DIR / "exit-105-20261014T182000Z.json")
    assert out["title"] == "merge_mr deploy/prod/values.yaml (+1 more) · merge"
    assert out["questions"]["evidence_support"]["tripped"] is True
    assert out["questions"]["blast_radius"] == {"level": "high", "path": "deploy/**", "tripped": False, "source": "rule"}
    assert [r["id"] for r in out["rules"]] == ["ci_failed_blocks_merge", "contradiction_block"]
    assert all("\n" not in line for line in out["ticket_lines"])
    assert out["saved_credits"] == 0


def test_tripped_needs_risky_label_and_fired_rule() -> None:
    rec = _record(GATE_DIR / "exit-104-20261014T181500Z.json")
    assert export_design(rec, policy=POLICY)["questions"]["evidence_support"]["tripped"] is True
    quiet = rec.model_copy(update={"model_rules_fired": ()})
    assert export_design(quiet, policy=POLICY)["questions"]["evidence_support"]["tripped"] is False
    assert export_design(rec)["questions"]["evidence_support"]["tripped"] is True  # catalog fallback


def test_input_record_is_not_mutated() -> None:
    rec = _record(GATE_DIR / "exit-104-20261014T181500Z.json")
    before = rec.model_dump_json()
    export_design(rec, {"action": {"paths": ["a"]}}, {"id": "1"}, POLICY)
    assert rec.model_dump_json() == before


def _gemini_sci() -> dict:
    records, skipped = load_decision_records(GATE_DIR)
    return compute_sci_report(records, region="tr", intensity_g_per_kwh=441.0, skipped_files=skipped)


def _keys(value: object) -> object:
    if isinstance(value, dict):
        return {k: _keys(v) for k, v in value.items()}
    return type(value).__name__ if not isinstance(value, list) else len(value)


@needs_design
def test_sci_golden_and_shape() -> None:
    out = export_sci(_gemini_sci())
    assert out == _golden("sci.json", out)
    berkay = json.loads((DESIGN / "sci.json").read_text(encoding="utf-8"))
    assert set(out) == set(berkay)
    for key, value in berkay.items():
        if isinstance(value, dict):
            assert set(out[key]) == set(value) | EXTRA_SCI_KEYS.get(key, set()), key
    assert is_design_sci(out) and not is_design_sci(_gemini_sci())


def test_sci_values_come_from_report() -> None:
    gem = _gemini_sci()
    out = export_sci(gem)
    assert out["turnike"]["joule_per_decision"] == gem["turnike_j_per_decision"] == 24.0
    assert out["turnike"]["kind"] == "measured"
    assert out["frontier_run"]["joule_range"] == [1500.0, 1500.0]
    assert out["frontier_run"]["source"].startswith("https://arxiv.org/abs/2311.16863")
    # turnike_ms is the median latency_ms of the six fixture records, not a benchmark constant
    assert out["timing"] == {"turnike_ms": 154, "frontier_run_s": 75.0, "frontier_run_credits": 2.5}
    assert out["grid_gco2_per_kwh"] == 441.0
    assert out["run"] == {"decisions": 6, "mrs": 5, "flows_blocked_at_entry": 1, "flows_deferred_at_entry": 1}


def test_sci_without_measurements_is_labelled_estimate() -> None:
    records, _ = load_decision_records(GATE_DIR)
    unmeasured = tuple(r.__class__(**{**r.__dict__, "energy_j": None}) for r in records)
    out = export_sci(compute_sci_report(unmeasured))
    assert out["turnike"]["kind"] == "estimate" and out["turnike"]["joule_per_decision"] == 27.0
