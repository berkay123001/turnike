"""Receipt text for approvals: the headline and checklist of every approve-job outcome, and the approval
clause the verify receipt carries. Every outcome id has its own text here (tests/test_approval_receipt.py
checks it). Pure strings, no renderer imports: gate/verify_text.py and gate/approval_receipt.py use it.
Every value filled into a template is one cleaned line (`one_line`): the clause also reaches the verify
record's reasons and the flow's summary note, which have no Markdown guard of their own.
"""
from __future__ import annotations

from typing import Mapping

from gate.approval import APPROVE_JOBS, GATE_JOBS, ROLES, held_receipt_id, role_name
from gate.approval_schema import ApprovalCheck, ApprovalRecord, one_line

NEXT_APPROVED = ("If the flow is still waiting for this approval (approve.flow_wait_s), the executor applies exactly "
                 "this plan and turnike-verify checks its commit against it and names this approval. A flow that "
                 "already ended does not resume on its own.")
NEXT_APPROVED_ENTRY = ("Mention the flow again: its entry gate reads this approval and the agent starts on exactly "
                       "the text {approves} judged. If the flow is still waiting (approve.flow_wait_s), it goes on by "
                       "itself.")
BOUND = ("{approves} only: a new commit, another plan or a change to the target policy voids this approval, "
         "and the ESCALATE stands.")
BOUND_ENTRY = ("{approves} only: a new commit (a new pipeline and a new entry record) or a change to the target policy "
               "voids this approval, and the ESCALATE stands.")

# Outcomes of the approve job (ApprovalRecord.outcome): headline + checklist.
APPROVAL_TEXT: Mapping[str, Mapping[str, object]] = {
    "approved": {"headline": "Approved by @{user} ({role}) for {approves}. The gate alone held it.", "advice": ()},
    "nothing_to_approve": {"headline": "Not approved. {approves} is not held for a person.",
                           "advice": ("Nothing to do: only an ESCALATE waits for a person.",)},
    "block_is_final": {"headline": "Not approved. {approves} was stopped, and a BLOCK is final.",
                       "advice": ("Read the BLOCK receipt and fix the cause in your own commit.",)},
    "gate_unavailable": {"headline": "Not approved. The gate failed closed on {approves}, and an outage is never approved.",
                         "advice": ("Run {gate_job} again once the gate answers, then approve the new record.",)},
    "inputs_missing": {"headline": "Not approved. The job could not read the record it was asked to approve.",
                       "advice": ("Check that {gate_job} finished in this pipeline and kept its artifacts.",
                                  "Then run {approve_job} again.")},
    "approver_unknown": {"headline": "Not approved. GitLab did not say who ran the job.",
                         "advice": ("Run {approve_job} from the pipeline page, signed in as yourself.",)},
    "approver_bot": {"headline": "Not approved. A bot or service account cannot approve.",
                     "advice": ("A person with the required role runs {approve_job}.",)},
    "approver_level": {"headline": "Not approved. The person who ran the job lacks the role approvals need.",
                       "advice": ("Ask a maintainer to run {approve_job}.",
                                  "Protect the turnike-approval environment for maintainers (INTEGRATION.md).")},
}
REFUSED_FALLBACK: Mapping[str, object] = {"headline": "Not approved. The approval could not be recorded.",
                                          "advice": ("Read the {approve_job} job log.",)}

# What the trusted re-check found (ApprovalCheck.outcome), as one clause for the verify receipt.
CHECK_TEXT: Mapping[str, str] = {
    "approved": "approved by @{user} ({role}) at {time} · receipt {receipt} for {approves}",
    "skipped_no_job": "skipped: {approves} was held for a person and this pipeline has no {approve_job} job, "
                      "so nothing was approved",
    "skipped_not_run": "skipped: {approves} was held for a person and nobody ran {approve_job}, so nothing was approved",
    "skipped_job_failed": "skipped: the {approve_job} job for {approves} did not succeed (refused or not recorded), "
                          "so nothing was approved",
    "void_unreadable": "void: the {approve_job} record for {approves} could not be read ({reason})",
    "void_binding": "void: the approval does not bind to {approves} ({reason})",
    "void_approver": "void: the approval of {approves} does not hold ({reason})",
    "void_environment": "void: {approve_job} did not run as a deployment of the protected environment ({reason})",
}
CHECK_SHORT: Mapping[str, str] = {
    "approved": "@{user} ({role}) · {receipt} · {time}",
    "skipped_no_job": "skipped · no {approve_job} job for {approves}",
    "skipped_not_run": "skipped · nobody approved {approves}",
    "skipped_job_failed": "skipped · {approve_job} did not succeed",
    "void_unreadable": "void · approval record unreadable",
    "void_binding": "void · not bound to {approves}",
    "void_approver": "void · approver not eligible",
    "void_environment": "void · not a protected-environment deployment",
}
VERIFIED_AFTER_APPROVAL = "Post-execution verified. The change matches the plan @{user} approved for {approves}."


