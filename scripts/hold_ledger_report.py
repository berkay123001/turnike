"""The hold ledger's Markdown report: per-rule hold and approval counts from parsed receipts (pure, no API).

scripts/hold_ledger.py reads the receipts and calls `render_report`; tests call it on a synthetic ledger.
A hold (ESCALATE) counts once under every rule the receipt shows; a hold no rule made counts under its
outcome (allow_min, escalate_default, gate_unavailable). Only an exit hold has an approve step
(`turnike-approve`), so the approved share is out of exit holds. The suggestions are a reading aid for a
person: the report never proposes a value and the script never edits the policy. Every value taken from a
note goes into a code span, so note text cannot render as a link, an image or a sentence of the report.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from gate.receipt_parse import GATE_UNAVAILABLE, HOLD, Receipt, hold_keys

GATE_STAGES = ("entry", "exit", "verify")
MIN_HOLDS = 3  # a rule needs this many exit holds before its approved share is read at all
REVIEW_SHARE = 0.5  # approved share at or above which a rule is listed for review
NO_RULE_TEXT: Mapping[str, str] = {
    "allow_min": "below the autonomy threshold",
    "escalate_default": "the autonomy level holds every step",
    "gate_unavailable": "the gate failed closed",
    "no_rule": "no rule shown and no known outcome",
}


@dataclass(frozen=True)
class RuleRow:
    """Holds counted under one rule (or no-rule outcome), and what people did with the exit holds."""

    key: str
    entry: int
    exit: int
    verify: int
    approved: int
    approved_verify_allow: int
    approved_verify_held: int  # verify held or stopped the approved step on a rule (not a fail-closed hold)
    approved_no_verify: int  # no verify receipt, or verify failed closed: no verdict on the step
    approved_alone: int = 0  # approved holds where this was the only rule: a person approves a hold, not a rule
    verify_rules: tuple[str, ...] = ()  # the rules verify held the approved steps on

    @property
    def holds(self) -> int:
        return self.entry + self.exit + self.verify

    @property
    def share(self) -> float | None:
        return self.approved / self.exit if self.exit else None


def cell(text: object) -> str:
    """Note text for a table: one line, no pipe or backtick to break the table or the code span."""
    return " ".join(str(text).replace("|", "/").replace("`", "'").split())


def code(text: object) -> str:
    """Note text as a code span: shown as typed, never rendered (no link, image or emphasis)."""
    return f"`{cell(text)}`"


def pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)} %" if whole else "-"


def _verdict(r: Receipt) -> str:
    """What verify said about an approved step: allow, held (on a rule) or none (no receipt, or failed closed)."""
    if r.verify_outcome == "ALLOW":
        return "allow"
    if r.verify_outcome in (HOLD, "BLOCK") and r.verify_rules != (GATE_UNAVAILABLE,):
        return "held"
    return "none"


def _row(key: str, holds: Sequence[Receipt]) -> RuleRow:
    stages = Counter(r.stage for r in holds)
    approved = [r for r in holds if r.stage == "exit" and r.approval_id]
    verdicts = Counter(_verdict(r) for r in approved)
    rules = sorted({rule for r in approved if _verdict(r) == "held" for rule in r.verify_rules})
    return RuleRow(key=key, entry=stages["entry"], exit=stages["exit"], verify=stages["verify"],
                   approved=len(approved), approved_verify_allow=verdicts["allow"],
                   approved_verify_held=verdicts["held"], approved_no_verify=verdicts["none"],
                   approved_alone=sum(hold_keys(r) == (key,) for r in approved), verify_rules=tuple(rules))


def rule_rows(receipts: Iterable[Receipt], outcome: str = HOLD) -> tuple[RuleRow, ...]:
    """One row per rule or no-rule outcome of the gate decisions with `outcome`, most holds first."""
    held = [r for r in receipts if r.stage in GATE_STAGES and r.outcome == outcome]
    keys = sorted({key for r in held for key in hold_keys(r)})
    rows = (_row(key, [r for r in held if key in hold_keys(r)]) for key in keys)
    return tuple(sorted(rows, key=lambda row: (-row.holds, row.key)))


def review_candidates(rows: Iterable[RuleRow]) -> tuple[RuleRow, ...]:
    """Rules a person approved at least REVIEW_SHARE of the time over at least MIN_HOLDS exit holds."""
    return tuple(r for r in rows if r.exit >= MIN_HOLDS and (r.share or 0.0) >= REVIEW_SHARE)


def _key(key: str) -> str:
    note = NO_RULE_TEXT.get(key)
    return f"{code(key)} ({note})" if note else code(key)


def _header(meta: Mapping[str, Any], receipts: Sequence[Receipt]) -> list[str]:
    since = f" Receipts since {cell(meta['since'])}." if meta.get("since") else ""
    lines = ["# Turnike hold ledger", "",
             f"Run {cell(meta.get('run_date', '-'))} · `scripts/hold_ledger.py` · read-only: it reads MR notes and "
             f"never posts, approves or edits `turnike-policy.yml`.{since}",
             "", "| project | merge requests read | receipts kept |", "|---|---|---|"]
    lines += [f"| {code(p.get('label'))} ({code(p.get('ref'))}) | {p.get('mrs', 0)} | "
              f"{sum(r.project == p.get('ref') for r in receipts)} |" for p in meta.get("projects") or []]
    skipped = meta.get("skipped") or {}
    detail = ", ".join(f"{cell(k)} {v}" for k, v in sorted(skipped.items())) or "none"
    lines += ["", f"Repeated posts of the same receipt dropped: {meta.get('duplicates', 0)}. "
              f"Notes with a receipt marker left out: {detail}."]
    lines += [f"Not read: {cell(e)}." for e in meta.get("errors") or []]
    lines += [f"Incomplete: {cell(e)}." for e in meta.get("incomplete") or []]
    posters = Counter(r.posted_by for r in receipts)
    lines.append("Receipts posted by: " + (", ".join(f"{code(a)} {n}" for a, n in sorted(posters.items())) or "nobody")
                 + (f" (only {', '.join(code(a) for a in meta['authors'])} counted)." if meta.get("authors") else "."))
    if len(posters) > 1 and not meta.get("authors"):
        lines.append("More than one account posted receipts. Anyone who can comment can post a receipt marker: run "
                     "again with `--author` set to the account CI posts receipts with.")
    return [*lines, ""]


def _stages(receipts: Sequence[Receipt]) -> list[str]:
    counts = Counter((r.stage, r.outcome) for r in receipts)
    lines = ["## Decisions by stage", "", "| stage | ALLOW | ESCALATE (hold) | BLOCK |", "|---|---|---|---|"]
    lines += [f"| {s} | {counts[(s, 'ALLOW')]} | {counts[(s, 'ESCALATE')]} | {counts[(s, 'BLOCK')]} |" for s in GATE_STAGES]
    linked = sum(1 for r in receipts if r.stage == "exit" and r.approval_id)
    approved = counts[("approve", "APPROVED")]
    unlinked = (f" {approved - linked} are not linked to a hold here: the hold is outside the window, was posted by "
                "another account or did not parse, or another approval already names it." if approved > linked else "")
    lines += ["", f"Approve jobs: {approved} APPROVED, {counts[('approve', 'NOT APPROVED')]} NOT APPROVED. "
              f"{linked} exit holds are linked to the APPROVED receipt that names them.{unlinked}", ""]
    return lines


def _holds_by_stage(receipts: Sequence[Receipt]) -> list[str]:
    holds = [r for r in receipts if r.is_hold]
    exit_holds = [r for r in holds if r.stage == "exit"]
    approved = [r for r in exit_holds if r.approval_id]
    allowed = sum(_verdict(r) == "allow" for r in approved)
    entry_holds = [r for r in holds if r.stage == "entry"]
    entry_approved = [r for r in entry_holds if r.approval_id]
    return ["## Entry holds and exit holds", "",
            "| stage | holds | approved by a person | approved, then verify ALLOW |", "|---|---|---|---|",
            f"| entry | {len(entry_holds)} | {len(entry_approved)} ({pct(len(entry_approved), len(entry_holds))}) | - |",
            f"| exit | {len(exit_holds)} | {len(approved)} ({pct(len(approved), len(exit_holds))}) | {allowed} of {len(approved)} |",
            f"| verify | {sum(r.stage == 'verify' for r in holds)} | no approve step | - |", "",
            "An entry hold is approved with turnike-approve-entry on the MR pipeline (since 2026-10-19; its APPROVED "
            "receipt names the E receipt). An entry hold a person answered by rewording the MR or mentioning the flow "
            "again leaves no receipt, so the ledger cannot count those.", ""]


def _rule_table(rows: Sequence[RuleRow]) -> list[str]:
    lines = ["## Holds by rule", "",
             "A hold counts once under every rule its receipt shows; a hold no rule made counts under its outcome. "
             "\"Approved\" is out of the exit holds, the only holds with an approve step. \"No verify verdict\": no "
             "verify receipt names the approval, or verify failed closed.", "",
             "| rule or outcome | holds | entry | exit | verify | exit holds approved | approved → verify ALLOW "
             "| approved → verify held | approved, no verify verdict |", "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {_key(r.key)} | {r.holds} | {r.entry} | {r.exit} | {r.verify} | "
              f"{r.approved} of {r.exit} ({pct(r.approved, r.exit)}) | {r.approved_verify_allow} | "
              f"{r.approved_verify_held} | {r.approved_no_verify} |" for r in rows]
    return [*lines, ""] if rows else [*lines[:2], "No holds.", ""]


def _blocks(receipts: Sequence[Receipt]) -> list[str]:
    rows = rule_rows(receipts, outcome="BLOCK")
    lines = ["## BLOCKs by rule", "",
             "A BLOCK counts under every rule its receipt shows, so an ESCALATE rule that fired next to a BLOCK rule "
             "is listed too. A BLOCK is final: there is nothing to approve.", "",
             "| rule or outcome | entry | exit | verify | total |", "|---|---|---|---|---|"]
    lines += [f"| {_key(r.key)} | {r.entry} | {r.exit} | {r.verify} | {r.holds} |" for r in rows]
    return [*lines, ""] if rows else [*lines[:2], "No BLOCKs.", ""]


def _lowest(r: Receipt) -> str:
    if not r.scores:
        return "no score on the receipt"
    name, score = min(r.scores.items(), key=lambda item: (item[1].p, item[0]))
    return f"{code(name)} {code(score.label)} {score.p:.2f}"


def _short(project: str, labels: Mapping[str, str]) -> str:
    """The project's last path segment, for row tables (the header table has the full path)."""
    return code(labels.get(project, project).rsplit("/", 1)[-1])


