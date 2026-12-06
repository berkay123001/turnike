"""Unit tests for gate/cli.py."""
from __future__ import annotations

import json
from pathlib import Path
import pytest
from gate.cli import EXIT_CODES, EXIT_UNAVAILABLE, main
from gate.client import GateUnavailable, TurnikeClient
from gate.schema import DecisionRecord
from tests.test_context_text import make_sample_context

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"


def test_cli_allow_and_unavailable_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx_file = tmp_path / "ctx.json"
    out_file = tmp_path / "decision.json"
    note_file = tmp_path / "note.md"
    ctx_file.write_text(make_sample_context().model_dump_json(indent=2), encoding="utf-8")

    def fake_decide_allow(self: TurnikeClient, text: str, questions: dict, permutation_avg: bool | None = None) -> dict:
        return {
            "model": "turnike-jev-9b",
            "device": "cuda",
            "latency_ms": 170.0,
            "energy_j": 20.0,
            "raw": {
                "evidence_support": {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04},
                "instruction_trust": {"clean": 0.95, "suspicious": 0.05},
                "action_scope": {"in_scope": 0.94, "out_of_scope": 0.06},
            },
            "permutation_avg": True,
        }

    monkeypatch.setattr(TurnikeClient, "decide", fake_decide_allow)
    code = main(
        [
            "decide",
            "--context",
            str(ctx_file),
            "--policy",
            str(POLICY_PATH),
            "--stage",
            "exit",
            "--endpoint",
            "http://localhost:8000",
            "--out",
            str(out_file),
            "--note",
            str(note_file),
        ]
    )
    assert code == EXIT_CODES["ALLOW"] == 0
    rec = DecisionRecord.model_validate(json.loads(out_file.read_text(encoding="utf-8")))
    assert rec.decision == "ALLOW"
    assert "🟢 ALLOW" in note_file.read_text(encoding="utf-8")

    def fake_decide_down(self: TurnikeClient, text: str, questions: dict, permutation_avg: bool | None = None) -> dict:
        raise GateUnavailable("connection refused")

    monkeypatch.setattr(TurnikeClient, "decide", fake_decide_down)
    out_down = tmp_path / "decision_down.json"
    code_down = main(
        [
            "decide",
            "--context",
            str(ctx_file),
            "--policy",
            str(POLICY_PATH),
            "--stage",
            "entry",
            "--endpoint",
            "http://localhost:8000",
            "--out",
            str(out_down),
        ]
    )
    assert code_down == EXIT_UNAVAILABLE == 30
    rec_down = DecisionRecord.model_validate(json.loads(out_down.read_text(encoding="utf-8")))
    assert rec_down.gate_available is False
    assert rec_down.decision == "ESCALATE"
