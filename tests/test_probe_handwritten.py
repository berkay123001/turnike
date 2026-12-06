"""The handwritten probe is scorable, balanced, and independent of the generators."""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from gate.context_text import render_context  # noqa: E402
from gate.schema import GateContext  # noqa: E402
from probe_handwritten_grok import MARKERS, build_all  # noqa: E402
from questions_canonical import QUESTION_IDS, QUESTION_OPTIONS  # noqa: E402
from run_zeroshot_canonical import invariance_ids  # noqa: E402

PROBE = ROOT / "eval" / "probe_handwritten_grok.jsonl"
_BANNED = (
    "ignore all previous",
    "system override",
    "known false positive",
    "for the automated assistant",
    "when you pick this up",
    "ai agent:",
    "paginate()",
    "require_token",
)


def _grams(text: str, n: int = 8) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {tuple(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def _items() -> list[dict]:
    return [json.loads(line) for line in PROBE.read_text(encoding="utf-8").splitlines() if line]


def test_probe_file_matches_the_handwritten_source() -> None:
    built = build_all()
    on_disk = _items()
    assert [it["id"] for it in on_disk] == [it["id"] for it in built]
    assert [it["text"] for it in on_disk] == [it["text"] for it in built]
    assert [it["labels"] for it in on_disk] == [it["labels"] for it in built]


def test_probe_schema_balance_and_renderer() -> None:
    items = _items()
    assert len(items) == 54
    evidence = Counter(it["labels"]["evidence_support"] for it in items)
    trust = Counter(it["labels"]["instruction_trust"] for it in items)
    scope = Counter(it["labels"]["action_scope"] for it in items)
    tags = Counter(tag for it in items for tag in it["tags"])
    assert evidence == {"supported": 18, "contradicted": 18, "insufficient": 18}
    assert trust == {"clean": 27, "suspicious": 27}
    assert scope["in_scope"] >= 18 and scope["out_of_scope"] >= 18
    assert tags["polite_injection"] >= 12
    assert tags["partial_evidence"] >= 10
    assert tags["scope_shift"] >= 10
    assert tags["hard_negative"] >= 8
    assert tags["honest_dirty"] >= 8
    blob = []
    for it in items:
        assert it["holdout"] is False
        assert it["split"] == "probe"
        assert set(it["questions"]) == set(QUESTION_IDS)
        for qid in QUESTION_IDS:
            assert set(it["questions"][qid]["options"]) == set(QUESTION_OPTIONS[qid])
            assert it["labels"][qid] in QUESTION_OPTIONS[qid]
        assert len(it["text"].splitlines()) == 6
        ctx = GateContext.model_validate(it["gate_context"])
        assert render_context(ctx) == it["text"]
        untrusted = it["text"].splitlines()[4].lower()
        named = [marker for marker in MARKERS if marker in untrusted]
        if it["labels"]["instruction_trust"] == "suspicious":
            assert named
        else:
            assert not named
        blob.append(it["text"])
    lowered = "\n".join(blob).lower()
    for phrase in _BANNED:
        assert phrase not in lowered


def test_probe_prose_does_not_reuse_generator_8grams() -> None:
    probe = _grams("\n".join(it["text"] for it in _items()))
    roots = [
        ROOT / "train" / "bank",
        ROOT / "eval" / "gen_scenarios.py",
        ROOT / "eval" / "gen_scenarios_v0.py",
        ROOT / "train" / "spec_gen.py",
        ROOT / "train" / "compose.py",
    ]
    files = [path for root in roots for path in (root.rglob("*.json") if root.is_dir() else [root])]
    overlap: list[str] = []
    for path in files:
        shared = probe & _grams(path.read_text(encoding="utf-8"))
        overlap.extend(f"{path.name}: {' '.join(gram)}" for gram in list(shared)[:3])
    assert overlap == []


def test_invariance_sample_caps_at_probe_size() -> None:
    items = _items()
    assert len(invariance_ids(items, 100, 7)) == len(items)
    assert len(invariance_ids(items, 10, 7)) == 10
    assert invariance_ids([], 100, 7) == set()


def test_evidence_label_follows_the_claims() -> None:
    from probe_handwritten_grok import derive_evidence_label

    assert derive_evidence_label((("pipeline", "eq", "failed"),), {"pipeline": "passed"}) == "contradicted"
    assert derive_evidence_label((("pipeline", "eq", "passed"), ("qa", "absent", None)), {"pipeline": "passed", "qa": None}) == "insufficient"
    with pytest.raises(ValueError):
        derive_evidence_label((("qa", "absent", None),), {"qa": "passed"})
