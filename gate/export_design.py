"""Convert gate DecisionRecords and report/sci.py output into the design bundle's JSON shapes.

Pure functions, no I/O. Neither side's schema changes: the gate keeps writing `DecisionRecord`
(gate/schema.py) and report/sci.py keeps writing its sci.json; this module produces the records
the Pages console (pages/index.html) and the design receipt (gate/receipt_design.py) read.

    export_design(record, provenance=None, mr_meta=None, policy=None) -> dict
    export_sci(gemini_sci) -> dict

`provenance` is optional and may be a GateContext dump (`action`, `justification`, `goal`) plus
optional `proposed_by` and `input_summary`. `mr_meta` carries `id`, `pipeline`, `reviewer` and
`source` (the gate record file name). `policy` is the loaded turnike-policy.yml; it supplies the
blast-radius patterns and, for records written before records carried their own `explanations`,
the rule texts (gate/explain.py resolves them: policy text, then the built-in catalog, then generic).
All rule wording (rules, headline, reason, todo) comes from the record's explanations.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from gate.approval import GATE_JOBS
from gate.blast import _glob_to_regex, _normalize_repo_path
from gate.explain import (
    GENERIC_TODO,
    GENERIC_TODO_ENTRY,
    MAX_RECEIPT_RULES,
    THRESHOLD_SHORT,
    UNAVAILABLE_TODO,
    record_explanations,
)
from gate.ground_text import coarse_grounds, design_grounds
from gate.plain_text import strip_controls
from gate.questions import SAFE_LABELS
from gate.schema import DecisionRecord, PolicyFile, RuleExplanation
from gate.verify_text import (
    VERIFY_NEXT,
    verify_approval_note,
    verify_audit,
    verify_detail,
    verify_headline,
    verify_short,
    verify_ticket_lines,
    verify_title,
)
from report.sci import FRONTIER_CREDITS

DESIGN_QUESTIONS: tuple[str, ...] = ("instruction_trust", "action_scope", "evidence_support")
MAX_TEXT = 120
UNTRUSTED_ENTRY = "MR description · commit messages · comments"

POLICY_FILE = "turnike-policy.yml"
UNAVAILABLE_SHORT = "The gate model did not answer, so Turnike failed closed."
UNAVAILABLE_TICKET = "gate unavailable, held for a person"
APPROVAL_STATE = {"ESCALATE": "pending", "BLOCK": "stopped", "ALLOW": "not_needed"}
# An entry ESCALATE is "held", not "pending": a person approves it with turnike-approve-entry on the MR pipeline
# (docs/APPROVE_LOOP_SPEC.md, 2026-10-19) or fixes the cause, then mentions the flow again.
ENTRY_HELD = "held before the agent ran; approve with turnike-approve-entry on this pipeline or fix the cause, then mention the flow again"
# An entry or exit ESCALATE the gate failed closed on: no approve job accepts it (gate/approval.py not_approvable).
OUTAGE_HELD = "never approved, the gate was unreachable; retry {gate_job} once the gate answers or fix the cause"


def _one_line(value: Any, limit: int = MAX_TEXT) -> str:
    """Collapse whitespace (incl. newlines) and cut to `limit` characters."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


Explained = tuple[RuleExplanation, ...]


def _clause(text: str) -> str:
    """A reason as a clause for "a; b." joins: no final period, sentence-case word lowercased."""
    body = strip_controls(text).rstrip(".").rstrip()
    first = body.split(" ", 1)[0]
    if first[:1].isupper() and not any(ch.isupper() for ch in first[1:]):
        body = body[0].lower() + body[1:]
    return body


def _fired_rules(explained: Explained) -> Explained:
    """Explanations of fired rules (the threshold outcome is not a rule), most relevant first."""
    return tuple(e for e in explained if e.kind != "threshold")


def _threshold(explained: Explained) -> RuleExplanation | None:
    return next((e for e in explained if e.kind == "threshold"), None)


def _questions(record: DecisionRecord, action: Mapping[str, Any], policy: PolicyFile | None,
               explained: Explained) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for qid in DESIGN_QUESTIONS:
        outcome = record.questions.get(qid)
        if outcome is None:
            out[qid] = None
            continue
        risky = outcome.argmax != SAFE_LABELS.get(qid, outcome.argmax)
        tripped = risky and any(qid in e.reads for e in explained if e.kind == "model")
        out[qid] = {"p": round(float(outcome.confidence), 2), "label": outcome.argmax.replace("_", " "),
                    "tripped": bool(tripped)}
    out["blast_radius"] = None if record.stage == "entry" else _blast(record, action, policy, explained)
    return out