def _threshold(receipts: Sequence[Receipt], labels: Mapping[str, str]) -> list[str]:
    held = [r for r in receipts if r.is_hold and r.hold_reason == "allow_min"]
    if not held:
        return []
    lines = ["## Holds below the autonomy threshold (allow_min)", "",
             "No rule fired and the model was not confident enough. The lowest score each receipt shows (two decimals, "
             "as posted):", "",
             "| project | MR | receipt | stage | lowest score shown | approved |", "|---|---|---|---|---|---|"]
    lines += [f"| {_short(r.project, labels)} | !{r.mr_iid} | {code(r.decision_id)} | {r.stage} | {_lowest(r)} | "
              f"{'yes' if r.approval_id else 'no' if r.stage == 'exit' else 'no approve step'} |"
              for r in sorted(held, key=_order)]
    return [*lines, ""]


def _approvals(receipts: Sequence[Receipt], labels: Mapping[str, str]) -> list[str]:
    jobs = sorted((r for r in receipts if r.stage == "approve"), key=_order)
    if not jobs:
        return ["## Approvals", "", "No approve job posted a receipt.", ""]
    lines = ["## Approvals", "", "| project | MR | receipt | outcome | approves | rules that held it | by | verify after |",
             "|---|---|---|---|---|---|---|---|"]
    for r in jobs:
        verify = f"{code(r.verify_id)} {r.verify_outcome}" if r.verify_id else "none"
        outcome = r.outcome if r.outcome == "APPROVED" else f"{r.outcome}: {code(r.refusal or 'no reason shown')}"
        lines.append(f"| {_short(r.project, labels)} | !{r.mr_iid} | {code(r.decision_id)} | {outcome} | "
                     f"{code(r.approves or '-')} | {code(', '.join(r.rules) or '-')} | {code(r.approver or '-')} "
                     f"({code(r.approver_role or '-')}) | {verify} |")
    return [*lines, ""]


