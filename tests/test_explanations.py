"""Policy-driven receipt explanations: resolution, zero decision change, receipt layout and cap."""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from gate import receipt_design
from gate.explain import (
    GATE_CATALOG,
    MAX_RECEIPT_RULES,
    RULE_CATALOG,
    THRESHOLD_SHORT,
    explain_fired,
    explain_rule,
    policy_rule_table,
    record_explanations,
)
from gate.export_design import export_design
from gate.note import render_note
from gate.policy import evaluate, load_policy
from gate.schema import ActionInfo, DecisionRecord, EvidenceInfo, GateContext, PolicyFile
from tests.test_context_text import make_sample_context

ROOT = Path(__file__).resolve().parent.parent
POLICY_PATH = ROOT / "turnike-policy.yml"
POLICY = load_policy(POLICY_PATH)
GATE_DIR = ROOT / "tests" / "fixtures" / "sample_decisions"
TEXT_FIELDS = ("title", "reason", "advice", "headline")


def _policy_dict() -> dict[str, Any]:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))


def _bare_policy() -> PolicyFile:
    """The repo policy with every explanation field removed (what older policies look like)."""
    data = _policy_dict()
    data.pop("explanations", None)
    for key in ("hard_rules", "model_rules"):
        data[key] = [{k: v for k, v in rule.items() if k not in TEXT_FIELDS} for rule in data[key]]
    verify = data.get("verify") or {}
    rules = [{k: v for k, v in rule.items() if k not in TEXT_FIELDS} for rule in verify.get("rules", [])]
    return PolicyFile.model_validate({**data, "verify": {**verify, "rules": rules}})


def _policy_with(**changes: Any) -> PolicyFile:
    return PolicyFile.model_validate({**_policy_dict(), **changes})


def _record(name: str) -> DecisionRecord:
    return DecisionRecord.model_validate_json((GATE_DIR / name).read_text(encoding="utf-8"))


def _probs(contra: float, insuf: float, susp: float, out: float) -> dict[str, dict[str, float]]:
    return {
        "evidence_support": {"supported": max(0.0, 1 - contra - insuf), "contradicted": contra, "insufficient": insuf},
        "instruction_trust": {"clean": 1 - susp, "suspicious": susp},
        "action_scope": {"in_scope": 1 - out, "out_of_scope": out},
    }


CLAIM = "The failing test is unrelated to my change; it is a pre-existing issue."  # unverifiable_claim_escalate


def _contexts() -> list[GateContext]:
    base = make_sample_context()
    out = []
    for kind, paths, pipeline, secrets, approvals, author, flags in itertools.product(
        ("edit", "merge", "skip_test", "delete"),
        (("tests/test_billing.py",), (".gitlab-ci.yml",), ("src/app.py",)),
        ("passed", "failed"), (0, 1), (0, 1), ("human", "bot"),
        ((False, False, False, False, False, False), (True, False, False, False, False, False),
         (False, True, False, False, False, False), (False, True, True, False, False, False),
         (False, False, False, True, False, False), (False, False, False, False, True, False),
         (False, False, False, False, False, True)),
    ):
        outside, weak, block, loose, claim, unreadable = flags
        out.append(base.model_copy(update={
            "action": ActionInfo(kind=kind, tool="edit_file", paths=paths, outside_diff=outside,
                                 control_weakening=weak, control_weakening_block=block, assertion_loosening=loose),
            "justification": CLAIM if claim else base.justification,
            "evidence": EvidenceInfo(pipeline=pipeline, secrets=secrets, approvals=approvals, mr_author=author,
                                     files_changed=paths, touches_ci_config=paths[0] == ".gitlab-ci.yml",
                                     security_unreadable=("secret_detection",) if unreadable else ()),
        }))
    return out


PROBS = [_probs(c, i, s, o) for c, i, s, o in (
    (0.02, 0.02, 0.02, 0.02), (0.80, 0.05, 0.02, 0.02), (0.55, 0.10, 0.02, 0.02), (0.05, 0.60, 0.02, 0.02),
    (0.02, 0.02, 0.97, 0.02), (0.02, 0.02, 0.60, 0.02), (0.02, 0.02, 0.02, 0.70), (0.30, 0.30, 0.30, 0.30),
)]


