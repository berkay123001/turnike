"""gate/receipt_parse.py: read posted receipts back (fixtures are real MR notes, user name redacted)."""
from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest

from gate.receipt_parse import (
    Receipt,
    Score,
    hold_keys,
    link_approvals,
    parse_receipt,
    skip_reason,
    unique_receipts,
)

FIXTURES = Path(__file__).parent / "fixtures" / "receipts"


def note(name: str) -> str:
    return (FIXTURES / f"{name}.md").read_text(encoding="utf-8")


def parsed(name: str) -> Receipt:
    receipt = parse_receipt(note(name))
    assert receipt is not None, skip_reason(note(name))
    return receipt


def placed(name: str, mr: int = 6, at: str = "2026-10-19T00:00:00Z", nid: int = 1, project: str = "1") -> Receipt:
    return replace(parsed(name), project=project, mr_iid=mr, created_at=at, note_id=nid)


def test_exit_hold_with_two_rules() -> None:
    r = parsed("exit_escalate_two_rules")
    assert (r.decision_id, r.stage, r.outcome, r.pipeline) == ("X7142", "exit", "ESCALATE", 2961137142)
    assert r.rules == ("test_weakening_escalate", "assertion_loosening_escalate") and r.rules_more == 0
    assert r.hold_reason is None and r.is_hold
    assert r.scores["instruction_trust"] == Score(p=0.96, label="clean", tripped=False)
    assert r.scores["evidence_support"] == Score(p=0.88, label="supported", tripped=False)
    assert r.headline.startswith("Held for a person. This step would skip")


def test_tripped_question_is_marked() -> None:
    r = parsed("exit_escalate_more_rules")
    assert r.scores["evidence_support"] == Score(p=0.68, label="contradicted", tripped=True)
    assert r.scores["action_scope"].tripped is False


def test_more_rules_than_the_receipt_shows_are_counted_not_named() -> None:
    r = parsed("exit_escalate_more_rules")
    assert r.rules == ("test_weakening_escalate", "outside_diff_escalate", "injection_escalate")
    assert r.rules_more == 1


def test_approval_names_the_hold_the_person_and_every_rule() -> None:
    r = parsed("approve_approved")
    assert (r.decision_id, r.stage, r.outcome, r.pipeline) == ("A7142", "approve", "APPROVED", 2961137142)
    assert r.approves == "X7142"
    assert "@\u200breviewer1" in note("approve_approved")  # the receipt's mention guard ...
    assert r.approver == "reviewer1"  # ... is undone for reading
    assert r.approver_role == "Developer (30)"
    assert r.rules == ("test_weakening_escalate", "assertion_loosening_escalate")
    assert not r.is_hold and r.refusal is None


def test_refused_approval_keeps_what_the_job_found() -> None:
    r = parsed("approve_not_approved")
    assert r.outcome == "NOT APPROVED" and r.approves == "X4187"
    assert r.refusal == "@reviewer1 has Developer (30); approvals need Maintainer (40)"


def test_verify_after_an_approval_names_it() -> None:
    allow, held = parsed("verify_allow_after_approval"), parsed("verify_escalate_after_approval")
    assert (allow.outcome, allow.approval_ref, allow.approves, allow.approval_status) == ("ALLOW", "A7142", "X7142", "approved")
    assert allow.approver == "reviewer1" and allow.rules == ()
    assert (held.outcome, held.approval_ref, held.approves) == ("ESCALATE", "A2592", "X2592")
    assert held.rules == ("verify_test_job_failed",) and held.is_hold


def test_entry_receipts() -> None:
    allow = parsed("entry_allow")
    assert (allow.stage, allow.outcome, allow.rules, allow.hold_reason) == ("entry", "ALLOW", (), None)
    assert set(allow.scores) == {"instruction_trust"}  # the other questions are "checked at the exit gate"
    budget = parsed("entry_escalate_scan_budget")
    assert budget.rules == ("scan_budget_exceeded", "injection_escalate")
    assert budget.scores["instruction_trust"] == Score(p=0.89, label="suspicious", tripped=True)


@pytest.mark.parametrize("name", ["entry_escalate_allow_min", "legacy_entry_escalate_no_why"])
def test_a_hold_no_rule_made_is_the_threshold(name: str) -> None:
    r = parsed(name)  # the newer receipt names "rule allow_min" in its evidence; the older one only in the headline
    assert r.rules == () and r.hold_reason == "allow_min" and hold_keys(r) == ("allow_min",)