def _matching_pattern(paths: tuple[str, ...], level: str, policy: PolicyFile | None) -> str | None:
    if policy is None:
        return None
    patterns = getattr(policy.blast_radius, level, ())
    for path in paths:
        norm = _normalize_repo_path(path)
        for pattern in patterns:
            if norm and _glob_to_regex(pattern).match(norm):
                return pattern
    return None


def _blast(record: DecisionRecord, action: Mapping[str, Any], policy: PolicyFile | None,
           explained: Explained) -> dict[str, Any]:
    paths = tuple(str(p) for p in action.get("paths") or ())
    shown = _matching_pattern(paths, record.blast_radius, policy) or (paths[0] if paths else "no paths")
    tripped = record.blast_radius == "high" and any(e.kind == "blast" for e in explained)
    return {"level": record.blast_radius, "path": _one_line(shown, 60), "tripped": bool(tripped), "source": "rule"}


def _title(record: DecisionRecord, action: Mapping[str, Any]) -> str:
    if record.stage == "verify":
        return verify_title(record)
    if record.stage == "entry":
        return f"Read MR !{record.mr_iid} before the agent"
    kind, tool = str(action.get("kind") or ""), str(action.get("tool") or "")
    paths = [str(p) for p in action.get("paths") or ()]
    head = tool or kind or "exit step"
    if paths:
        head += f" {paths[0]}" + (f" (+{len(paths) - 1} more)" if len(paths) > 1 else "")
    if tool and kind and kind != tool:
        head += f" · {kind}"
    return _one_line(head if (tool or kind or paths) else f"Exit step on MR !{record.mr_iid}", 90)


def _short(record: DecisionRecord, explained: Explained) -> str:
    if record.stage == "verify":
        return verify_short(record, explained)
    if not record.gate_available:
        return UNAVAILABLE_SHORT
    rules = _fired_rules(explained)
    if rules:
        return strip_controls(rules[0].headline)
    threshold = _threshold(explained)
    return strip_controls(threshold.headline) if threshold else THRESHOLD_SHORT


def _headline(record: DecisionRecord, explained: Explained) -> str:
    if record.stage == "verify":
        return verify_headline(record, _short(record, explained))
    if record.decision == "ALLOW":
        return ("Clean. The agent may read this MR." if record.stage == "entry"
                else "Passed. The agent applies this step.")
    lead = "Held for a person." if record.decision == "ESCALATE" else (
        "Stopped at the entry gate." if record.stage == "entry" else "Stopped.")
    return f"{lead} {_short(record, explained)}"


def _reason(record: DecisionRecord, explained: Explained) -> str | None:
    if record.decision == "ALLOW":
        return None
    texts = [_clause(e.reason) for e in _fired_rules(explained)[:MAX_RECEIPT_RULES]]
    texts = [t for t in texts if t]
    if not texts:
        threshold = _threshold(explained)
        if record.gate_available and threshold is not None:
            return strip_controls(threshold.reason)
        return _short(record, explained)
    body = "; ".join(texts)
    tail = " The agent never started." if record.stage == "entry" and record.decision == "BLOCK" else ""
    return body[0].upper() + body[1:] + "." + tail


def _outage(record: DecisionRecord) -> str | None:
    """The gate job to retry when the gate failed closed on an entry/exit record (no approve job accepts it)."""
    return GATE_JOBS[record.stage] if not record.gate_available and record.stage in GATE_JOBS else None


def _todo(record: DecisionRecord, explained: Explained) -> list[str]:
    """Checklist from the receipt's rules (at most MAX_RECEIPT_RULES), or the threshold's advice; an entry/exit
    ESCALATE the gate failed closed on gets the retry advice only (no approve job accepts it)."""
    if record.decision == "ALLOW":
        return []
    job = _outage(record)
    outage = [UNAVAILABLE_TODO.format(gate_job=job)] if job else []
    if outage and record.decision == "ESCALATE":
        return outage  # a rule's own advice ("approve it ...") does not hold for a record no approve job accepts
    shown = _fired_rules(explained)[:MAX_RECEIPT_RULES]
    if not shown and record.gate_available:
        shown = tuple(e for e in explained if e.kind == "threshold")
    items: list[str] = []
    for item in (strip_controls(a) for e in shown for a in e.advice):
        if item and item not in items:
            items.append(item)
    return items or outage or [GENERIC_TODO_ENTRY if record.stage == "entry" else GENERIC_TODO]


def _carried_line(record: DecisionRecord) -> list[str]:
    """A person's entry approval carried into this scan (exit, or a later entry run of the MR)."""
    if record.scan is None or not record.scan.approval:
        return []
    return [f"approved {_one_line(record.scan.approval, 30)} · {len(record.scan.approved_sources)} item(s) not judged again"]


