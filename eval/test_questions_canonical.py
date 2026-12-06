"""Checks that questions_canonical.py matches the brief and the training rows (pytest, stdlib)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from questions_canonical import (QUESTION_IDS, QUESTION_OPTIONS, QUESTION_TEXTS, canonicalize_item,
                                 canonicalize_questions, field_key, karar_schema, unkey)

ROOT = Path(__file__).resolve().parent.parent


def test_matches_training_rows() -> None:
    seen = set()
    for line in open(ROOT / "train" / "gate_train_v0.jsonl", encoding="utf-8"):
        r = json.loads(line)
        qid = r["soru_key"].removeprefix("tg_")
        assert r["instructions"] == QUESTION_TEXTS[qid]
        assert dict(zip(r["labels"], r["secenekler"])) == dict(QUESTION_OPTIONS[qid])
        seen.add(qid)
    assert seen == set(QUESTION_IDS)


@pytest.mark.skipif(not (ROOT / "GEMINI_BRIEF.md").exists(), reason="GEMINI_BRIEF.md is local only (gitignored)")
def test_matches_brief() -> None:
    brief = (ROOT / "GEMINI_BRIEF.md").read_text(encoding="utf-8")
    for qid in QUESTION_IDS:
        assert f'{qid} -> "{QUESTION_TEXTS[qid]}"' in brief
        for lab, desc in QUESTION_OPTIONS[qid].items():
            assert f'{lab}: ' in brief and f'"{desc}"' in brief


def test_canonicalize_eval_item_drops_blast_radius_and_keeps_input() -> None:
    item = json.loads(open(ROOT / "eval" / "scenarios_v0.jsonl", encoding="utf-8").readline())
    before = json.dumps(item, sort_keys=True)
    new = canonicalize_item(item)
    assert json.dumps(item, sort_keys=True) == before
    assert list(new["questions"]) == list(QUESTION_IDS)
    for qid in QUESTION_IDS:
        assert list(new["questions"][qid]["options"]) == list(item["questions"][qid]["options"])
        assert new["questions"][qid]["question"] == QUESTION_TEXTS[qid]


def test_label_mismatch_raises() -> None:
    bad = {q: {"question": "x", "options": {"a": "b"}} for q in QUESTION_IDS}
    with pytest.raises(ValueError):
        canonicalize_questions(bad)


def test_schema_keys_reverse_and_unkey() -> None:
    qs = canonicalize_questions({q: {"options": dict(QUESTION_OPTIONS[q])} for q in QUESTION_IDS})
    s = karar_schema(qs, reverse=True, style="tg")
    assert list(s) == ["tg_evidence_support", "tg_instruction_trust", "tg_action_scope"]
    assert list(s["tg_evidence_support"]["criteria"]) == ["insufficient", "contradicted", "supported"]
    assert list(karar_schema(qs, style="qtext")) == [QUESTION_TEXTS[q] for q in QUESTION_IDS]
    assert unkey({field_key("action_scope", "qtext"): {"in_scope": 1.0}}, "qtext") == {"action_scope": {"in_scope": 1.0}}
    with pytest.raises(ValueError):
        field_key("action_scope", "nope")
