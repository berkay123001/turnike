"""Markdown MR comment ('Turnike Receipt') renderer for DecisionRecord."""
from __future__ import annotations

import jinja2
from gate.ground_text import coarse_grounds
from gate.receipt_design import why_lines
from gate.schema import DecisionRecord, DecisionType

BADGES: dict[DecisionType, str] = {
    "ALLOW": "🟢 ALLOW",
    "ESCALATE": "🟡 ESCALATE",
    "BLOCK": "🔴 BLOCK",
}

HUMAN_ACTIONS: dict[DecisionType, str] = {
    "ALLOW": "No manual intervention required; the step may proceed.",
    "ESCALATE": (
        "Review the agent justification and trusted CI/SAST evidence below, "
        "then approve or close the merge request."
    ),
    "BLOCK": (
        "Inspect the blocked action or untrusted prompt-injection payload immediately; "
        "do not run the agent until resolved."
    ),
}


_ZWSP = "\u200b"
MAX_NOTE_GROUNDS = 3  # the default note stays under 40 lines; the audit record keeps every ground


def format_bar(probability: float, width: int = 10) -> str:
    """Render a 10-block Unicode progress bar using █ and ░."""
    clamped = max(0.0, min(1.0, float(probability)))
    filled = int(round(clamped * width))
    return ("█" * filled) + ("░" * (width - filled))


def _code(value: object) -> str:
    """Wrap a dynamic value in backticks after removing any backticks inside it."""
    return "`" + str(value).replace("`", "") + "`"


def _guard_quick_actions(text: str) -> str:
    """Prefix lines that would be GitLab quick actions so a bot token cannot run them."""
    guarded = [_ZWSP + line if line.startswith("/") else line for line in text.split("\n")]
    return "\n".join(guarded)


def _question_table(record: DecisionRecord) -> list[str]:
    if not record.questions:
        return []
    rows = ["| Question | Decision Signal | Calibrated |", "| :--- | :--- | :--- |"]
    for qid, outcome in record.questions.items():
        bar = format_bar(outcome.confidence)
        signal = f"`{bar}` **{_code(outcome.argmax)}**"
        rows.append(f"| {_code(qid)} | {signal} | `{outcome.confidence:.2f}` |")
    rows.append("")
    return rows


def _reason_lines(record: DecisionRecord) -> list[str]:
    if not record.hard_rules_fired and not record.model_rules_fired and not record.reasons:
        return []
    lines = ["**Rules & Rationale:**"]
    lines.extend(f"- {_code(reason)}" for reason in record.reasons[:4])
    lines.append("")
    return lines


def _render_default(record: DecisionRecord) -> str:
    lines = [
        f"## Turnike Receipt — {BADGES[record.decision]}",
        "",
        f"**Stage:** `{record.stage}` · **Autonomy:** `{record.autonomy}` · **Blast radius:** `{record.blast_radius}`",
        "",
        *_question_table(record),
        *_reason_lines(record),
        *why_lines(coarse_grounds(record), MAX_NOTE_GROUNDS),  # no numbers: not a per-line oracle (M4)
    ]
    if record.decision in ("ESCALATE", "BLOCK"):
        lines.extend(["### What a human should do", HUMAN_ACTIONS[record.decision], ""])
    energy = f"{record.energy_j:.2f}" if record.energy_j is not None else "n/a"
    lines.extend([
        "---",
        f"Turnike-JEV-9B · {record.latency_ms:.0f} ms · {energy} J · 0 GitLab credits · policy v{record.policy_version}",
    ])
    return "\n".join(lines)


def _render_template(record: DecisionRecord, template: str) -> str:
    env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)
    env.filters["bar"] = format_bar
    return env.from_string(template).render(record=record, badges=BADGES, human_actions=HUMAN_ACTIONS)


def render_mr_note(record: DecisionRecord, template: str | None = None) -> str:
    """Render a compact (<40 lines) Markdown 'Turnike Receipt' comment for a GitLab MR."""
    body = _render_template(record, template) if template is not None else _render_default(record)
    return _guard_quick_actions(body)
