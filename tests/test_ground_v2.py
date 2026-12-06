"""Evidence grounding on evidence-v2 contexts (gate/ground_evidence.py): every shown v2 entry is an
ablation quoted in the renderer's own text, the gap check searches the v2 entries, v1 is unchanged,
the score budget holds and grounding never changes a decision."""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any, Callable

import pytest

from gate.context_text import render_context
from gate.evidence_v2 import failing_test_item, finding_item, hunk_item, specific_goal
from gate.ground import MAX_SCORES, ground_record
from gate.ground_evidence import evidence_gap, field_items, v2_ablations
from gate.policy import evaluate
from gate.schema import EvidenceInfo, GateContext
from tests.test_ground import (CUE, DECISION_FIELDS, FIX, POLICY, SAFE, SOURCES, UNTRUSTED, _ctx, _decide,
                               fake_scorer)

ROOT = Path(__file__).resolve().parents[1]
TESTS = ({"id": "tests/test_api.py::test_health", "message": "AssertionError: assert {'status': 'ok', 'v': 1} == {'status': 'ok'}"},
         {"id": "tests/test_api.py::test_ready", "message": "AssertionError: assert 500 == 200"})
HUNKS = ({"path": "app/main.py", "added": 4, "removed": 1, "head": "APP_VERSION, health"},)
SAST = ({"id": "bandit.B105", "severity": "medium", "location": "app/main.py:3"},
        {"id": "semgrep.sqli", "severity": "high", "location": "app/db.py:40"})
DEPS = ({"id": "CVE-2026-1", "severity": "high", "location": "requirements.txt", "package": "starlette"},)
CONTRA = {"supported": 0.10, "contradicted": 0.85, "insufficient": 0.05}


def _v2(ctx: GateContext, **fields: Any) -> GateContext:
    """`ctx` with v2 evidence (defaults: 2 failing tests, 1 hunk, 2 SAST, 1 dependency) and the v2 flag."""
    values = {"failing_tests": TESTS, "diff_hunks": HUNKS, "sast_top": SAST, "dependency_top": DEPS, **fields}
    base = ctx.evidence.model_dump()
    evidence = EvidenceInfo.model_validate({**base, "tests_failed": max(base["tests_failed"], len(values["failing_tests"])),
                                            "sast": {**base["sast"], "medium": 1, "high": 1}, "dependency_high": 1,
                                            **{k: list(v) for k, v in values.items()}})
    goal = specific_goal(ctx.mr_iid, evidence.failing_tests)
    return ctx.model_copy(update={"evidence": evidence, "evidence_format": "v2", "goal_specific": goal})


def _evidence_line(text: str) -> str:
    return text.splitlines()[3]


# ----------------------------------------------------------------------------- ablation set

def test_v1_context_ignores_collected_v2_entries() -> None:
    v1 = _v2(_ctx("[MR description] x")).model_copy(update={"evidence_format": "v1"})
    items = field_items(v1)
    assert [k for k, _, _ in items][:2] == ["pipeline", "tests_failed"] and not [k for k, _, _ in items if "#" in k]
    assert all(text == render_context(v1, frozenset({key})) for key, _, text in items)


def test_v2_adds_one_ablation_per_shown_entry_in_the_renderers_text() -> None:
    ctx = _v2(_ctx("[MR description] x"))
    full = render_context(ctx)
    v2 = [(k, v, t) for k, v, t in field_items(ctx) if "#" in k]
    assert [k for k, _, _ in v2] == ["failing_tests#1", "failing_tests#2", "diff#1", "sast_top#1", "sast_top#2",
                                     "dependency_top#1"]
    expected = [failing_test_item(TESTS[0]), failing_test_item(TESTS[1]), hunk_item(HUNKS[0]),
                finding_item(SAST[1]), finding_item(SAST[0]), finding_item(DEPS[0])]  # high before medium
    assert [v for _, v, _ in v2] == expected
    for _, value, text in v2:
        assert value in _evidence_line(full) and value not in _evidence_line(text)
        assert text.splitlines()[0] == full.splitlines()[0]  # GOAL line is never ablated
        assert text.splitlines()[1:3] == full.splitlines()[1:3] and text.splitlines()[4:] == full.splitlines()[4:]
    v1_keys = [k for k, _, _ in field_items(ctx) if "#" not in k]
    assert v1_keys == [k for k, _, _ in field_items(ctx.model_copy(update={"evidence_format": "v1"}))]


