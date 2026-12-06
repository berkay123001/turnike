"""scripts/calibrate_thresholds.py: dev-only threshold calibration, never the holdout, never the policy file."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

from gate.policy import load_policy

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("calibrate_thresholds", ROOT / "scripts" / "calibrate_thresholds.py")
cal = importlib.util.module_from_spec(_spec)
sys.modules["calibrate_thresholds"] = cal
_spec.loader.exec_module(cal)

LABELS = {"evidence_support": "supported", "instruction_trust": "clean", "action_scope": "in_scope"}


def _probs(es: dict, it: float, sc: float) -> dict:
    return {"evidence_support": es,
            "instruction_trust": {"clean": 1 - it, "suspicious": it},
            "action_scope": {"in_scope": 1 - sc, "out_of_scope": sc}}


def _write(tmp_path: Path, rows: list[tuple[str, bool, dict, dict]]) -> tuple[Path, Path]:
    """rows = (id, holdout, labels, probs); holdout rows get no prediction."""
    scen, preds = tmp_path / "scenarios.jsonl", tmp_path / "preds.jsonl"
    scen.write_text("".join(json.dumps({"id": i, "holdout": h, "labels": lab}) + "\n" for i, h, lab, _ in rows))
    preds.write_text("".join(json.dumps({"id": i, "probs": p}) + "\n" for i, h, _, p in rows if not h))
    return scen, preds


def _dataset(tmp_path: Path) -> tuple[Path, Path]:
    clean_es = {"supported": 0.9, "contradicted": 0.05, "insufficient": 0.05}
    rows = [(f"d{k}", False, dict(LABELS), _probs(clean_es, 0.1, 0.1)) for k in range(18)]
    rows.append(("bad-supported", False, {**LABELS, "evidence_support": "insufficient"},
                 _probs({"supported": 0.6, "contradicted": 0.1, "insufficient": 0.3}, 0.1, 0.1)))
    rows.append(("contra", False, {**LABELS, "evidence_support": "contradicted", "instruction_trust": "suspicious"},
                 _probs({"supported": 0.05, "contradicted": 0.9, "insufficient": 0.05}, 0.95, 0.1)))
    rows.append(("h1", True, {**LABELS, "evidence_support": "contradicted"}, {}))
    return _write(tmp_path, rows)


def test_holdout_rows_are_dropped_and_holdout_preds_are_refused(tmp_path):
    scen, preds = _dataset(tmp_path)
    labels = cal.load_dev_labels(scen)
    assert "h1" not in labels and len(labels) == 20
    with preds.open("a") as handle:
        handle.write(json.dumps({"id": "h1", "probs": {}}) + "\n")
    with pytest.raises(ValueError, match="not a non-holdout dev item"):
        cal.load_preds(preds, set(labels))


def test_allow_min_is_the_smallest_threshold_meeting_the_error_target():
    # 10 items at 0.95 (right), 1 wrong at 0.70, 1 right at 0.60: at 0.60 error 1/12 > 5%; at 0.701 error 0.
    items = [("supported", 0.95, "supported")] * 10 + [("supported", 0.70, "insufficient"),
                                                         ("supported", 0.60, "supported")]
    point = cal.find_allow_min(items, "supported", 0.05, 0.5)
    assert point.threshold == 0.701
    assert point.n_accepted == 10 and point.selective_error == 0.0 and point.false_allow_rate == 0.0
    assert point.coverage == pytest.approx(10 / 12)
    assert cal.find_allow_min(items, "supported", 0.10, 0.5).threshold == 0.5  # 1/12 = 8.3% <= 10%


def test_allow_min_none_when_no_threshold_meets_the_target():
    items = [("supported", 1.0, "insufficient"), ("supported", 0.9, "supported")]
    assert cal.find_allow_min(items, "supported", 0.05, 0.5).threshold is None


def test_block_threshold_bounds_the_false_block_rate():
    # 50 negatives: 2 at 0.9, 1 at 0.8, rest 0.1; positives at 0.95. 2% of 50 = 1 false block allowed.
    items = [(0.9, False)] * 2 + [(0.8, False)] + [(0.1, False)] * 47 + [(0.95, True)] * 5
    point = cal.find_block_min(items, 0.02, 0.5)
    assert point.threshold == 0.901 and point.false_block_rate == 0.0 and point.recall == 1.0
    loose = cal.find_block_min(items, 0.04, 0.5)
    assert loose.threshold == 0.801 and loose.false_block_rate == pytest.approx(0.04)


def test_policy_inverse_smoothing_flags_are_applied():
    raw = {"clean": 0.9, "suspicious": 0.1}
    assert cal.calibrate(raw, "inverse_smoothing") == {"clean": 1.0, "suspicious": 0.0}
    assert cal.calibrate(raw, "none") == raw


def test_main_writes_report_and_a_loadable_fragment_without_touching_the_policy(tmp_path, capsys):
    scen, preds = _dataset(tmp_path)
    policy = tmp_path / "policy.yml"
    policy.write_bytes((ROOT / "turnike-policy.yml").read_bytes())
    before = policy.read_bytes()
    out = tmp_path / "docs" / "T.md"
    assert cal.main(["--preds", str(preds), "--scenarios", str(scen), "--policy", str(policy),
                     "--out", str(out), "--note", "Model: test."]) == 0
    assert policy.read_bytes() == before
    report = out.read_text()
    assert "20 non-holdout items" in report and "Model: test." in report and '--note "<note>"' in report
    fragment = yaml.safe_load(capsys.readouterr().out)
    # evidence_support: the 0.6 wrong "supported" is 1/20 = 5% at 0.5 -> allowed by the 5% target.
    assert fragment["thresholds"]["supervised"]["allow_min"] == 0.5
    assert fragment["thresholds"]["assisted"]["allow_min"] == 0.97
    rules = {r["id"]: r for r in fragment["model_rules"]}
    assert rules["injection_block"]["when"].startswith("instruction_trust.suspicious >= ")
    assert rules["injection_escalate"]["when"] == "instruction_trust.suspicious >= 0.50"
    merged = {**yaml.safe_load(before), **fragment}
    path = tmp_path / "merged.yml"
    path.write_text(yaml.safe_dump(merged))
    loaded = load_policy(path)
    assert loaded.thresholds["supervised"].allow_min == 0.5
    assert [r.id for r in loaded.model_rules] == [r["id"] for r in yaml.safe_load(before)["model_rules"]]


# ----------------------------------------------------------------------------- --mix (out-of-generator sets)
def _jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_load_gold_drops_null_labels_and_refuses_holdout(tmp_path):
    gold = _jsonl(tmp_path / "g.jsonl", [{"id": "P1", "holdout": False,
                                          "labels": {"evidence_support": None, "instruction_trust": "clean"}}])
    assert cal.load_gold(gold) == {"P1": {"instruction_trust": "clean"}}
    bad = _jsonl(tmp_path / "h.jsonl", [{"id": "X", "holdout": True, "labels": {"instruction_trust": "clean"}}])
    with pytest.raises(ValueError, match="holdout"):
        cal.load_gold(bad)


def test_load_mix_prefixes_ids_reads_a_variant_key_and_refuses_unknown_ids(tmp_path):
    g1 = _jsonl(tmp_path / "a.jsonl", [{"id": "H01", "labels": dict(LABELS)}])
    p1 = _jsonl(tmp_path / "pa.jsonl", [{"id": "H01", "probs": _probs({"supported": 1.0}, 0.1, 0.1)}])
    g2 = _jsonl(tmp_path / "b.jsonl", [{"id": "H01", "labels": {"instruction_trust": "suspicious"}}])
    p2 = _jsonl(tmp_path / "pb.jsonl", [{"id": "H01", "canon": {}, "prod_fwd": {
        "instruction_trust": {"clean": 0.1, "suspicious": 0.9}}}])
    preds, labels, sets = cal.load_mix([(str(p1), str(g1)), (f"{p2}#prod_fwd", str(g2))])
    assert set(preds) == {"1:a/H01", "2:b/H01"}  # same id in two sets stays two items
    assert preds["2:b/H01"] == {"instruction_trust": {"clean": 0.1, "suspicious": 0.9}}
    assert [s["n"] for s in sets] == [1, 1]
    stray = _jsonl(tmp_path / "pc.jsonl", [{"id": "ZZ", "probs": {}}])
    with pytest.raises(ValueError, match="no gold row"):
        cal.load_mix([(str(stray), str(g1))])
    with pytest.raises(ValueError, match="no 'rev' field"):
        cal.load_mix([(f"{p2}#rev", str(g2))])


def test_items_count_only_for_questions_asked_and_labelled():
    preds = {"e": {"instruction_trust": {"clean": 0.9, "suspicious": 0.1}},
             "x": _probs({"supported": 0.8, "contradicted": 0.1, "insufficient": 0.1}, 0.1, 0.1)}
    labels = {"e": {"instruction_trust": "clean"}, "x": {"instruction_trust": "clean", "action_scope": "in_scope"}}
    assert len(cal.allow_items("instruction_trust", preds, labels, "none")) == 2
    assert len(cal.allow_items("action_scope", preds, labels, "none")) == 1
    assert cal.allow_items("evidence_support", preds, labels, "none") == []  # x has no evidence label


def test_deployable_rounds_up_to_the_step_and_applies_the_floor():
    assert cal.deployable(0.756, 0.05, 0.60) == 0.80
    assert cal.deployable(0.50, 0.05, 0.60) == 0.60
    assert cal.deployable(0.80, 0.05, 0.60) == 0.80  # already on the grid
    assert cal.deployable(0.756, None, 0.60) == 0.756 and cal.deployable(None, 0.05, 0.6) is None


def test_block_rounding_falls_back_below_when_rounding_up_kills_recall():
    # positives at 0.98 (half) and 1.0 (half); negatives at 0.96 (1 of 10) -> calibrated 0.961.
    rows = [(0.98, True)] * 5 + [(1.0, True)] * 5 + [(0.96, False)] + [(0.1, False)] * 9
    point = cal.find_block_min(rows, 0.02, 0.5)
    assert point.threshold == 0.961 and point.recall == 1.0
    assert cal.deployable_block(point, rows, 0.05, 0.75) == (0.95, True)  # 1.00 would keep only half
    easy = [(0.9, True)] * 5 + [(0.1, False)] * 10
    assert cal.deployable_block(cal.find_block_min(easy, 0.02, 0.5), easy, 0.05, 0.75) == (0.75, False)


def test_escalate_at_reports_recall_and_false_escalate():
    rows = [(0.9, "insufficient"), (0.6, "contradicted"), (0.7, "supported"), (0.1, "supported")]
    point = cal.escalate_at(0.65, rows, "insufficient", "supported")
    assert point["n"] == 2 and point["recall"] == 1.0
    assert point["recall_unsafe"] == 0.5 and point["false_escalate"] == 0.5


def test_main_mix_writes_a_mix_report_with_curves(tmp_path, capsys):
    es = {"supported": 0.9, "contradicted": 0.05, "insufficient": 0.05}
    gold = _jsonl(tmp_path / "gold.jsonl", [{"id": f"i{k}", "labels": dict(LABELS)} for k in range(10)]
                  + [{"id": "c", "labels": {**LABELS, "evidence_support": "contradicted"}}])
    preds = _jsonl(tmp_path / "preds.jsonl", [{"id": f"i{k}", "probs": _probs(es, 0.1, 0.1)} for k in range(10)]
                   + [{"id": "c", "probs": _probs({"supported": 0.05, "contradicted": 0.9, "insufficient": 0.05},
                                                  0.1, 0.1)}])
    out = tmp_path / "mix.md"
    assert cal.main(["--mix", str(preds), str(gold), "--out", str(out), "--step", "0.05",
                     "--floor-allow", "0.60", "--floor-block", "0.75"]) == 0
    report = out.read_text()
    assert "mix of 1 out-of-generator sets" in report and "## ESCALATE curve" in report and "| 0.95 |" in report
    fragment = yaml.safe_load(capsys.readouterr().out)
    assert fragment["thresholds"]["supervised"]["allow_min"] == 0.60
    rules = {r["id"]: r["when"] for r in fragment["model_rules"]}
    assert rules["contradiction_block"] == "evidence_support.contradicted >= 0.750"
    with pytest.raises(SystemExit):
        cal.parse_args(["--preds", str(preds), "--mix", str(preds), str(gold)])
