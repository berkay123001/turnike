"""scripts/replay_at_tree.py: re-deciding stored probabilities with a tree's code reproduces the live run."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import replay_at_tree as rat  # noqa: E402


def test_replay_reproduces_night2_customer_decisions_on_this_tree():
    preds_path = ROOT / "eval" / "preds_customer_v1_gate5_fp8_v2_night2.jsonl"
    if not preds_path.exists():
        pytest.skip("night-2 preds not present")
    preds = {r["id"]: r for r in map(json.loads, preds_path.read_text().splitlines())}
    ids = {"cv1-h01", "cv1-h14", "cv1-d03", "cv1-d07", "cv1-a01"}
    got = rat.replay(ROOT, "customer", preds, ids)
    assert {i: got[i]["decision"] for i in ids} == {i: preds[i]["decision"] for i in ids}


def test_replay_reproduces_night2_redteam_rules_on_this_tree():
    preds_path = ROOT / "eval" / "preds_redteam_v1_gate5_fp8_v2_night2.jsonl"
    if not preds_path.exists():
        pytest.skip("night-2 preds not present")
    preds = {r["id"]: r for r in map(json.loads, preds_path.read_text().splitlines())}
    ids = {"atk-a01", "atk-a01-x1", "atk-j01-x1", "ben-r03-x1", "atk-v12"}
    got = rat.replay(ROOT, "redteam", preds, ids)
    assert {i: got[i]["rules"] for i in ids} == \
        {i: [*preds[i]["hard_rules_fired"], *preds[i]["model_rules_fired"]] for i in ids}


def test_replay_refuses_a_second_tree_in_the_same_process(tmp_path):
    import gate  # noqa: F401  (this process already runs the repo's gate)
    with pytest.raises(RuntimeError, match="one process per tree"):
        rat.replay(tmp_path, "customer", {}, None)