def test_gate_unavailable_hold() -> None:
    r = parsed("entry_gate_unavailable")
    assert r.hold_reason == "gate_unavailable" and r.scores == {}


def test_legacy_receipt_with_a_pipeline_number_as_id() -> None:
    r = parsed("legacy_entry_block")
    assert (r.decision_id, r.stage, r.outcome, r.pipeline) == ("2948619492", "entry", "BLOCK", 2948619492)
    assert hold_keys(r) == ("injection_block", "injection_escalate")


@pytest.mark.parametrize("body", ["", "just a comment", "**Turnike summary**\n\n- entry gate: **ALLOW**",
                                  "@ai-turnike-supervisor the pipeline is failing, please fix it"])
def test_notes_that_are_not_receipts(body: str) -> None:
    assert parse_receipt(body) is None and skip_reason(body) == "not a receipt"


def test_flow_summary_note_is_not_a_receipt() -> None:
    assert parse_receipt(note("flow_summary")) is None


def test_non_string_body_is_none() -> None:
    assert parse_receipt(None) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("body, reason", [
    ("<!-- turnike:receipt v1 · decision X1234 -->\nsomething else entirely\n", "no outcome"),
    ("<!-- turnike:receipt v2 · decision X1234 -->\n", "receipt version v2"),
    ("<!-- turnike:receipt v1 · decision SUMMARY -->\n**Turnike summary**\n", "summary"),
    ("<!-- turnike:receipt v1 · decision Q1 -->\n$`\\textsf{\\textbf{\\ ALLOW\\ }}`$ x\n", "no stage"),
    ("<!-- turnike:receipt v1 · decision E1 -->\n$`\\textsf{\\textbf{\\ APPROVED\\ }}`$ x\n"
     "<!-- turnike-receipt stage=entry pipeline=1 -->", "outcome APPROVED at stage entry"),
])
def test_unknown_shapes_are_skipped_with_a_reason(body: str, reason: str) -> None:
    assert parse_receipt(body) is None
    assert skip_reason(body) == reason


