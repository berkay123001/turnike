"""The approval receipt: the MR note the manual turnike-approve job posts (gate/approve_cli.py).

It follows the design receipt's layout (gate/receipt_design.py): an HTML marker, a KaTeX badge and a bold
first sentence, a fenced ticket, then short sections. Dynamic text goes through the same guards (`_inline`
in the fence, `_text` outside it, then gate/note.py `guard_markdown`), so a forged username or reason
cannot close the fence, run a quick action or mention anyone. Wording: gate/approval_text.py.
"""
from __future__ import annotations

from gate.approval import approval_name, held_receipt_id, role_name
from gate.approval_schema import ApprovalRecord
from gate.approval_text import approval_advice, approval_headline, bound_to, next_after_approval
from gate.ci_receipt import MARKER
from gate.note import guard_markdown
from gate.receipt_design import WIDTH, ZWSP, _inline, _text

POLICY_FILE = "turnike-policy.yml"
BADGE = {
    "approved": r"$`\colorbox{#1F5FAD}{\textcolor{white}{\textsf{\textbf{\ APPROVED\ }}}}`$",
    "refused": r"$`\colorbox{#5E6470}{\textcolor{white}{\textsf{\textbf{\ NOT\ APPROVED\ }}}}`$",
}


def ticket(rec: ApprovalRecord) -> str:
    """The fenced block: what is approved, what it is bound to, who approved."""
    approves = rec.approves
    rule = "─" * WIDTH
    left = "TURNIKE · APPROVAL"
    right = _inline(f"No. {rec.receipt_id} · !{rec.mr_iid} · {rec.timestamp[11:16]}")
    lines = [left + " " * max(2, WIDTH - len(left) - len(right)) + right, rule]
    if approves is not None:
        rules = ", ".join(approves.rules) or "no rule (threshold)"
        lines += [_inline(f"approves {approves.receipt_id} · {approves.stage} {approves.decision}"),
                  _inline(f"rules    {rules}")]
        if approves.stage == "exit":
            lines.append(_inline(f"plan     sha256:{approves.proposal_sha256[:12]} · commit {approves.proposal_commit[:8]}"))
        lines.append(_inline(f"input    sha256:{approves.input_sha256[:12]} · policy sha256:{approves.policy_sha256[:12]}"))
    else:
        lines.append(_inline(f"approves {held_receipt_id(rec.stage, rec.pipeline)} · record not read"))
    who = rec.approver.username or "unknown"
    lines.append(_inline(f"by       @{ZWSP}{who} · {role_name(rec.approver.access_level)}"))
    if rec.status != "approved":
        lines.append(_inline(f"found    {rec.reason}"))
    word = "APPROVED" if rec.status == "approved" else "NOT APPROVED"
    job = "turnike-approve" if rec.stage == "exit" else "turnike-approve-entry"
    lines += [rule, _inline(f"{word} · {job} job {rec.job_id or '-'} · 0 credits")]
    return "\n".join(lines)


def render_approval_receipt(rec: ApprovalRecord, policy_file: str = POLICY_FILE) -> str:
    """The MR note of the turnike-approve job (guarded Markdown, ends with the CI receipt marker)."""
    head = _text(approval_headline(rec))
    first, _, rest = head.partition(". ")
    badge = BADGE["approved" if rec.status == "approved" else "refused"]
    lines = [f"<!-- turnike:receipt v1 · decision {_text(rec.receipt_id)} -->",
             f"{badge} &nbsp;**{first.rstrip('.')}.** {rest}".rstrip(), "", "```text", ticket(rec), "```", ""]
    if rec.status == "approved":
        lines += [f"**What happens next** {_text(next_after_approval(rec))}", "",
                  f"**Bound to** {_text(bound_to(rec))}"]
    else:
        lines += [f"**Why** {_text(rec.reason.rstrip('.'))}.", "", "**What you should do**",
                  *(f"- [ ] {_text(item)}" for item in approval_advice(rec))]
    env = f" · environment <code>{_text(rec.environment)}</code>" if rec.environment else ""
    lines += ["", f"<sub>Turnike approval record <code>{approval_name(rec.mr_iid, rec.pipeline, rec.stage)}</code>{env}"
                  f" · policy <code>{policy_file}</code></sub>"]
    body = guard_markdown("\n".join(lines))
    return f"{body.rstrip()}\n\n{MARKER.format(stage='approve', pipeline=rec.pipeline)}\n"