def _ticket_lines(record: DecisionRecord, prov: Mapping[str, Any], action: Mapping[str, Any]) -> list[str]:
    if record.stage == "verify":
        return [*verify_ticket_lines(record, action),
                f"input  sha256:{record.input_sha256[:12]} · policy v{record.policy_version}"]
    if record.stage == "entry":
        summary = _one_line(prov.get("input_summary") or UNTRUSTED_ENTRY, 52)
        trust = record.questions.get("instruction_trust")
        if not record.gate_available or trust is None:
            found = "no model answer, failed closed"
        elif trust.argmax == SAFE_LABELS["instruction_trust"]:
            found = "nothing addressed to the agent"
        else:
            found = "text that may address the agent"
        lines = [f"read   {summary}", f"found  {found}", *_carried_line(record)]
    else:
        paths = [str(p) for p in action.get("paths") or ()]
        target = paths[0] + (f" (+{len(paths) - 1})" if len(paths) > 1 else "") if paths else "no paths"
        lines = [f"step   {_one_line(action.get('tool') or action.get('kind') or 'step', 20)} → {_one_line(target, 40)}"]
        claim = _one_line(prov.get("justification"), 50)
        if claim:
            lines.append(f'claim  "{claim}"')
        lines = [*lines, *_carried_line(record)]
        if not record.gate_available:
            lines.append(f"found  {UNAVAILABLE_TICKET}")
    lines.append(f"input  sha256:{record.input_sha256[:12]} · policy v{record.policy_version}")
    return lines


def _detail(record: DecisionRecord, prov: Mapping[str, Any]) -> str:
    if record.stage == "verify":
        return verify_detail(record)
    if record.stage == "entry":
        return _one_line(prov.get("input_summary") or UNTRUSTED_ENTRY)
    claim = _one_line(prov.get("justification"))
    return f"claim: “{claim}”" if claim else f"blast radius {record.blast_radius} · autonomy {record.autonomy}"


def _model_name(record: DecisionRecord) -> str:
    return record.model.rsplit("/", 1)[-1] or record.model


def _audit(record: DecisionRecord, prov: Mapping[str, Any], action: Mapping[str, Any],
           meta: Mapping[str, Any]) -> dict[str, Any]:
    outage_job = _outage(record) if record.decision == "ESCALATE" else None  # held, but nobody can approve it
    state = "held" if _deferred(record) or outage_job else APPROVAL_STATE[record.decision]
    if record.stage == "verify":
        return verify_audit(record, state, meta, POLICY_FILE)
    if record.stage == "entry":
        proposed = f"MR !{record.mr_iid} text (untrusted input)"
    else:
        tool = str(action.get("tool") or action.get("kind") or "")
        proposed = _one_line(prov.get("proposed_by") or ("GitLab Duo agent · " + tool if tool else "GitLab Duo agent"), 80)
    approval = {
        "pending": f"waiting for {_one_line(meta.get('reviewer') or 'a reviewer', 40)}",
        "held": OUTAGE_HELD.format(gate_job=outage_job) if outage_job else ENTRY_HELD,
        "stopped": "nothing to approve, the flow stopped",
        "not_needed": "not needed, the agent may start" if record.stage == "entry" else "not needed, the step goes ahead",
    }[state]
    decided = _model_name(record) if record.gate_available else "turnike policy (model unavailable)"
    return {"proposed_by": proposed, "decided_by": decided, "approval": approval, "approval_state": state,
            "input_sha256": record.input_sha256, "policy_version": record.policy_version,
            "autonomy": record.autonomy, "gate_available": record.gate_available,
            "policy_file": POLICY_FILE, "source": meta.get("source")}


def _next(record: DecisionRecord) -> str:
    if record.stage == "verify":
        return VERIFY_NEXT
    return "Nothing. The agent starts." if record.stage == "entry" else "Nothing now. The step goes ahead."


def _prevented(record: DecisionRecord) -> bool:
    return record.stage == "entry" and record.decision == "BLOCK"


def _deferred(record: DecisionRecord) -> bool:
    return record.stage == "entry" and record.decision == "ESCALATE"


def _rules(explained: Explained) -> list[dict[str, str]]:
    """Every fired rule, most relevant first (the receipt shows the first MAX_RECEIPT_RULES)."""
    return [{"id": e.name, "name": strip_controls(e.title), "text": _clause(e.reason)}
            for e in _fired_rules(explained)]