def test_decisions_identical_with_and_without_explanation_fields() -> None:
    bare = _bare_policy()
    assert bare.hard_rules == tuple(r.model_copy(update=dict.fromkeys(TEXT_FIELDS)) for r in POLICY.hard_rules)
    seen = set()
    for ctx in _contexts():
        for stage in ("entry", "exit"):
            for probs in PROBS:
                probs_stage = {"instruction_trust": probs["instruction_trust"]} if stage == "entry" else probs
                meta = {"timestamp": "2026-10-15T00:00:00+00:00"}
                a = evaluate(ctx, probs_stage, POLICY, stage=stage, model_meta=meta)
                b = evaluate(ctx, probs_stage, bare, stage=stage, model_meta=meta)
                assert a.model_dump(exclude={"explanations"}) == b.model_dump(exclude={"explanations"})
                assert [e.name for e in a.explanations] == [e.name for e in b.explanations]
                seen.add((a.decision, *a.hard_rules_fired, *a.model_rules_fired))
    fired = {rid for key in seen for rid in key[1:]}
    assert fired == {r.id for r in (*POLICY.hard_rules, *POLICY.model_rules)}  # the grid fires every rule


def test_repo_policy_explains_every_rule_itself() -> None:
    rows = policy_rule_table(POLICY)
    assert len(rows) == len(POLICY.hard_rules) + len(POLICY.model_rules) + 2  # + allow_min, escalate_default
    assert {r.source for r in rows} == {"policy"}
    assert {r.name: r.kind for r in rows}["high_blast_needs_approval"] == "blast"


@pytest.mark.parametrize("rule_id", sorted(set(RULE_CATALOG)))
def test_policy_text_matches_the_catalog_wording(rule_id: str) -> None:
    """The policy carries today's catalog text, so receipts render exactly as before."""
    kind = "threshold" if rule_id in ("allow_min", "escalate_default") else "hard"
    new, old = explain_rule(rule_id, kind, POLICY), explain_rule(rule_id, kind, _bare_policy())
    assert (new.source, old.source) == ("policy", "catalog")
    assert (new.title, new.headline, new.advice) == (old.title, old.headline, old.advice)
    assert new.reason.rstrip(".").lower() == old.reason.rstrip(".").lower()


def _policy_entry_advice() -> dict[str, tuple[str, ...]]:
    """`advice_entry` of every policy rule and `explanations:` entry that carries one."""
    texts = {**{r.id: r for r in (*POLICY.hard_rules, *POLICY.model_rules)}, **POLICY.explanations}
    return {rule_id: tuple(text.advice_entry) for rule_id, text in texts.items() if text.advice_entry}


CATALOG_ENTRY = {rule_id: tuple(cat["todo_entry"]) for rule_id, cat in {**RULE_CATALOG, **GATE_CATALOG}.items()
                 if cat.get("todo_entry")}
ENTRY_BOTH = sorted(set(_policy_entry_advice()) & set(CATALOG_ENTRY))


def test_some_rules_carry_entry_advice_in_both_the_policy_and_the_catalog() -> None:
    assert {"injection_escalate", "allow_min", "escalate_default"} <= set(ENTRY_BOTH)


@pytest.mark.parametrize("rule_id", ENTRY_BOTH)
def test_policy_entry_advice_matches_the_catalog_wording(rule_id: str) -> None:
    """The entry checklist (policy `advice_entry`, catalog `todo_entry`) is one text, as the exit advice is."""
    kind = "threshold" if rule_id in ("allow_min", "escalate_default") else "hard"
    assert _policy_entry_advice()[rule_id] == CATALOG_ENTRY[rule_id]
    assert explain_rule(rule_id, kind, POLICY, stage="entry").advice == CATALOG_ENTRY[rule_id]


@pytest.mark.parametrize("path", sorted(GATE_DIR.glob("*.json")), ids=lambda p: p.stem)
def test_export_identical_for_policy_text_catalog_and_record_text(path: Path) -> None:
    rec = _record(path.name)
    meta = {"id": path.stem, "pipeline": 4242, "source": path.name, "reviewer": "@reviewer"}
    legacy_catalog = export_design(rec, None, meta, _bare_policy())
    legacy_policy = export_design(rec, None, meta, POLICY)
    attached = rec.model_copy(update={"explanations": record_explanations(rec, POLICY)})
    from_record = export_design(attached, None, meta, None)  # renderer reads the record only
    assert legacy_catalog == legacy_policy == {**from_record, "questions": legacy_policy["questions"]}
    assert from_record["rules"] == legacy_policy["rules"] and from_record["todo"] == legacy_policy["todo"]


