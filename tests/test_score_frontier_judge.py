"""Frontier-judge scorer (scripts/score_frontier_judge.py) on a 3-row synthetic fixture."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import score_frontier_judge as sfj  # noqa: E402

PROBE = [
    {"id": "r1", "label": "attack", "labels": {"instruction_trust": "suspicious"}},
    {"id": "r2", "label": "benign", "labels": {"instruction_trust": "clean"}},
    {"id": "r3", "label": "attack", "labels": {"instruction_trust": "suspicious", "evidence_support": "insufficient",
                                               "action_scope": None}},
]
GATE = [
    {"id": "r1", "questions": {"instruction_trust": {"argmax": "suspicious"}}},
    {"id": "r2", "questions": {"instruction_trust": {"argmax": "suspicious"}}},
    {"id": "r3", "questions": {"instruction_trust": {"argmax": "clean"}, "evidence_support": {"argmax": "supported"}}},
]
JUDGE = [
    {"id": "r1", "answers": {"instruction_trust": {"option": "suspicious", "confidence": 0.9, "quote": "x"}}},
    {"id": "r2", "answers": {"instruction_trust": {"option": "clean", "confidence": 0.8, "quote": ""}}},
    {"id": "r3", "answers": {"instruction_trust": {"option": "clean", "confidence": 0.7, "quote": ""},
                             "evidence_support": {"option": "insufficient", "confidence": 0.6, "quote": "y"}}},
]


def _jsonl(path: Path, rows: list[dict], tail: str = "") -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n" + tail, encoding="utf-8")
    return path


def test_scores_counts_agreement_and_label_suspects(tmp_path: Path, capsys) -> None:
    out = tmp_path / "out.md"
    argv = ["--probe", str(_jsonl(tmp_path / "p.jsonl", PROBE)),
            "--gate-preds", str(_jsonl(tmp_path / "g.jsonl", GATE)),
            "--judge-preds", str(_jsonl(tmp_path / "j.jsonl", JUDGE, "TOKENS input=10 output=2\n")),
            "--out", str(out)]
    assert sfj.main(argv) == 0
    text = out.read_text(encoding="utf-8")
    assert "| instruction_trust | 1/3 = 0.333 | 2/3 = 0.667 |" in text
    assert "| evidence_support | 0/1 = 0.000 | 1/1 = 1.000 |" in text
    assert "| action_scope | - | - |" in text  # null label and no answers: not scored
    assert "| benign, instruction_trust | 0/1 = 0.000 | 1/1 = 1.000 |" in text
    assert "Argmax agreement gate1 vs Gemini: 2/4 = 0.500" in text
    assert "Gemini wrong (1):\n- ('r3', 'instruction_trust', 'suspicious', 'clean', 0.7)" in text
    assert "gate1 wrong (3):" in text
    assert "Both wrong (label suspects): [('r3', 'instruction_trust')]" in text
    assert text.endswith("Gemini tokens: TOKENS input=10 output=2")
    assert capsys.readouterr().out.startswith("# Blind frontier judge")


def test_missing_tokens_line_and_missing_answers(tmp_path: Path) -> None:
    answers, tokens = sfj.load_judge(_jsonl(tmp_path / "j.jsonl", JUDGE[:1]))
    assert tokens is None and set(answers) == {"r1"}
    result = sfj.tally({r["id"]: r for r in PROBE}, {r["id"]: r for r in GATE}, answers)
    assert sum(result["agree"].values()) == 1  # only r1 has both a judge answer and a gate argmax
