"""An entry hold is approved on the MR pipeline (turnike-approve-entry), never with the exit job's "approve and
run the flow again": every entry-hold surface names its own job and the way back (mention the flow again)."""
import re
from pathlib import Path

from gate import receipt_design
from gate.explain import explain_fired
from gate.export_design import export_design
from gate.note import render_design_note
from gate.policy import load_policy
from gate.schema import DecisionRecord

POLICY = load_policy(Path(__file__).resolve().parents[1] / "turnike-policy.yml")


def _advice(stage: str, hard=(), model=()) -> str:
    return " ".join(explain_fired(POLICY, hard, model, None, stage=stage)[0].advice).lower()


def test_injection_escalate_advice_depends_on_the_stage() -> None:
    entry = _advice("entry", model=("injection_escalate",))
    assert "turnike-approve-entry" in entry and "mention the flow again" in entry and "approve and run" not in entry
    exit_ = _advice("exit", model=("injection_escalate",))
    assert "approve and run the flow again" in exit_ and "turnike-approve-entry" not in exit_


def test_scan_budget_advice_at_entry_points_to_the_mr_and_the_policy() -> None:
    entry = _advice("entry", hard=("scan_budget_exceeded",))
    assert "approve and run" not in entry and "turnike-approve-entry" in entry and "scan limits" in entry
    assert "turnike-approve-entry" not in _advice("exit", hard=("scan_budget_exceeded",))


def test_without_a_stage_the_exit_wording_is_kept() -> None:
    assert "approve" in " ".join(explain_fired(POLICY, (), ("injection_escalate",), None)[0].advice).lower()


# The rest of an entry hold's surfaces (footer, audit state) must not promise approval either (audit, 2026-10-19).
SAMPLES = Path(__file__).resolve().parent / "fixtures" / "sample_decisions"
ENTRY_HOLD = "entry-103-20261014T181000Z.json"
SCI = {"functional_unit": "decision", "timing": {"frontier_run_s": 75.0, "frontier_run_credits": 2.5}}
META = {"id": "E0103", "reviewer": "@reviewer"}
# the exit hold's promises, wrong on an entry receipt: a reviewer, "if a person approves", the exit approve job
EXIT_PROMISES = re.compile(r"\breviewer\b|if a person approves|approve and run the flow again|\bturnike-approve\b(?!-entry)",
                           re.IGNORECASE)
ENTRY_FOOTER = ("| **Deferred** Held before the agent ran. A person approves it (turnike-approve-entry on this pipeline) "
                "or fixes the cause, then mentions the flow again{cost}; nothing is counted as saved. |")


def _sample(name: str) -> DecisionRecord:
    return DecisionRecord.model_validate_json((SAMPLES / name).read_text(encoding="utf-8"))


def _posted(record: DecisionRecord) -> str:
    """The whole receipt as CI posts it on the MR (gate/note.py), with the frontier cost known."""
    return render_design_note(record, sci=SCI, mr_meta=META, policy=POLICY, for_posting=True)


def test_entry_hold_receipt_names_its_own_approve_job_and_no_exit_promise() -> None:
    receipt = _posted(_sample(ENTRY_HOLD))
    assert ENTRY_FOOTER.format(cost=" (~2.5 credits)") in receipt
    assert "turnike-approve-entry" in receipt
    assert EXIT_PROMISES.search(receipt) is None, EXIT_PROMISES.search(receipt)


def test_entry_hold_footer_without_a_known_cost() -> None:
    d = export_design(_sample(ENTRY_HOLD), None, META, POLICY)
    assert ENTRY_FOOTER.format(cost="") in receipt_design.render(d)


def test_exit_hold_receipt_keeps_the_approval_wording() -> None:
    exit_hold = _sample(ENTRY_HOLD).model_copy(update={"stage": "exit"})
    receipt = _posted(exit_hold)
    assert "Harmless: approve and run the flow again." in receipt and "Held before the agent ran" not in receipt
    # a deferred footer on a record that is not an entry hold keeps the approval wording
    d = {**export_design(_sample("exit-104-20261014T181500Z.json"), None, META, POLICY), "deferred": True}
    assert ("| **Deferred** The frontier flow has not run yet. If a person approves, it runs (~2.5 credits); "
            "nothing is counted as saved. |") in receipt_design.render(d, SCI)


# Holds no rule made (allow_min, escalate_default) and a gate that did not answer must not promise approval
# at entry either (sub-agent review, 2026-10-19: real receipt E9841, tests/fixtures/receipts/entry_escalate_allow_min.md).
def test_threshold_and_autonomy_holds_depend_on_the_stage() -> None:
    for outcome in ("allow_min", "escalate_default"):
        entry = " ".join(explain_fired(POLICY, (), (), outcome, stage="entry")[0].advice).lower()
        assert "turnike-approve-entry" in entry and "mention the flow again" in entry, (outcome, entry)
        assert "approve or close the flow" not in entry and "approve it, or close" not in entry, (outcome, entry)
        exit_ = " ".join(explain_fired(POLICY, (), (), outcome, stage="exit")[0].advice).lower()
        assert "turnike-approve-entry" not in exit_ and "approve" in exit_


