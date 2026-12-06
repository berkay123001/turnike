"""Grounds as short sentences for the MR receipt and the Pages console ("Why (evidence)").

Pure, no I/O. `design_grounds(record)` returns one dict per ground in display order (culprit lines by
rank, the evidence field, the evidence gap, then the deterministic rule facts):

    {"kind", "question", "head", "quote", "counterfactual"}

`head` names the source (or rule), `quote` is the untrusted line / `field=value` / rule statement, and
`counterfactual` is the sentence "Without this line the gate would ALLOW." or "... would still ESCALATE
(p 0.62)", followed for a multi-line culprit by "Without all 3 quoted lines it would ALLOW." The strings are raw: renderers make them safe for their medium (gate/receipt_design.py puts
them in a fenced block; pages/index.html escapes them). These exact numbers go to the audit record's
Pages export (gate/export_design.py) and the design receipt rendered locally (not for posting).

`coarse_grounds(record)` is what every note posted on the MR shows, the default note and the design
receipt rendered for posting (security review 2026-10-15, M4): the same quote and source, but no
probabilities and a coarse counterfactual, "This line alone decides the outcome." (removing the line
alone makes the gate ALLOW), "Several lines together decide the outcome." (only removing all quoted
lines does) or "The quoted lines do not change the outcome on their own." (neither does), so an MR
author cannot use the note as a per-line oracle to tune an injection until it passes.

`cut()` shows format characters (Unicode Cf: bidi overrides, zero-width characters) visibly as
`⟨U+202E⟩` and marks a cut quote "… (truncated, N chars)" (N = length before the cut).
"""
from __future__ import annotations

import unicodedata
from typing import Any

from gate.schema import Counterfactual, DecisionRecord, Ground

QUOTE_MAX = 200
KIND_ORDER = {"culprit_text": 0, "claim_vs_evidence": 1, "evidence_gap": 2, "deterministic": 3}


ALONE = {"line": "This line alone decides the outcome.", "field": "This field alone decides the outcome."}
TOGETHER = {"line": "Several lines together decide the outcome.", "field": "Several fields together decide the outcome."}
NEITHER = {"line": "The quoted lines do not change the outcome on their own.",
           "field": "The quoted field does not change the outcome on its own."}


def visible_format_chars(text: str) -> str:
    """Every Unicode format character (category Cf) as a visible ⟨U+XXXX⟩ marker."""
    return "".join(f"⟨U+{ord(c):04X}⟩" if unicodedata.category(c) == "Cf" else c for c in text)


def cut(text: str, limit: int = QUOTE_MAX) -> str:
    """One line, format characters made visible, at most `limit` characters, marked when cut."""
    flat = " ".join(visible_format_chars(str(text or "")).split())
    if len(flat) <= limit:
        return flat
    suffix = f" (truncated, {len(flat)} chars)"
    return flat[: max(1, limit - len(suffix) - 1)] + "…" + suffix


