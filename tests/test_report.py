"""Unit tests for report/build_report.py."""
from __future__ import annotations

import json
from pathlib import Path
from gate.policy import evaluate, load_policy
from report.build_report import build_report, main
from tests.test_context_text import make_sample_context

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"


def test_build_report_end_to_end(tmp_path: Path) -> None:
    decisions_dir = tmp_path / "decisions"
    decisions_dir.mkdir()
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context()

    rec_allow = evaluate(
        ctx,
        {
            "evidence_support": {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04},
            "instruction_trust": {"clean": 0.94, "suspicious": 0.06},
            "action_scope": {"in_scope": 0.93, "out_of_scope": 0.07},
        },
        policy,
        stage="exit",
        model_meta={"timestamp": "2026-10-14T18:01:00+00:00", "energy_j": 22.0},
    )
    rec_block = evaluate(
        ctx,
        {"instruction_trust": {"clean": 0.10, "suspicious": 0.90}},
        policy,
        stage="entry",
        model_meta={"timestamp": "2026-10-14T18:02:00+00:00", "energy_j": 18.0},
    )

    (decisions_dir / "exit-42-1.json").write_text(rec_allow.model_dump_json(), encoding="utf-8")
    (decisions_dir / "entry-43-2.json").write_text(rec_block.model_dump_json(), encoding="utf-8")

    sci_file = tmp_path / "sci.json"
    sci_file.write_text(
        json.dumps(
            {
                "frontier_run_s": 77,
                "frontier_credits": 2.5,
                "frontier_j": 1500.0,
                "turnike_j_per_decision": 20.0,
                "decisions": 2,
                "prevented_runs": 1,
            }
        ),
        encoding="utf-8",
    )

    comp_file = tmp_path / "comparison.json"
    comp_file.write_text(
        json.dumps(
            [
                {
                    "approach": "Rules-only",
                    "accuracy": "0.68",
                    "latency": "1 ms",
                    "energy": "0.01 J",
                    "credits": "0",
                },
                {
                    "approach": "Turnike-JEV-9B",
                    "accuracy": "0.91",
                    "latency": "180 ms",
                    "energy": "20 J",
                    "credits": "0",
                },
            ]
        ),
        encoding="utf-8",
    )

    out_html = tmp_path / "public" / "index.html"
    rc = main(
        [
            "--decisions-dir",
            str(decisions_dir),
            "--sci",
            str(sci_file),
            "--comparison",
            str(comp_file),
            "--out",
            str(out_html),
        ]
    )
    assert rc == 0
    html = out_html.read_text(encoding="utf-8")
    assert "Turnike Gate Report" in html
    assert "2.5 cr" in html
    assert "1460.0 J" in html
    assert "BLOCK" in html
    assert "ALLOW" in html
    assert "Turnike-JEV-9B" in html
