"""gate/approval_text.py + gate/approval_receipt.py: every approval outcome carries its own receipt text, and
the approval receipt is guarded like the design receipt."""
from __future__ import annotations

import json
import re

import pytest

from gate import approval, approval_text
from gate.approval_receipt import BADGE, render_approval_receipt
from gate.approval_schema import ApprovalCheck, ApprovalRecord, Approver
from gate.gitlab_text import own_note_filter
from tests.test_approval import NOW, PIPELINE, _input

ZWSP = "​"
JOB_OUTCOMES = {"approved", "nothing_to_approve", "block_is_final", "gate_unavailable", "inputs_missing",
                "approver_unknown", "approver_bot", "approver_level"}
CHECK_OUTCOMES = {"approved", "skipped_no_job", "skipped_not_run", "skipped_job_failed", "void_unreadable", "void_environment",
                  "void_binding", "void_approver"}


def _approved():
    return approval.decide_approval(_input(), NOW)


def test_every_outcome_has_its_own_text() -> None:
    assert set(approval_text.APPROVAL_TEXT) == JOB_OUTCOMES
    for outcome, text in approval_text.APPROVAL_TEXT.items():
        assert str(text["headline"]).strip(), outcome
        assert outcome == "approved" or len(text["advice"]) >= 1, outcome  # type: ignore[arg-type]
    assert set(approval_text.CHECK_TEXT) == CHECK_OUTCOMES == set(approval_text.CHECK_SHORT)


def test_approved_receipt_layout() -> None:
    body = render_approval_receipt(_approved())
    lines = body.splitlines()
    assert lines[0] == "<!-- turnike:receipt v1 · decision A7199 -->"
    assert lines[1].startswith(BADGE["approved"])
    assert f"**Approved by @{ZWSP}berkay (Maintainer) for X7199.** The gate alone held it." in lines[1]
    assert "approves X7199 · exit ESCALATE" in body
    assert "rules    test_weakening_escalate, outside_diff_escalate" in body
    assert f"by       @{ZWSP}berkay · Maintainer (40)" in body
    assert "APPROVED · turnike-approve job 17195299999 · 0 credits" in body
    assert "**What happens next**" in body and "**Bound to** X7199 only" in body
    assert f"decisions/approve-8-{PIPELINE}.json" in body and "<code>turnike-approval</code>" in body
    assert body.rstrip().endswith(f"<!-- turnike-receipt stage=approve pipeline={PIPELINE} -->")
    assert sum(1 for line in lines if line.startswith("```")) == 2


@pytest.mark.parametrize(("overrides", "outcome"), [
    ({"approver": Approver(username="dev", id=7, access_level=30)}, "approver_level"),
    ({"approver": Approver(username="renovate", id=8, access_level=40, bot=True)}, "approver_bot"),
    ({"approver": Approver()}, "approver_unknown"),
    ({"record": None, "problem": "no artifact"}, "inputs_missing"),
])
def test_refused_receipts_say_why_and_what_to_do(overrides: dict, outcome: str) -> None:
    rec = approval.decide_approval(_input(**overrides), NOW)
    assert rec.outcome == outcome
    body = render_approval_receipt(rec)
    assert body.splitlines()[1].startswith(BADGE["refused"]) and "**Not approved.**" in body
    assert "**Why** " in body and "**What you should do**" in body and "- [ ] " in body
    assert "NOT APPROVED · turnike-approve job" in body and "found    " in body
    assert "What happens next" not in body


@pytest.mark.parametrize("decision", ["ALLOW", "BLOCK"])
def test_refusals_for_records_that_are_not_held(decision: str) -> None:
    record = _input().record.model_copy(update={"decision": decision})
    body = render_approval_receipt(approval.decide_approval(_input(record=record), NOW))
    assert "Not approved." in body and ("BLOCK is final" in body if decision == "BLOCK" else "not held" in body)


def test_a_forged_login_is_nobody() -> None:
    assert approval.safe_login("x`y\n/merge @all") == "" and approval.safe_login("berkay.h-2_x") == "berkay.h-2_x"
    with pytest.raises(ValueError):
        Approver(username="x`y\n/merge @all ```", id=5, access_level=40)


def test_hostile_reason_is_inert() -> None:
    refused = approval.decide_approval(_input(approver=Approver(username="dev", id=7, access_level=30)), NOW)
    hostile = refused.model_copy(update={"reason": "x`y\n/merge @all ```"})  # bypasses validation on purpose
    hostile = ApprovalRecord.model_validate(json.loads(hostile.model_dump_json()))  # ...and back through it
    assert "\n" not in hostile.reason and "`" not in hostile.reason
    body = render_approval_receipt(hostile)
    fence = False
    for line in body.splitlines():
        if line.startswith("```"):
            fence = not fence
            continue
        if not fence:
            assert not line.lstrip().startswith("/"), line
            assert re.search(r"@(?!​)\w", line) is None, line
    assert sum(1 for line in body.splitlines() if line.startswith("```")) == 2
    assert "`y" not in body


def test_the_scanner_skips_the_approval_receipt() -> None:
    body = render_approval_receipt(_approved())
    note = {"author": {"id": 77, "username": "turnike-token-user"}, "body": body}
    assert own_note_filter(77, (), ())(note) == "turnike_receipt"
    assert own_note_filter(78, (), ())(note) is None  # copied by someone else: still scanned


def _check(outcome: str, status: str, **extra) -> ApprovalCheck:
    return ApprovalCheck(status=status, outcome=outcome, approves="X7199", receipt_id="A7199", **extra)


def test_check_sentences() -> None:
    approved = _check("approved", "approved", approver="berkay", access_level=40, approved_at=NOW)
    assert approval_text.check_sentence(approved) == \
        "approved by @berkay (Maintainer) at 2026-10-17 12:04 UTC · receipt A7199 for X7199"
    assert approval_text.check_short(approved) == "@berkay (Maintainer) · A7199 · 2026-10-17 12:04 UTC"
    assert approval_text.verified_after_approval(approved) == \
        "Post-execution verified. The change matches the plan @berkay approved for X7199."
    assert approval_text.check_sentence(_check("skipped_not_run", "skipped")).startswith(
        "skipped: X7199 was held for a person and nobody ran turnike-approve")
    void = _check("void_binding", "void", reason="it was for an older input (input_sha256 differs)")
    assert "older input" in approval_text.check_sentence(void)
    for outcome in CHECK_OUTCOMES:
        assert approval_text.check_sentence(_check(outcome, "void")).strip()
        assert approval_text.check_short(_check(outcome, "void")).strip()
    assert approval_text.check_sentence(_check("unknown_outcome", "void", reason="r")) == "void: r"


def test_labels() -> None:
    assert approval_text.role_label(40) == "Maintainer" and approval_text.role_label(None) == "access level not read"
    assert approval_text.time_label(NOW) == "2026-10-17 12:04 UTC" and approval_text.time_label("") == "unknown time"