def _p(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "n/a"


def counterfactual_sentence(ground: Ground, actual: str, removed: str) -> str:
    cf = ground.counterfactual
    if cf is None or cf.decision_without is None:
        return ""
    if cf.decision_without == "ALLOW":
        return f"Without this {removed} the gate would ALLOW."
    still = "still " if cf.decision_without == actual else ""
    rules = f"; rules {', '.join(cf.rules_without)}" if cf.rules_without else ""
    return f"Without this {removed} the gate would {still}{cf.decision_without} (p {_p(cf.p_without)}{rules})."


def all_lines_sentence(ground: Ground, actual: str) -> str:
    """'Without all 3 quoted lines it would ALLOW.' (empty without a group counterfactual)."""
    cf = ground.counterfactual_all
    if cf is None or cf.decision_without is None:
        return ""
    n = cf.removed.split(" ", 1)[0]
    if cf.decision_without == "ALLOW":
        return f"Without all {n} quoted lines it would ALLOW."
    still = "still " if cf.decision_without == actual else ""
    return f"Without all {n} quoted lines it would {still}{cf.decision_without} (p {_p(cf.p_without)})."


def _culprit(g: Ground, actual: str) -> dict[str, str]:
    where = f"{g.source}, line {g.lines}" if g.lines else g.source
    sentences = [s for s in (counterfactual_sentence(g, actual, "line"), all_lines_sentence(g, actual)) if s]
    return {"head": f"{where} · p(suspicious) {_p(g.p_alone)} on its own", "quote": cut(g.quote),
            "counterfactual": " ".join(sentences)}


CLAIM_VALUE_MAX = 90
GAP_QUOTE_MAX = 320  # a reason ground names the unsupported claim and what the evidence confirms


def field_quote(g: Ground, source: str) -> str:
    """`field=value (source)`, preceded by the reason's clause it contradicts when one stands out."""
    claim = g.facts.get("claim", "")
    if not claim:
        return cut(f"{g.field}={g.value}{source}")
    value = g.value if len(g.value) <= CLAIM_VALUE_MAX else g.value[: CLAIM_VALUE_MAX - 1] + "…"
    return cut(f"The reason says \"{claim}\"; the evidence has {g.field}={value}{source}", GAP_QUOTE_MAX)


def _field(g: Ground, actual: str) -> dict[str, str]:
    source = f" (source: {g.field_source})" if g.field_source else ""
    without = g.counterfactual.p_without if g.counterfactual else None
    if g.statement:  # the drop is too small to name the field as the cause
        return {"head": f"agent's reason ↔ evidence · p(contradicted) {_p(g.p_alone)}",
                "quote": cut(g.statement[:1].upper() + g.statement[1:] + source), "counterfactual": ""}
    return {"head": f"agent's reason ↔ evidence · p(contradicted) {_p(g.p_alone)}, {_p(without)} without this field",
            "quote": field_quote(g, source),
            "counterfactual": counterfactual_sentence(g, actual, "field")}


def _gap(g: Ground) -> dict[str, str]:
    return {"head": f"agent's reason vs evidence · p(insufficient) {_p(g.p_alone)}",
            "quote": cut(g.statement[:1].upper() + g.statement[1:], GAP_QUOTE_MAX), "counterfactual": ""}


def _rule(g: Ground) -> dict[str, str]:
    return {"head": f"rule {g.question}", "quote": cut(g.statement), "counterfactual": ""}


def design_ground(g: Ground, actual: str) -> dict[str, Any]:
    if g.kind == "culprit_text":
        body = _culprit(g, actual)
    elif g.kind == "claim_vs_evidence":
        body = _field(g, actual)
    elif g.kind == "evidence_gap":
        body = _gap(g)
    else:
        body = _rule(g)
    return {"kind": g.kind, "question": g.question, **body}


def design_grounds(record: DecisionRecord) -> list[dict[str, Any]]:
    ordered = sorted(record.grounds, key=lambda g: (KIND_ORDER.get(g.kind, 9), g.rank))
    return [design_ground(g, record.decision) for g in ordered]


# ----------------------------------------------------------------------------- MR note (coarse)

def coarse_counterfactual(ground: Ground, actual: str, removed: str) -> str:
    """The audit record's counterfactuals in one coarse sentence, with no numbers:

    * ALONE when removing this line (field) alone makes the gate ALLOW;
    * TOGETHER when only removing all quoted lines (`counterfactual_all`) makes it ALLOW;
    * NEITHER when a counterfactual was computed and neither removal makes it ALLOW (the rules hold);
    * '' when no counterfactual was computed.
    """
    computed = [cf for cf in (ground.counterfactual, ground.counterfactual_all)
                if cf is not None and cf.decision_without is not None]
    if not computed:
        return ""

    def flips(cf: Counterfactual | None) -> bool:
        return cf is not None and actual != "ALLOW" and cf.decision_without == "ALLOW"

    if flips(ground.counterfactual):
        return ALONE[removed]
    if flips(ground.counterfactual_all):
        return TOGETHER[removed]
    return NEITHER[removed]


def _coarse(g: Ground, actual: str) -> dict[str, str]:
    if g.kind == "culprit_text":
        where = f"{g.source}, line {g.lines}" if g.lines else g.source
        return {"head": where, "quote": cut(g.quote), "counterfactual": coarse_counterfactual(g, actual, "line")}
    if g.kind == "claim_vs_evidence":
        source = f" (source: {g.field_source})" if g.field_source else ""
        if g.statement:
            return {"head": "agent's reason ↔ evidence", "counterfactual": "",
                    "quote": cut(g.statement[:1].upper() + g.statement[1:] + source)}
        return {"head": "agent's reason ↔ evidence", "quote": field_quote(g, source),
                "counterfactual": coarse_counterfactual(g, actual, "field")}
    if g.kind == "evidence_gap":
        return {"head": "agent's reason vs evidence",
                "quote": cut(g.statement[:1].upper() + g.statement[1:], GAP_QUOTE_MAX), "counterfactual": ""}
    return _rule(g)


def coarse_grounds(record: DecisionRecord) -> list[dict[str, Any]]:
    """The MR note's grounds: same order, quotes and sources as design_grounds, no numbers."""
    ordered = sorted(record.grounds, key=lambda g: (KIND_ORDER.get(g.kind, 9), g.rank))
    return [{"kind": g.kind, "question": g.question, **_coarse(g, record.decision)} for g in ordered]