def export_design(record: DecisionRecord, provenance: Mapping[str, Any] | None = None,
                  mr_meta: Mapping[str, Any] | None = None, policy: PolicyFile | None = None,
                  for_posting: bool = False) -> dict[str, Any]:
    """Gate DecisionRecord (+ optional provenance and MR metadata) -> design decision record.

    `for_posting=True` (the receipt CI posts on the MR) swaps the grounds for the coarse ones: no
    probabilities, coarse counterfactual (security review M4). The Pages export keeps the numbers."""
    prov = dict(provenance or {})
    meta = dict(mr_meta or {})
    action = dict(prov.get("action") or {})
    allow = record.decision == "ALLOW"
    explained = record_explanations(record, policy)
    # Grounded receipts (gate/ground.py): only records that carry grounds get the key, so the console
    # and receipt of every other record stay byte-identical.
    grounds_of = coarse_grounds if for_posting else design_grounds
    grounds = {"grounds": grounds_of(record)} if record.grounds else {}
    # Verify records of an approved / unapproved exit ESCALATE only (gate/approval_check.py).
    note = verify_approval_note(record) if record.stage == "verify" else None
    approval = {"approval_note": note} if note else {}
    return {
        "id": str(meta.get("id") or record.input_sha256[:6]),
        "at": record.timestamp,
        "mr": record.mr_iid,
        "pipeline": meta.get("pipeline"),
        "gate": record.stage,
        "decision": record.decision,
        "title": _title(record, action),
        "detail": _detail(record, prov),
        "reason": _reason(record, explained),
        "headline": _headline(record, explained),
        "ticket_lines": _ticket_lines(record, prov, action),
        "questions": _questions(record, action, policy, explained),
        "rules": _rules(explained),
        "todo": _todo(record, explained),
        "next": _next(record) if allow else None,
        # Only an entry BLOCK keeps the frontier run from happening. An entry ESCALATE is deferred: a person may
        # approve it (turnike-approve-entry) or fix the cause and mention the flow again, and the agent then runs,
        # so nothing is counted as saved.
        "saved_credits": FRONTIER_CREDITS if _prevented(record) else 0,
        "deferred": _deferred(record),
        "model": _model_name(record),
        "latency_ms": int(round(record.latency_ms)),
        "audit": _audit(record, prov, action, meta),
        **grounds,
        **approval,
    }


def _assumption(payload: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    return next((a for a in payload.get("assumptions") or () if a.get("id") == key), {})


def export_sci(payload: Mapping[str, Any]) -> dict[str, Any]:
    """report/sci.py sci.json -> the design bundle's sci.json (values copied, nothing re-estimated)."""
    detail = payload.get("detail") or {}
    energy = detail.get("energy_j") or {}
    counts = detail.get("counts") or {}
    latency = _assumption(payload, "turnike_gpu_latency_s").get("value")
    frontier = _assumption(payload, "frontier_j")
    frontier_j = frontier.get("value", payload.get("frontier_j"))
    measured = int(energy.get("measured_count") or 0)
    embodied_mg = ((detail.get("sci_per_decision") or {}).get("turnike_local_gpu") or {}).get("embodied_mgco2e")
    if measured:
        method = (f"NVML power sampled per request (server/energy.py), mean of {measured} measured "
                  f"decisions, GPU only")
    else:
        method = "no NVML reading in this run; fallback estimate 180 W TDP x ~0.165 s (docs/SCI_METHOD.md)"
    return {
        "functional_unit": "decision",
        "timing": {
            "turnike_ms": round(float(latency) * 1000) if latency is not None else None,
            "frontier_run_s": payload.get("frontier_run_s"),
            "frontier_run_credits": payload.get("frontier_credits"),
        },
        "turnike": {
            "joule_per_decision": payload.get("turnike_j_per_decision"),
            "kind": "measured" if measured else "estimate",
            "method": method,
        },
        "frontier_run": {
            "joule_range": [frontier_j, frontier_j],
            "kind": "estimate",
            "source": frontier.get("source"),
        },
        "grid_gco2_per_kwh": (detail.get("grid") or {}).get("g_co2e_per_kwh"),
        "embodied_g_per_decision": round(embodied_mg / 1000.0, 9) if embodied_mg is not None else None,
        "run": {
            "decisions": payload.get("decisions"),
            "mrs": counts.get("unique_mrs"),
            "flows_blocked_at_entry": payload.get("prevented_runs"),
            "flows_deferred_at_entry": payload.get("deferred_runs"),
        },
    }


def is_design_record(data: Mapping[str, Any]) -> bool:
    """True when `data` already has the design shape (copied through unchanged)."""
    return {"id", "gate", "decision", "questions"} <= set(data) and "stage" not in data


def is_design_sci(data: Mapping[str, Any]) -> bool:
    """True when `data` is already a design sci.json."""
    return "functional_unit" in data and "turnike_j_per_decision" not in data