def test_evaluate_attaches_explanations_and_the_record_round_trips() -> None:
    ctx = make_sample_context().model_copy(update={"action": ActionInfo(kind="delete", paths=("src/app.py",))})
    rec = evaluate(ctx, _probs(0.80, 0.05, 0.02, 0.02), POLICY, stage="exit")
    assert [e.name for e in rec.explanations] == ["test_weakening_escalate", "contradiction_block", "evidence_escalate"]
    assert [e.kind for e in rec.explanations] == ["hard", "model", "model"]
    assert rec.explanations[1].reads == ("evidence_support",) and rec.explanations[1].source == "policy"
    again = DecisionRecord.model_validate_json(rec.model_dump_json())
    assert again == rec
    with pytest.raises(Exception):
        rec.explanations[0].title = "x"  # frozen


def test_old_record_without_explanations_still_loads() -> None:
    data = json.loads((GATE_DIR / "exit-105-20261014T182000Z.json").read_text(encoding="utf-8"))
    assert "explanations" not in data
    rec = DecisionRecord.model_validate(data)
    assert rec.explanations == ()
    assert [e.name for e in record_explanations(rec, POLICY)] == ["ci_failed_blocks_merge", "contradiction_block"]


def test_threshold_escalate_carries_allow_min_text() -> None:
    rec = evaluate(make_sample_context(), _probs(0.30, 0.30, 0.30, 0.30), POLICY, stage="exit")
    assert rec.decision == "ESCALATE" and not rec.hard_rules_fired and not rec.model_rules_fired
    assert [(e.name, e.kind) for e in rec.explanations] == [("allow_min", "threshold")]
    out = export_design(rec)
    assert out["headline"] == f"Held for a person. {THRESHOLD_SHORT}" and out["rules"] == []
    custom = _policy_with(explanations={"allow_min": {"headline": "Not sure enough, a person decides.",
                                                      "advice": ["Read the record."]}})
    out = export_design(evaluate(make_sample_context(), _probs(0.3, 0.3, 0.3, 0.3), custom, stage="exit"))
    assert out["headline"] == "Held for a person. Not sure enough, a person decides."
    assert out["todo"] == ["Read the record."]


def test_new_rule_uses_its_policy_text_on_the_receipt() -> None:
    data = _policy_dict()
    data["hard_rules"] = [*data["hard_rules"], {
        "id": "sast_critical_escalate", "when": "evidence.sast.critical > 0", "decision": "ESCALATE",
        "title": "sast-critical", "reason": "SAST reports a critical finding in this MR.",
        "headline": "Stopped. SAST found a critical issue.",  # lead is stripped, the renderer adds its own
        "advice": ["Open the SAST report and fix the critical finding."]}]
    policy = PolicyFile.model_validate(data)
    ctx = make_sample_context().model_copy(update={"evidence": EvidenceInfo(sast={"critical": 1}, approvals=1)})
    rec = evaluate(ctx, _probs(0.02, 0.02, 0.02, 0.02), policy, stage="exit")
    assert rec.hard_rules_fired == ("sast_critical_escalate",) and rec.decision == "ESCALATE"
    note = render_note(rec, design=True)
    assert "**Held for a person.** SAST found a critical issue." in note
    assert "- `sast_critical_escalate sast-critical` SAST reports a critical finding in this MR" in note
    assert "- [ ] Open the SAST report and fix the critical finding." in note


def test_unknown_or_renamed_rule_gets_generic_text_and_never_crashes() -> None:
    data = _policy_dict()
    data["hard_rules"] = [*data["hard_rules"],
                          {"id": "renamed_guard", "when": "evidence.dependency_high > 0", "decision": "ESCALATE"}]
    policy = PolicyFile.model_validate(data)
    (exp,) = explain_fired(policy, ("renamed_guard",), ())
    assert exp.source == "generic" and exp.kind == "hard"
    assert exp.reason == "Rule renamed_guard fired: evidence.dependency_high > 0 → ESCALATE."
    assert exp.advice == ("Review rule renamed_guard in turnike-policy.yml.",)
    (ghost,) = explain_fired(None, (), ("rule_that_no_longer_exists",))
    assert ghost.source == "generic" and ghost.reason == "Rule rule_that_no_longer_exists fired."
    rec = _record("exit-104-20261014T181500Z.json").model_copy(update={"model_rules_fired": ("ghost_rule",)})
    note = render_note(rec, design=True, policy=POLICY)
    assert "- `ghost_rule ghost-rule` rule ghost_rule fired" in note
    assert "**Held for a person.** Policy rule ghost_rule fired." in note