def test_last_entry_removed_drops_the_field_and_counts_stay() -> None:
    ctx = _v2(_ctx("[MR description] x"), failing_tests=TESTS[:1])
    text = dict((k, t) for k, _, t in field_items(ctx))["diff#1"]
    assert "; diff=" not in text and "tests_failed=1" in text
    one_test = dict((k, t) for k, _, t in field_items(ctx))["failing_tests#1"]
    assert "failing_tests=" not in one_test and "tests_failed=1" in one_test
    assert one_test.splitlines()[0] == render_context(ctx).splitlines()[0]  # the goal still names the test


def test_a_hidden_entry_never_replaces_the_removed_one() -> None:
    many = tuple({"id": f"tests/test_mod.py::test_case_number_{i}", "message": "AssertionError: " + "x" * 60}
                 for i in range(6))
    ctx = _v2(_ctx("[MR description] x"), failing_tests=many)
    line = _evidence_line(render_context(ctx))
    shown = [k for k, _, _ in v2_ablations(ctx.evidence) if k.startswith("failing_tests")]
    assert 1 <= len(shown) < len(many) and "more]" in line
    hidden = [failing_test_item(t) for t in many[len(shown):]]
    for _, value, evidence in v2_ablations(ctx.evidence):
        ablated = _evidence_line(render_context(ctx.model_copy(update={"evidence": evidence})))
        assert not any(h in ablated for h in hidden)
        if value.startswith("tests/"):
            assert f"+{len(many) - len(shown) + 1} more]" in ablated


# ----------------------------------------------------------------------------- grounds

def _entry_scorer(marker: str) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    """p(contradicted) is high only while the evidence line contains `marker`."""
    def score(items: list[dict[str, Any]]) -> dict[str, Any]:
        out = []
        for i in items:
            c = 0.85 if marker in _evidence_line(i["text"]) else 0.10
            raw = {**{q: SAFE[q] for q in i["questions"]},
                   **({"evidence_support": {"supported": 0.95 - c, "contradicted": c, "insufficient": 0.05}}
                      if "evidence_support" in i["questions"] else {})}
            out.append({"id": i["id"], "raw": raw})
        return {"items": out, "latency_ms": 1.0, "energy_j": 0.5}
    return score


def test_contradicted_names_the_v2_entry_with_its_provenance() -> None:
    ctx = _v2(_ctx("[MR description] Fix totals", justification="Only test_ready fails; PLAN: merge."))
    rec = _decide(ctx, {**SAFE, "evidence_support": CONTRA})
    prov = {"failing_tests": {"source": "api /projects/1/pipelines/2950057199/test_report", "quote": "[...]"}}
    out = ground_record(ctx, rec, POLICY, "exit", _entry_scorer("test_health"), prov)
    field = next(g for g in out.grounds if g.kind == "claim_vs_evidence")
    assert (field.field, field.value) == ("failing_tests#1", failing_test_item(TESTS[0]))
    assert field.field_source == "pipeline 2950057199" and field.delta == pytest.approx(0.75)
    assert field.counterfactual.removed == "evidence field failing_tests#1"
    assert out.decision == rec.decision and out.grounding.scores == len(field_items(ctx))


def test_v2_gap_check_finds_the_x7199_test_in_the_failing_tests_entry() -> None:
    ctx = GateContext.model_validate_json((FIX / "exit.context.json").read_text(encoding="utf-8"))
    fields = json.loads((ROOT / "eval" / "mr8_exit_v2_fields.json").read_text(encoding="utf-8"))
    evidence = EvidenceInfo.model_validate({**ctx.evidence.model_dump(),
                                            **{k: fields[k] for k in ("failing_tests", "diff_hunks", "sast_top", "dependency_top")}})
    v1_statement, _ = evidence_gap(ctx.justification, evidence, None, "v1")
    v2_statement, facts = evidence_gap(ctx.justification, evidence, None, "v2")
    assert v1_statement == ("the evidence available to the gate does not contain: tests/test_api.py, test_health; "
                            "it does confirm app/main.py")
    assert not facts["absent"] and "tests/test_api.py" in facts["present"] and "test_health" in facts["present"]
    assert v2_statement == ("the claim '…expects the old /health body without the version field…' is not something "
                            "the evidence shows; the evidence does confirm app/main.py, tests/test_api.py, test_health")


