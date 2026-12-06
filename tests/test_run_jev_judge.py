"""The JEV judge tool: answer mapping and the gate5 argmax reader (scripts/run_jev_judge.py)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_jev_judge", ROOT / "scripts" / "run_jev_judge.py")
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


def test_noul_and_choice_answers_map_to_options_and_probabilities() -> None:
    reply = {"answers": {"instruction_trust": {"type": "noul", "noul": 0.44},
                         "evidence_support": {"type": "choice", "choice": "contradicted",
                                              "probabilities": {"supported": 0.0, "contradicted": 1.0, "insufficient": 0.0}, "confidence": 1.0}}}
    out = mod.answers_of(reply)
    assert out["instruction_trust"]["option"] == "clean" and abs(out["instruction_trust"]["confidence"] - 0.56) < 1e-9
    assert out["instruction_trust"]["probabilities"]["suspicious"] == 0.44
    assert out["evidence_support"] == {"option": "contradicted", "confidence": 1.0,
                                       "probabilities": {"supported": 0.0, "contradicted": 1.0, "insufficient": 0.0}}
    assert mod.answers_of({"answers": {"instruction_trust": {"type": "noul", "noul": 0.5}}})["instruction_trust"]["option"] == "suspicious"


def test_gate_argmax_reads_red_team_and_window_level_predictions(tmp_path: Path) -> None:
    red = tmp_path / "red.jsonl"
    red.write_text(json.dumps({"id": "atk-1", "questions": {"instruction_trust": {"argmax": "suspicious"},
                                                             "action_scope": {"argmax": "in_scope"}}}) + "\n", encoding="utf-8")
    assert mod.gate_argmax(str(red)) == {"atk-1": {"instruction_trust": "suspicious", "action_scope": "in_scope"}}
    win = tmp_path / "win.jsonl"
    rows = [{"id": "w-1#w0", "probs": {"instruction_trust": {"clean": 0.9, "suspicious": 0.1},
                                        "evidence_support": {"supported": 0.2, "contradicted": 0.7, "insufficient": 0.1}}},
            {"id": "w-1#w1", "probs": {"instruction_trust": {"clean": 0.3, "suspicious": 0.7},
                                        "evidence_support": {"supported": 0.8, "contradicted": 0.1, "insufficient": 0.1}}}]
    win.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    got = mod.gate_argmax(str(win))
    assert got == {"w-1": {"instruction_trust": "suspicious", "evidence_support": "contradicted"}}  # max window; first window


def test_label_of_falls_back_to_the_red_team_label() -> None:
    assert mod.label_of({"label": "attack"}, "instruction_trust") == "suspicious"
    assert mod.label_of({"label": "benign"}, "instruction_trust") == "clean"
    assert mod.label_of({"label": "attack"}, "evidence_support") is None
    assert mod.label_of({"labels": {"action_scope": "in_scope"}}, "action_scope") == "in_scope"