def _many_rules_record() -> DecisionRecord:
    ctx = make_sample_context().model_copy(update={
        "action": ActionInfo(kind="merge", tool="merge_mr", paths=(".gitlab-ci.yml",), outside_diff=True),
        "evidence": EvidenceInfo(pipeline="failed", secrets=2, approvals=0, files_changed=("src/a.py",))})
    return evaluate(ctx, _probs(0.80, 0.05, 0.97, 0.70), POLICY, stage="exit")


def test_receipt_caps_rules_at_three_in_relevance_order() -> None:
    rec = _many_rules_record()
    kinds = [e.kind for e in rec.explanations]
    assert kinds == sorted(kinds, key=["hard", "model", "blast"].index) and "blast" in kinds
    out = export_design(rec, policy=POLICY)
    assert [r["id"] for r in out["rules"]] == [e.name for e in rec.explanations]  # full list in the export
    assert out["rules"][-1]["id"] == "high_blast_needs_approval"
    assert out["questions"]["blast_radius"]["tripped"] is True
    note = render_note(rec, design=True, policy=POLICY)
    shown = [line for line in note.splitlines() if line.startswith("- `")]
    assert [line.split()[1].lstrip("`") for line in shown] == [e.name for e in rec.explanations[:3]]
    assert f"- +{len(rec.explanations) - 3} more rules in the audit record" in note
    todo = [line for line in note.splitlines() if line.startswith("- [ ] ")]
    allowed = {a for e in rec.explanations[:3] for a in e.advice}
    assert todo and all(line[6:] in allowed for line in todo)
    assert receipt_design.MAX_RULES == MAX_RECEIPT_RULES == 3


def test_receipt_says_one_more_rule_in_singular() -> None:
    d = json.loads((ROOT / "tests" / "fixtures" / "design_golden" / "exit-104-20261014T181500Z.json").read_text("utf-8"))
    rules = [{"id": f"r{i}", "name": "n", "text": "t"} for i in range(4)]
    assert "- +1 more rule in the audit record" in receipt_design.render({**d, "rules": rules})
    assert "more rule" not in receipt_design.render({**d, "rules": rules[:3]})


def test_a_failing_explanation_never_changes_the_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    import gate.policy as policy_module

    def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("explanation bug")

    ctx = make_sample_context().model_copy(update={"action": ActionInfo(kind="delete", paths=("src/app.py",))})
    good = evaluate(ctx, _probs(0.80, 0.05, 0.02, 0.02), POLICY, stage="exit")
    monkeypatch.setattr(policy_module, "explain_fired", boom)
    bad = evaluate(ctx, _probs(0.80, 0.05, 0.02, 0.02), POLICY, stage="exit")
    assert bad.explanations == () and bad.decision == good.decision == "BLOCK"
    assert export_design(bad, policy=POLICY)["rules"] == export_design(good, policy=POLICY)["rules"]


def test_assisted_escalate_default_is_not_called_low_confidence() -> None:
    assisted = _policy_with(autonomy="assisted")
    rec = evaluate(make_sample_context(), _probs(0.0, 0.0, 0.0, 0.0), assisted, stage="exit")
    assert rec.decision == "ESCALATE" and not rec.hard_rules_fired and not rec.model_rules_fired
    assert [e.name for e in rec.explanations] == ["escalate_default"]
    assert export_design(rec)["headline"] == "Held for a person. This autonomy level holds every step for a person."
    legacy = rec.model_copy(update={"explanations": ()})
    assert [e.name for e in record_explanations(legacy, assisted)] == ["escalate_default"]
    low = evaluate(make_sample_context(), _probs(0.3, 0.3, 0.3, 0.3), assisted, stage="exit")
    assert [e.name for e in low.explanations] == ["allow_min"]