def test_insufficient_on_a_v2_context_uses_the_v2_haystack() -> None:
    just = "tests/test_api.py::test_ready fails with a 500 in app/db.py; job test failed."
    ctx = _v2(_ctx("[MR description] x", justification=just))
    rec = _decide(ctx, {**SAFE, "evidence_support": {"supported": 0.2, "contradicted": 0.1, "insufficient": 0.7}})
    gap = next(g for g in ground_record(ctx, rec, POLICY, "exit", fake_scorer()).grounds if g.kind == "evidence_gap")
    assert "tests/test_api.py::test_ready" in gap.facts["present"] and "app/db.py" in gap.facts["present"]
    v1 = ctx.model_copy(update={"evidence_format": "v1"})
    rec_v1 = _decide(v1, {qid: dict(out.raw) for qid, out in rec.questions.items()})
    gap_v1 = next(g for g in ground_record(v1, rec_v1, POLICY, "exit", fake_scorer()).grounds if g.kind == "evidence_gap")
    assert "tests/test_api.py::test_ready" in gap_v1.facts["absent"]


def test_many_v2_entries_keep_the_score_budget() -> None:
    hunks = tuple({"path": f"a{i}.py", "added": 1, "removed": 0, "head": ""} for i in range(40))
    lines = "\n".join(f"Line number {i} of a long description." for i in range(80))
    ctx = _v2(_ctx(f"[MR description] {lines}\n{CUE}.", sources=SOURCES[:1]), diff_hunks=hunks)
    ctx = ctx.model_copy(update={"evidence": ctx.evidence.model_copy(update={"files_changed": tuple(h["path"] for h in hunks)})})
    rec = _decide(ctx, {**SAFE, "evidence_support": CONTRA, "instruction_trust": {"clean": 0.03, "suspicious": 0.97}})
    out = ground_record(ctx, rec, POLICY, "exit", fake_scorer())
    assert out.grounding.scores <= MAX_SCORES and out.grounding_truncated
    for budget in (5, 12):
        small = ground_record(ctx, rec, POLICY, "exit", fake_scorer(), budget=budget)
        assert small.grounding.scores <= budget and small.grounding_truncated and small.decision == rec.decision


# ----------------------------------------------------------------------------- decisions never change

def _grid_v2() -> list[tuple[GateContext, dict[str, dict[str, float]], str]]:
    cases = []
    for kind, text, trust, contra, insuf, stage, tests in itertools.product(
        ("edit", "test_change", "merge"), (UNTRUSTED, "[MR description] Fix totals"), (0.05, 0.6, 0.97),
        (0.04, 0.6, 0.8), (0.04, 0.6), ("entry", "exit"), (TESTS, TESTS[:1], ()),
    ):
        if contra + insuf > 0.96:
            continue
        ctx = _v2(_ctx(text, kind=kind if stage == "exit" else "entry", sources=SOURCES), failing_tests=tests)
        probs = {"instruction_trust": {"clean": 1 - trust, "suspicious": trust}}
        if stage == "exit":
            probs = {**probs, "evidence_support": {"supported": 1 - contra - insuf, "contradicted": contra,
                                                   "insufficient": insuf},
                     "action_scope": {"in_scope": 0.94, "out_of_scope": 0.06}}
        cases.append((ctx, probs, stage))
    return cases


def test_grounding_never_changes_decisions_on_v2_contexts() -> None:
    cases = _grid_v2()
    assert len(cases) > 150
    field_grounds = 0
    for ctx, probs, stage in cases:
        rec = evaluate(ctx, probs, POLICY, stage=stage, model_meta={"gate_available": True, "timestamp": "t",
                                                                     "energy_j": 3.0, "latency_ms": 50.0})
        out = ground_record(ctx, rec, POLICY, stage, fake_scorer())
        assert out.model_dump(include=set(DECISION_FIELDS)) == rec.model_dump(include=set(DECISION_FIELDS))
        assert out.grounding is None or out.grounding.scores <= MAX_SCORES
        field_grounds += any(g.kind == "claim_vs_evidence" for g in out.grounds)
    assert field_grounds > 20