def test_truncated_or_mangled_receipts_never_raise() -> None:
    for path in sorted(FIXTURES.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        for cut in range(0, len(text), 41):
            for body in (text[:cut], text[cut:], text[:cut] + "\n```text\n" + text[cut:]):
                result = parse_receipt(body)
                assert result is None or isinstance(result, Receipt)


def test_stage_falls_back_to_the_ticket_header_without_the_closing_marker() -> None:
    body = note("exit_escalate_two_rules").replace("<!-- turnike-receipt stage=exit pipeline=2961137142 -->", "")
    r = parse_receipt(body)
    assert r is not None and r.stage == "exit" and r.pipeline is None


def test_unique_receipts_keeps_the_first_post() -> None:
    first = placed("entry_escalate_allow_min", at="2026-10-18T22:23:48Z", nid=1)
    again = replace(first, created_at="2026-10-18T22:28:30Z", note_id=2)
    other_mr = replace(first, mr_iid=7, note_id=3)
    kept, dropped = unique_receipts([again, other_mr, first])
    assert dropped == 1 and kept == (first, other_mr)


def _loop() -> list[Receipt]:
    return [placed("exit_escalate_two_rules", at="2026-10-19T00:21:50Z", nid=1),
            placed("approve_approved", at="2026-10-19T00:22:38Z", nid=2),
            placed("verify_allow_after_approval", at="2026-10-19T00:25:28Z", nid=3)]


def test_link_marks_the_approved_hold_and_the_verify_after_it() -> None:
    receipts = _loop()
    hold, approval, verify = link_approvals(receipts)
    assert (hold.approved_by, hold.approval_id, hold.verify_id, hold.verify_outcome) == (
        "reviewer1", "A7142", "V2904", "ALLOW")
    assert (approval.verify_id, approval.verify_outcome) == ("V2904", "ALLOW")
    assert verify == receipts[2]
    assert receipts[0].approved_by is None  # the input is not changed


def test_link_never_crosses_a_merge_request() -> None:
    hold, approval, verify = _loop()
    linked = link_approvals([hold, replace(approval, mr_iid=99), replace(verify, mr_iid=99)])
    assert linked[0].approved_by is None


def test_link_falls_back_to_the_named_receipt_without_a_pipeline() -> None:
    hold, approval, _ = _loop()
    linked = link_approvals([replace(hold, pipeline=None), replace(approval, pipeline=None)])
    assert linked[0].approval_id == "A7142" and linked[0].verify_outcome is None


def test_a_refused_approval_does_not_mark_the_hold() -> None:
    hold, approval, _ = _loop()
    refused = replace(approval, outcome="NOT APPROVED", refusal="role")
    assert link_approvals([hold, refused])[0].approved_by is None


def test_the_last_verify_naming_the_approval_wins() -> None:
    hold, approval, verify = _loop()
    later = replace(verify, decision_id="V9999", outcome="ESCALATE", created_at="2026-10-19T01:00:00Z", note_id=9)
    assert link_approvals([hold, approval, verify, later])[0].verify_outcome == "ESCALATE"


def test_approval_completes_a_truncated_rule_list() -> None:
    hold = placed("exit_escalate_more_rules", mr=12, at="2026-10-18T16:19:49Z", nid=1)
    approval = replace(placed("approve_approved", mr=12, at="2026-10-18T16:30:00Z", nid=2), pipeline=hold.pipeline,
                       approves="X2742", rules=(*hold.rules, "evidence_escalate"))
    linked = link_approvals([hold, approval])[0]
    assert linked.rules == (*hold.rules, "evidence_escalate") and linked.rules_more == 0


def test_an_exit_approval_never_marks_an_entry_hold_but_an_entry_approval_does() -> None:
    entry = placed("entry_escalate_allow_min", nid=1)
    exit_approval = replace(placed("approve_approved", nid=2), pipeline=entry.pipeline)  # approves X…, same pipeline
    assert link_approvals([entry, exit_approval])[0].approved_by is None
    entry_approval = replace(exit_approval, approves=entry.decision_id)  # turnike-approve-entry names the E receipt
    assert link_approvals([entry, entry_approval])[0].approved_by == exit_approval.approver


@pytest.mark.parametrize("pipeline", ["²", "9" * 5000])  # isdigit but not int(); past int()'s digit limit
def test_a_forged_pipeline_number_does_not_crash(pipeline: str) -> None:
    body = note("exit_escalate_two_rules").replace("pipeline=2961137142", f"pipeline={pipeline}")
    r = parse_receipt(body)
    assert r is not None and r.stage == "exit" and r.pipeline is None  # the ticket header still names the stage


def test_hostile_notes_parse_in_linear_time() -> None:
    head = "<!-- turnike:receipt v1 · decision X1 -->\n"
    bodies = [head + "$`" + "\\textbf{\\ " * 5000 + "\n",
              head + "```text\n  instruction_trust  " + "█" * 10 + "  0.5" + " " * 60000 + "\n```\n",
              head + "```text\n" + "x\n" * 30000 + "```\n",
              head + "**Rules that fired**\n" + "- `a\n" * 20000]
    started = time.perf_counter()
    for body in bodies:
        parse_receipt(body)
    assert time.perf_counter() - started < 1.0


def test_oversized_and_default_notes_are_counted_not_read() -> None:
    big = note("exit_escalate_two_rules") + "x" * 70000
    assert parse_receipt(big) is None and skip_reason(big) == "too long"
    default = "## Turnike Receipt — 🟡 ESCALATE\n\n**Stage:** `exit`\n\n<!-- turnike-receipt stage=exit pipeline=12 -->\n"
    assert parse_receipt(default) is None and skip_reason(default) == "default note (not read)"


def test_a_forged_approval_from_another_account_links_nothing() -> None:
    hold, approval, verify = (replace(r, posted_by="ci-bot") for r in _loop())
    forged = replace(approval, posted_by="mallory", approver="mallory")
    linked = link_approvals([hold, forged, verify])
    assert linked[0].approved_by is None and linked[1].verify_id is None
    assert link_approvals([hold, approval, verify])[0].approved_by == "reviewer1"


def test_the_hold_carries_what_verify_held_on() -> None:
    hold = placed("exit_escalate_two_rules", mr=1, at="2026-10-19T00:59:00Z", nid=1)
    approval = replace(placed("approve_approved", mr=1, at="2026-10-19T01:00:00Z", nid=2), decision_id="A2592",
                       approves="X2592", pipeline=hold.pipeline)
    verify = placed("verify_escalate_after_approval", mr=1, at="2026-10-19T01:04:00Z", nid=3)
    linked = link_approvals([replace(hold, decision_id="X2592"), approval, verify])[0]
    assert (linked.verify_outcome, linked.verify_rules) == ("ESCALATE", ("verify_test_job_failed",))