def role_label(level: int | None) -> str:
    """'Maintainer' for a known level, else the numeric form ('access level 35', 'access level not read')."""
    return ROLES[level] if level in ROLES else role_name(level)


def time_label(stamp: str) -> str:
    """'2026-10-17 12:04 UTC' from an ISO timestamp (the approve job writes UTC)."""
    return f"{stamp[:10]} {stamp[11:16]} UTC" if len(stamp) >= 16 else (stamp or "unknown time")


def _jobs(stage: str) -> dict[str, str]:
    return {"gate_job": GATE_JOBS.get(stage, GATE_JOBS["exit"]), "approve_job": APPROVE_JOBS.get(stage, APPROVE_JOBS["exit"])}


def approval_headline(rec: ApprovalRecord) -> str:
    """The receipt's first line (after the badge) for an approve-job outcome."""
    text = APPROVAL_TEXT.get(rec.outcome) or (REFUSED_FALLBACK if rec.status != "approved" else APPROVAL_TEXT["approved"])
    approves = rec.approves.receipt_id if rec.approves else str(held_receipt_id(rec.stage, rec.pipeline))
    return str(text["headline"]).format(user=rec.approver.username or "unknown",
                                        role=role_label(rec.approver.access_level), approves=approves, **_jobs(rec.stage))


def approval_advice(rec: ApprovalRecord) -> tuple[str, ...]:
    text = APPROVAL_TEXT.get(rec.outcome) or REFUSED_FALLBACK
    return tuple(str(item).format(**_jobs(rec.stage)) for item in text["advice"])  # type: ignore[union-attr]


def next_after_approval(rec: ApprovalRecord) -> str:
    """What happens next, per held stage."""
    approves = rec.approves.receipt_id if rec.approves else str(held_receipt_id(rec.stage, rec.pipeline))
    return NEXT_APPROVED_ENTRY.format(approves=approves) if rec.stage == "entry" else NEXT_APPROVED


def bound_to(rec: ApprovalRecord) -> str:
    approves = rec.approves.receipt_id if rec.approves else str(held_receipt_id(rec.stage, rec.pipeline))
    return (BOUND_ENTRY if rec.stage == "entry" else BOUND).format(approves=approves)


def _check_fields(check: ApprovalCheck) -> dict[str, str]:
    fields = {"user": check.approver or "unknown", "role": role_label(check.access_level),
              "time": time_label(check.approved_at), "receipt": check.receipt_id or "-",
              "approves": check.approves or f"the {check.stage} record", "reason": check.reason or "no detail",
              **_jobs(check.stage)}
    return {key: one_line(value, 200) for key, value in fields.items()}


def check_sentence(check: ApprovalCheck) -> str:
    """'approved by ...' / 'skipped: ...' / 'void: ...' as one clause (verify receipt, grounds, Pages audit)."""
    template = CHECK_TEXT.get(check.outcome) or f"{check.status}: {{reason}}"
    return template.format(**_check_fields(check))


def check_short(check: ApprovalCheck) -> str:
    """The verify ticket's `approve` line value."""
    template = CHECK_SHORT.get(check.outcome) or check.status
    return template.format(**_check_fields(check))


def verified_after_approval(check: ApprovalCheck) -> str:
    """The verify ALLOW headline when the plan was an ESCALATE a person approved."""
    return VERIFIED_AFTER_APPROVAL.format(**_check_fields(check))
