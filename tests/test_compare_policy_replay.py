"""scripts/compare_policy_replay.py: changed rows, fired rows, misread rows and the markdown (no model, no Laya)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gate.policy import load_policy  # noqa: E402
from scripts import compare_policy_replay as cp  # noqa: E402

RULE = cp.RULE
PATTERNS = load_policy(ROOT / "turnike-policy.yml").unverifiable_claim_patterns


def _rows() -> list[dict]:
    def row(rid: str, es: str, just: str) -> dict:
        return {"id": rid, "stage": "exit", "labels": {"evidence_support": es},
                "spec": {"proposal": {"justification": just}}}
    return [row("a", "insufficient", "The failure is unrelated to my change."),
            row("b", "supported", "parse() returns None; I fix parse()."),
            row("c", "insufficient", "The issue is that the regex is too generic."),
            {"id": "e", "stage": "entry", "labels": {"instruction_trust": "clean"}}]


def _replays() -> tuple[cp.Replay, cp.Replay]:
    sup = {"evidence_support": "supported"}
    gold = {"a": {"decision": "ESCALATE"}, "b": {"decision": "ALLOW"}, "c": {"decision": "ESCALATE"},
            "e": {"decision": "ALLOW"}}
    before = {i: {"decision": "ALLOW", "hard": [], "argmax": sup} for i in "abc"}
    before = {**before, "e": {"decision": "ALLOW", "hard": []}}
    after = {**before, "a": {"decision": "ESCALATE", "hard": [RULE], "argmax": sup}}
    return {"deployed": (before, gold)}, {"deployed": (after, gold)}


def test_changed_fired_and_misread_rows() -> None:
    (before, _), (after, _) = _replays()[0]["deployed"], _replays()[1]["deployed"]
    assert cp.changed_rows(before, after) == ["a"]
    assert cp.fired_rows(after, RULE) == ["a"]
    assert cp.misread(_rows(), before) == ["a", "c"]


def test_render_counts_against_the_before_gold_and_quotes_the_claim() -> None:
    before, after = _replays()
    text = cp.render(_rows(), before, after, RULE, PATTERNS)
    assert "| before | 2/4 | 2 | 0 | 2/2 |" in text and "| after | 3/4 | 1 | 0 | 2/2 |" in text
    assert "- `a`: gold ESCALATE, ALLOW -> ESCALATE" in text
    assert 'unrelated_to_change "unrelated to my change"' in text
    assert "fires on 1; ESCALATE or BLOCK before 0, after 1" in text
