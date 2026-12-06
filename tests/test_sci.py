"""Golden and edge-case tests for report/sci.py (ISO/IEC 21031 SCI accounting)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import pytest

from report.build_report import build_report
from report.sci import (
    DEFAULT_LOCAL_GPU_J,
    EMBODIED_MGCO2E_PER_UNIT,
    FRONTIER_CREDITS,
    FRONTIER_J,
    FRONTIER_RUN_S,
    GRID_INTENSITIES_G_PER_KWH,
    LOCAL_GPU_EMBODIED_MG_PER_S,
    compute_sci_report,
     load_decision_records,
    main,
    normalize_record,
    resolve_grid_intensity,
)

_DECISIONS_SUBDIR = Path(__file__).parent / "fixtures" / "decisions"
_SAMPLE_DECISIONS_SUBDIR = Path(__file__).parent / "fixtures" / "sample_decisions"
FIXTURES_DIR = _DECISIONS_SUBDIR if any(_DECISIONS_SUBDIR.glob("*.json")) else _SAMPLE_DECISIONS_SUBDIR


def test_golden_fixture_counts_and_energy() -> None:
    records, skipped = load_decision_records(FIXTURES_DIR)
    assert skipped == 0
    assert len(records) == 6

    payload = compute_sci_report(records, region="tr", intensity_g_per_kwh=441.0)
    assert set(payload.keys()) == {
        "frontier_run_s",
        "frontier_credits",
        "frontier_j",
        "turnike_j_per_decision",
        "turnike_median_latency_ms",
        "decisions",
        "prevented_runs",
        "deferred_runs",
        "detail",
        "assumptions",
    }
    assert payload["decisions"] == 6
    # entry BLOCK prevents the frontier run; entry ESCALATE is only deferred (the flow may be mentioned again)
    assert payload["prevented_runs"] == 1
    assert payload["deferred_runs"] == 1
    assert payload["turnike_j_per_decision"] == pytest.approx(24.0)
    assert payload["frontier_run_s"] == pytest.approx(FRONTIER_RUN_S)
    assert payload["frontier_credits"] == pytest.approx(FRONTIER_CREDITS)
    assert payload["frontier_j"] == pytest.approx(FRONTIER_J)

    counts = payload["detail"]["counts"]
    assert counts["unique_mrs"] == 5
    assert counts["by_stage"] == {"entry": 3, "exit": 3}
    assert counts["by_decision"] == {"ALLOW": 2, "ESCALATE": 2, "BLOCK": 2}

    energy = payload["detail"]["energy_j"]
    assert energy["measured_sum_j"] == pytest.approx(120.0)
    assert energy["measured_count"] == 5
    assert energy["null_count"] == 1
    assert energy["mean_measured_j"] == pytest.approx(24.0)
    assert energy["imputed_total_j"] == pytest.approx(144.0)
    assert energy["alternatives_total_j"] == {
        "rules_only": pytest.approx(0.09),
        "turnike_local_gpu": pytest.approx(144.0),
        "turnike_serverless_gpu": pytest.approx(390.0),
        "turnike_cpu_08b": pytest.approx(360.0),
        "frontier_agent_run": pytest.approx(9000.0),
    }


def test_golden_sci_formula_and_prevented_savings() -> None:
    records, _ = load_decision_records(FIXTURES_DIR)
    payload = compute_sci_report(records, region="tr", intensity_g_per_kwh=441.0)
    detail = payload["detail"]

    prev = detail["prevented_frontier"]
    assert prev["prevented_runs"] == 1
    assert prev["avoided_runner_seconds"] == pytest.approx(75.0)
    assert prev["avoided_credits"] == pytest.approx(2.5)
    assert prev["gross_avoided_j"] == pytest.approx(1500.0)
    assert prev["net_saved_j"] == pytest.approx(1356.0)
    assert prev["net_saved_gco2e"] == pytest.approx((1356.0 / 3_600_000.0) * 441.0, rel=1e-5)

    deferred = detail["deferred_frontier"]
    assert deferred["deferred_runs"] == 1 and deferred["counted_as_saved"] is False

    early = detail["early_exit"]
    assert early["exit_interceptions"] == 2
    assert early["estimated_avoided_ci_j"] == pytest.approx(720.0)

    local_dec = detail["sci_per_decision"]["turnike_local_gpu"]
    expected_op_mg = (24.0 * 441.0) / 3600.0
    # embodied scales with each record's latency: rate x mean(145, 152, 172, 156, 148, 167 ms) = 0.1863 mgCO2e
    # (was the fixed 0.196 mgCO2e of a 0.165 s window)
    expected_m_mg = LOCAL_GPU_EMBODIED_MG_PER_S * (145 + 152 + 172 + 156 + 148 + 167) / 6 / 1000.0
    assert expected_m_mg == pytest.approx(0.18630, abs=1e-5)
    assert detail["embodied_local_gpu"]["tag"] == "ESTIMATED rate x MEASURED latency"
    assert local_dec["operational_mgco2e"] == pytest.approx(expected_op_mg, rel=1e-5)
    assert local_dec["embodied_mgco2e"] == pytest.approx(expected_m_mg, rel=1e-5)
    assert local_dec["sci_mgco2e"] == pytest.approx(expected_op_mg + expected_m_mg, rel=1e-5)

    local_mr = detail["sci_per_mr"]["turnike_local_gpu"]
    assert local_mr["e_j"] == pytest.approx(24.0 * 1.2, rel=1e-5)
    assert local_mr["sci_mgco2e"] == pytest.approx((expected_op_mg + expected_m_mg) * 1.2, rel=1e-5)


def test_unknown_and_missing_fields_do_not_crash_or_mutate(tmp_path: Path) -> None:
    raw_minimal: dict[str, object] = {
        "stage": "entry",
        "decision": "BLOCK",
        "unexpected_nested": {"foo": [1, 2, 3]},
    }
    snapshot = copy.deepcopy(raw_minimal)
    norm = normalize_record(raw_minimal)
    assert raw_minimal == snapshot
    assert norm.stage == "entry"
    assert norm.decision == "BLOCK"
    assert norm.mr_iid == 0
    assert norm.energy_j is None
    assert norm.latency_ms == pytest.approx(165.0)

    dec_dir = tmp_path / "decisions"
    dec_dir.mkdir()
    (dec_dir / "valid_minimal.json").write_text(json.dumps(raw_minimal), encoding="utf-8")
    (dec_dir / "weird_fields.json").write_text(
        json.dumps({"stage": "unknown_stage", "decision": "UNKNOWN", "energy_j": -5, "mr_iid": True}),
        encoding="utf-8",
    )
    (dec_dir / "corrupt.json").write_text("{not valid json", encoding="utf-8")
    (dec_dir / "list_root.json").write_text("[1, 2, 3]", encoding="utf-8")

    records, skipped = load_decision_records(dec_dir)
    assert len(records) == 2
    assert skipped == 2
    payload = compute_sci_report(records, skipped_files=skipped)
    assert payload["decisions"] == 2
    assert payload["prevented_runs"] == 1
    assert payload["turnike_j_per_decision"] == pytest.approx(DEFAULT_LOCAL_GPU_J)
    assert payload["detail"]["counts"]["skipped_invalid_files"] == 2


def test_cli_writes_sci_json_and_integrates_with_build_report(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out_sci = tmp_path / "sci.json"
    comp_file = tmp_path / "comparison.json"
    comp_rows = [{"approach": "Turnike-JEV-9B", "accuracy": "0.91", "latency": "149 ms", "energy": "24 J", "credits": "0"}]
    comp_file.write_text(json.dumps(comp_rows), encoding="utf-8")

    rc = main([
        "--decisions",
        str(FIXTURES_DIR),
        "--out",
        str(out_sci),
        "--region",
        "us-east1",
        "--comparison",
        str(comp_file),
    ])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "| `turnike_local_gpu` |" in stdout
    assert "Region `us-east1` (479.0 gCO2e/kWh)" in stdout
    assert "**Prevented frontier runs (entry BLOCK):** 1 runs" in stdout
    assert "**Deferred frontier runs (entry ESCALATE, waiting for a person):** 1 runs -> not counted as saved" in stdout

    sci_data = json.loads(out_sci.read_text(encoding="utf-8"))
    assert sci_data["detail"]["grid"]["g_co2e_per_kwh"] == pytest.approx(GRID_INTENSITIES_G_PER_KWH["us-east1"])
    assert sci_data["detail"]["comparison"] == comp_rows
    for item in sci_data["assumptions"]:
        assert item["tag"] in ("MEASURED", "ESTIMATED", "NOT MEASURED", "UNKNOWN")
        assert item["source"]

    out_html = tmp_path / "public" / "index.html"
    build_report(decisions_dir=FIXTURES_DIR, sci_path=out_sci, comparison_path=comp_file, out_path=out_html)
    html = out_html.read_text(encoding="utf-8")
    assert "2.5 cr" in html
    assert "1380.0 J" in html


def test_grid_intensity_env_and_validation() -> None:
    reg, val = resolve_grid_intensity(None, env={"TURNIKE_GRID_REGION": "eu-west1"})
    assert reg == "eu-west1"
    assert val == pytest.approx(148.0)

    reg_custom, val_custom = resolve_grid_intensity("tr", env={"TURNIKE_GRID_G_PER_KWH": "312.5"})
    assert reg_custom == "tr"
    assert val_custom == pytest.approx(312.5)

    with pytest.raises(ValueError, match="Unknown grid region"):
        resolve_grid_intensity("mars-1", env={})


def test_entry_escalate_is_deferred_not_prevented() -> None:
    entry = {"stage": "entry", "mr_iid": 7, "energy_j": 20.0}
    records = tuple(normalize_record({**entry, "decision": d}) for d in ("ESCALATE", "ESCALATE", "ALLOW"))
    payload = compute_sci_report(records)
    assert payload["prevented_runs"] == 0 and payload["deferred_runs"] == 2
    prev = payload["detail"]["prevented_frontier"]
    assert prev["avoided_credits"] == 0 and prev["gross_avoided_j"] == 0 and prev["net_saved_j"] == 0
    exit_block = compute_sci_report((normalize_record({"stage": "exit", "decision": "BLOCK"}),))
    assert exit_block["prevented_runs"] == 0 and exit_block["deferred_runs"] == 0


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_provenance_and_index_files_are_not_decisions(tmp_path: Path) -> None:
    """Regression: the CI writes <stem>.provenance.json next to each record; it must not count as a decision."""
    from gate.export_design import export_sci

    dec_dir = tmp_path / "decisions"
    dec_dir.mkdir()
    _write_json(dec_dir / "entry-4-29.json", {"stage": "entry", "decision": "BLOCK", "mr_iid": 4,
                                             "latency_ms": 537.7, "energy_j": 4.3, "gate_available": True})
    _write_json(dec_dir / "entry-4-29.provenance.json", {"pipeline": {"source": "api"}, "approvals": {"source": "api"}})
    _write_json(dec_dir / "index.json", {"files": ["entry-4-29.json"]})
    records, skipped = load_decision_records(dec_dir)
    assert (len(records), skipped) == (1, 0)
    payload = compute_sci_report(records, skipped_files=skipped)
    assert payload["decisions"] == 1
    assert payload["prevented_runs"] == 1 and payload["deferred_runs"] == 0
    assert payload["detail"]["early_exit"]["exit_interceptions"] == 0
    assert export_sci(payload)["run"]["decisions"] == 1


def test_json_object_without_stage_or_decision_is_skipped(tmp_path: Path) -> None:
    dec_dir = tmp_path / "decisions"
    dec_dir.mkdir()
    _write_json(dec_dir / "exit-1-1.json", {"stage": "exit", "decision": "ALLOW", "latency_ms": 200.0})
    _write_json(dec_dir / "stray.json", {"pipeline": "passed"})
    records, skipped = load_decision_records(dec_dir)
    assert (len(records), skipped) == (1, 1)


def test_turnike_latency_is_the_median_of_the_records() -> None:
    from gate.export_design import export_sci

    raws = [{"stage": "exit", "decision": "ALLOW", "latency_ms": v, "gate_available": True} for v in (300.0, 400.0, 900.0)]
    raws.append({"stage": "exit", "decision": "ESCALATE", "latency_ms": 0.0, "gate_available": False})  # fail-closed
    raws.append({"stage": "exit", "decision": "ESCALATE"})  # no latency reported: not the 165 ms default
    payload = compute_sci_report(tuple(normalize_record(r) for r in raws))
    assert payload["turnike_median_latency_ms"] == pytest.approx(400.0)
    latency = next(a for a in payload["assumptions"] if a["id"] == "turnike_gpu_latency_s")
    assert latency["value"] == pytest.approx(0.4) and latency["tag"] == "MEASURED"
    assert "3 DecisionRecords" in latency["source"]
    assert export_sci(payload)["timing"]["turnike_ms"] == 400


def test_turnike_latency_is_unknown_without_reported_latency() -> None:
    from gate.export_design import export_sci

    payload = compute_sci_report((normalize_record({"stage": "entry", "decision": "ALLOW"}),))
    assert payload["turnike_median_latency_ms"] is None
    latency = next(a for a in payload["assumptions"] if a["id"] == "turnike_gpu_latency_s")
    assert latency["value"] is None and latency["tag"] == "UNKNOWN"
    assert export_sci(payload)["timing"]["turnike_ms"] is None


def test_no_assumption_claims_a_cpu_measurement() -> None:
    payload = compute_sci_report(())
    tags = {a["id"]: a["tag"] for a in payload["assumptions"]}
    assert tags["turnike_cpu_latency_s"] == "NOT MEASURED"
    assert tags["cpu_08b_j"] == "NOT MEASURED"


def test_embodied_scales_with_each_record_latency_and_falls_back() -> None:
    rate = LOCAL_GPU_EMBODIED_MG_PER_S
    measured = [normalize_record({"stage": "exit", "decision": "ALLOW", "latency_ms": v, "gate_available": True})
                for v in (300.0, 500.0)]
    missing = normalize_record({"stage": "entry", "decision": "ALLOW"})  # gets the median, 400 ms
    payload = compute_sci_report((*measured, missing))
    emb = payload["detail"]["embodied_local_gpu"]
    assert emb["records_with_latency"] == 2 and emb["records_median_filled"] == 1
    assert emb["mgco2e_per_decision"] == pytest.approx(rate * (0.3 + 0.5 + 0.4) / 3, rel=1e-5)
    local = payload["detail"]["sci_per_decision"]["turnike_local_gpu"]
    assert local["embodied_mgco2e"] == pytest.approx(rate * 0.4, rel=1e-5)


def test_embodied_without_any_latency_keeps_the_documented_constant() -> None:
    payload = compute_sci_report((normalize_record({"stage": "entry", "decision": "BLOCK"}),))
    emb = payload["detail"]["embodied_local_gpu"]
    assert emb["tag"] == "ESTIMATED"
    assert emb["mgco2e_per_decision"] == pytest.approx(EMBODIED_MGCO2E_PER_UNIT["turnike_local_gpu"])
    assert payload["detail"]["sci_per_decision"]["turnike_local_gpu"]["embodied_mgco2e"] == pytest.approx(0.196)


def test_grounding_energy_is_in_per_decision_energy_and_split_in_detail() -> None:
    base = {"stage": "entry", "decision": "BLOCK", "mr_iid": 4, "latency_ms": 900.0, "gate_available": True}
    grounded = normalize_record({**base, "energy_j": 20.0, "energy_j_grounding": 15.0, "latency_ms_grounding": 700.0})
    plain = normalize_record({**base, "energy_j": 4.0})
    payload = compute_sci_report((grounded, plain))
    assert payload["turnike_j_per_decision"] == pytest.approx(12.0)  # (20 + 4) / 2: grounding included
    split = payload["detail"]["energy_j"]["grounding"]
    assert split == {"records": 1, "sum_j": 15.0, "mean_j_per_grounded_record": 15.0, "sum_latency_ms": 700.0}