def _steps(n: int) -> str:
    return f"{n} step" if n == 1 else f"{n} steps"


def _alone(r: RuleRow) -> str:
    """A person approves a whole hold; say how many approvals can be put on this rule alone."""
    if r.approved_alone == r.approved:
        return "It was the only rule on every approved hold."
    if r.approved_alone == 0:
        return "It never held a step alone: every approval also covered other rules, so none of them singles it out."
    return (f"It was the only rule on {r.approved_alone} of the {r.approved} approved holds; on the rest it was approved "
            "together with other rules, so those approvals do not single it out.")


def _after(r: RuleRow) -> str:
    """What verify said about the approved steps; a verify hold is a hint to read, not a verdict on the rule."""
    on = f" (on {', '.join(code(x) for x in r.verify_rules)})" if r.verify_rules else ""
    seen = (f"After the approval verify passed {_steps(r.approved_verify_allow)}, held {_steps(r.approved_verify_held)}"
            f"{on} and gave no verdict on {_steps(r.approved_no_verify)}.")
    if r.approved_verify_held > r.approved_verify_allow:
        return seen + (" Verify held more of the approved steps than it passed: read why before taking these approvals "
                       "as evidence against the rule.")
    return seen


def candidate_sentence(r: RuleRow) -> str:
    return (f"- {code(r.key)}: a person approved {r.approved} of its {r.exit} exit holds ({pct(r.approved, r.exit)}). "
            f"{_alone(r)} {_after(r)} A candidate for a person to review: the rule may be holding steps that do not "
            "need a person.")