def test_threshold_entry_advice_without_a_policy_comes_from_the_catalog() -> None:
    entry = " ".join(explain_fired(None, (), (), "allow_min", stage="entry")[0].advice).lower()
    assert "turnike-approve-entry" in entry and "mention the flow again" in entry


def _no_rule_entry_hold(**update) -> DecisionRecord:
    return _sample(ENTRY_HOLD).model_copy(update={"model_rules_fired": [], "explanations": [],
                                                  "reasons": ["allow_min 0.75 not met: instruction_trust 0.61"], **update})


def test_low_confidence_entry_hold_receipt_names_its_own_approve_job() -> None:
    receipt = _posted(_no_rule_entry_hold())
    assert "play turnike-approve-entry on this pipeline and mention the flow again" in receipt
    assert EXIT_PROMISES.search(receipt) is None, EXIT_PROMISES.search(receipt)


# gate/approval.py refuses every record of an outage ("an outage is never approved"): no surface of such a hold may
# name an approve job or promise an approval (audit, 2026-10-19).
APPROVAL_PROMISE = re.compile(r"turnike-approve|\bapproves?\b|\breviewer\b|waiting for", re.IGNORECASE)
OUTAGE_TODO = ("The gate was unreachable, so Turnike failed closed. Retry {job} once the gate answers, or fix the cause. "
               "An outage is never approved.")
OUTAGE_FOOTER = ("| **Deferred** Held because the gate was unreachable, and an outage is never approved. Retry turnike-entry "
                 "once the gate answers, then mention the flow again (~2.5 credits); nothing is counted as saved. |")


def _outage_exit_hold(**update) -> DecisionRecord:
    return _sample("exit-104-20261014T181500Z.json").model_copy(update={
        "decision": "ESCALATE", "gate_available": False, "hard_rules_fired": [], "model_rules_fired": [],
        "explanations": [], "questions": {}, "model": "unavailable", **update})


def _outage_holds() -> dict[str, DecisionRecord]:
    """Both stages, without a rule and with a hard ESCALATE rule whose own advice says to approve."""
    return {"entry": _no_rule_entry_hold(gate_available=False, questions={}, model="unavailable"),
            "entry+rule": _no_rule_entry_hold(gate_available=False, questions={}, model="unavailable",
                                              hard_rules_fired=["scan_budget_exceeded"]),
            "exit": _outage_exit_hold(),
            "exit+rule": _outage_exit_hold(hard_rules_fired=["high_blast_needs_approval"])}


def test_gate_unavailable_entry_hold_checklist_never_mentions_approval() -> None:
    for name, record in _outage_holds().items():
        todo = export_design(record, None, META, POLICY)["todo"]
        job = "turnike-entry" if name.startswith("entry") else "turnike-exit"
        assert todo == [OUTAGE_TODO.format(job=job)], name
        assert len(todo[0]) <= 160 and "unreachable" in todo[0] and "never approved" in todo[0]
        assert APPROVAL_PROMISE.search(" ".join(todo)) is None, (name, todo)


def test_gate_unavailable_hold_receipt_and_audit_promise_no_approval() -> None:
    for name, record in _outage_holds().items():
        receipt = _posted(record)
        assert APPROVAL_PROMISE.search(receipt) is None, (name, APPROVAL_PROMISE.search(receipt))
        assert (OUTAGE_FOOTER in receipt) is name.startswith("entry"), name  # only an entry hold is deferred
        audit = export_design(record, None, META, POLICY)["audit"]
        job = "turnike-entry" if name.startswith("entry") else "turnike-exit"
        assert (audit["approval_state"], audit["approval"]) == (
            "held", f"never approved, the gate was unreachable; retry {job} once the gate answers or fix the cause"), name
    # a deferred footer on an outage that is not an entry hold (an older design record) names no approval either
    d = {**export_design(_outage_exit_hold(), None, META, POLICY), "deferred": True}
    footer = receipt_design.render(d, SCI)
    assert OUTAGE_FOOTER.replace("turnike-entry", "turnike-exit") in footer and APPROVAL_PROMISE.search(footer) is None


def test_gate_unavailable_block_keeps_its_rule_advice() -> None:
    # a BLOCK is final whether or not the model answered: its rule's advice stays, and it never promised an approval
    block = _outage_exit_hold(decision="BLOCK", hard_rules_fired=["ci_failed_blocks_merge"])
    d = export_design(block, None, META, POLICY)
    assert d["todo"] and d["todo"] != [OUTAGE_TODO.format(job="turnike-exit")]
    assert d["audit"]["approval_state"] == "stopped" and APPROVAL_PROMISE.search(" ".join(d["todo"])) is None