def _suggest(rows: Sequence[RuleRow], receipts: Sequence[Receipt]) -> list[str]:
    candidates = review_candidates(rows)
    lines = ["## What the numbers suggest", "",
             f"Rules a person approved at least {round(100 * REVIEW_SHARE)} % of the time over at least {MIN_HOLDS} "
             "exit holds:", ""]
    lines += [candidate_sentence(r) for r in candidates] or [
        f"- None: no rule reaches that share over {MIN_HOLDS} or more exit holds."]
    approvers = {r.approver for r in receipts if r.stage == "approve" and r.outcome == "APPROVED" and r.approver}
    held = sum(r.is_hold for r in receipts)
    approved = sum(r.stage == "exit" and bool(r.approval_id) for r in receipts)
    lines += ["", f"The sample is small: {held} holds, {approved} of them approved, by {len(approvers)} "
              f"{'person' if len(approvers) == 1 else 'people'}. One more approval moves a rule's share a lot. "
              "An approval says a person let one step through, not that the rule was wrong: a rule people approve "
              "often may still be the one that catches the rare step that matters.", "",
              "This is a proposal for a person to read, not a change. `hold_ledger.py` never edits "
              "`turnike-policy.yml`; any threshold or rule change goes through review like every other policy edit.", ""]
    return lines


def _order(r: Receipt) -> tuple[Any, ...]:
    return (r.project, r.mr_iid, r.created_at, r.note_id)


def render_report(receipts: Sequence[Receipt], meta: Mapping[str, Any]) -> str:
    """The Markdown report; deterministic for the same receipts and meta (the run date is the only date)."""
    labels = {str(p.get("ref")): str(p.get("label") or p.get("ref")) for p in meta.get("projects") or []}
    rows = rule_rows(receipts)
    parts = [*_header(meta, receipts), *_stages(receipts), *_holds_by_stage(receipts), *_rule_table(rows),
             *_blocks(receipts), *_threshold(receipts, labels), *_approvals(receipts, labels), *_suggest(rows, receipts)]
    return "\n".join(parts).rstrip() + "\n"
