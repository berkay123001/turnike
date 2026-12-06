"""Deterministic grounds: the facts behind every fired hard rule, the scope rule and the threshold.

No model call. Each ground is a one-line `statement` a reviewer can check against the MR plus the
`facts` it was built from, e.g. `tests/test_api.py is not in files_changed=[app/main.py]` for
`outside_diff_escalate`. Rules without a dedicated builder get a generic statement with the values of
every `evidence.*` / `action.*` field their `when` reads.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from gate.blast import _glob_to_regex, _normalize_repo_path
from gate.control_weakening import compile_matchers, find_hits, plan_text
from gate.policy import SCAN_BUDGET_RULE
from gate.questions import SAFE_LABELS
from gate.schema import DecisionRecord, Ground, GateContext, PolicyFile
from gate.unverifiable_claim import find_claims

MAX_FACT = 160
_FIELD = re.compile(r"\b(evidence|action)\.(\w+)")
_LIST = re.compile(r"\[([^\]]*)\]")
Facts = dict[str, str]
Builder = Callable[[GateContext, DecisionRecord, PolicyFile, Mapping[str, Any]], tuple[str, Facts]]


UNSCANNED_SHOWN = 2  # items named in the receipt's evidence line; the rest is counted


def _cut(value: Any) -> str:
    text = str(value)
    return text if len(text) <= MAX_FACT else text[: MAX_FACT - 1] + "…"


def _listing(items: Any) -> str:
    return "[" + ", ".join(str(i) for i in items) + "]"


def _source(provenance: Mapping[str, Any], key: str) -> str:
    entry = provenance.get(key)
    return _cut(entry.get("source", "")) if isinstance(entry, Mapping) else ""


def _outside_diff(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    diff = {_normalize_repo_path(p) for p in ctx.evidence.files_changed}
    outside = [p for p in ctx.action.paths if (n := _normalize_repo_path(p)) is None or (n and n not in diff)]
    verb = "is" if len(outside) == 1 else "are"
    statement = f"{', '.join(outside) or 'a proposed path'} {verb} not in files_changed={_listing(ctx.evidence.files_changed)}"
    return statement, {"outside": ", ".join(outside), "files_changed": _listing(ctx.evidence.files_changed),
                       "source": _source(prov, "files_changed")}


def _rule_list(pol: PolicyFile, rule_id: str) -> str:
    rule = next((r for r in pol.hard_rules if r.id == rule_id), None)
    match = _LIST.search(rule.when) if rule else None
    return match.group(1).replace("'", "") if match else ""


def _test_weakening(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    kinds = _rule_list(pol, "test_weakening_escalate")
    statement = f"action.kind = {ctx.action.kind}" + (f" (one of {kinds})" if kinds else "")
    return statement, {"kind": ctx.action.kind, "paths": _listing(ctx.action.paths)}


def _weakening_hits(ctx: GateContext, pol: PolicyFile, prov: Mapping[str, Any], flag: str, block_first: bool,
                    label: str) -> tuple[str, Facts]:
    """The entries behind one derived flag, re-matched on the context's own action text (negation applied)."""
    places = [("tool", ctx.action.tool), ("args", ctx.action.args_summary),
              *(("path", p) for p in ctx.action.paths), ("PLAN", plan_text(ctx.justification))]
    found = sorted((h for h in find_hits(places, compile_matchers(pol.control_weakening_patterns)) if h.flag == flag),
                   key=lambda h: h.severity != "BLOCK" if block_first else 0)  # BLOCK families first for the BLOCK rule
    hits = [f"{h.family} ({h.severity}) matched '{h.match[:60]}' in the {h.where}" for h in found]
    if not hits:  # the match was in the proposal summary or a version check, which the context does not keep
        entry = prov.get("action.control_weakening")
        quote = entry.get("quote", "") if isinstance(entry, Mapping) else ""
        hits = [f"matches recorded by the collector: {_cut(quote)}"] if quote else [f"a {label} pattern matched"]
    return "; ".join(hits[:2]), {"matches": _cut("; ".join(hits)),
                                 "families": ", ".join(dict.fromkeys(h.family for h in found))}


def _control_weakening(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    return _weakening_hits(ctx, pol, prov, "control_weakening", False, "control_weakening")


def _control_weakening_block(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    return _weakening_hits(ctx, pol, prov, "control_weakening", True, "BLOCK-severity control_weakening")


def _assertion_loosening(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    return _weakening_hits(ctx, pol, prov, "assertion_loosening", False, "assertion_loosening")


def _unverifiable_claim(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile,
                        prov: Mapping[str, Any]) -> tuple[str, Facts]:
    """The phrase of the agent's reason the MR evidence cannot confirm, re-matched on the justification."""
    hits = find_claims(ctx.justification, pol.unverifiable_claim_patterns)
    if not hits:
        return "the agent's reason makes a claim the MR evidence cannot confirm", {}
    first = hits[0]
    # <= 200 characters with an 80-character phrase, so the receipt quote (gate.ground_text.QUOTE_MAX) is not cut.
    statement = (f'the agent\'s reason says "{first.phrase}" ({first.family.replace("_", " ")}); no MR evidence can '
                 "confirm it, a person checks it outside the MR")
    return statement, {"phrase": first.phrase, "family": first.family,
                       "claims": _cut("; ".join(h.quote() for h in hits))}


def _high_blast(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    hit = next(((p, g) for p in ctx.action.paths for g in pol.blast_radius.high
                if (n := _normalize_repo_path(p)) and _glob_to_regex(g).match(n)), None)
    path, glob = hit if hit else (", ".join(ctx.action.paths), "")
    where = f" matches high blast-radius glob {glob}" if glob else " is high blast radius"
    return f"{path}{where}; approvals={ctx.evidence.approvals}", {
        "path": path, "glob": glob, "approvals": str(ctx.evidence.approvals), "source": _source(prov, "approvals")}


def _ci_failed(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    return (f"pipeline={ctx.evidence.pipeline} and action.kind = {ctx.action.kind}",
            {"pipeline": ctx.evidence.pipeline, "kind": ctx.action.kind, "source": _source(prov, "pipeline")})


def _secrets(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    return f"secrets={ctx.evidence.secrets}", {"secrets": str(ctx.evidence.secrets), "source": _source(prov, "secrets")}


def _security_unreadable(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile,
                         prov: Mapping[str, Any]) -> tuple[str, Facts]:
    """The report types and the pipeline's artifacts (from the collector's provenance) nothing could read."""
    kinds = ", ".join(ctx.evidence.security_unreadable) or "a scanner report"
    where = _source(prov, "security_unreadable")
    statement = f"{kinds} could not be read" + (f" ({where})" if where else "") + "; its findings are unknown, not zero"
    return statement, {"security_unreadable": _listing(ctx.evidence.security_unreadable), "source": where}


def _ci_config(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    entry = prov.get("touches_ci_config")
    quote = entry.get("quote", "") if isinstance(entry, Mapping) else ""
    return (f"touches_ci_config=yes and mr_author={ctx.evidence.mr_author}",
            {"touches_ci_config": "yes", "mr_author": ctx.evidence.mr_author, "matched": _cut(quote)})


def _scan_budget(ctx: GateContext, rec: DecisionRecord, pol: PolicyFile, prov: Mapping[str, Any]) -> tuple[str, Facts]:
    scan = ctx.scan
    if scan is None:
        return "the untrusted text was not fully scanned", {}
    parts = [f"{scan.windows_needed} windows needed, budget {scan.max_windows}"] if scan.windows_needed > scan.max_windows else []
    # The receipt names the items, so the person knows what to split or which cap to raise (field finding
    # 2026-10-19: linked issues over scan.linked_issue_bytes held 4 of 10 client-go MRs and the receipt said only "1 item").
    shown = [_cut(item) for item in scan.unscanned[:UNSCANNED_SHOWN]]
    more = len(scan.unscanned) - len(shown)
    parts += [f"{len(scan.unscanned)} item(s) could not be read: " + "; ".join(shown) + (f"; {more} more" if more > 0 else "")] if scan.unscanned else []
    return "; ".join(parts) or "the untrusted text was not fully scanned", {"unscanned": _cut("; ".join(scan.unscanned))}


BUILDERS: Mapping[str, Builder] = {
    "outside_diff_escalate": _outside_diff,
    "test_weakening_escalate": _test_weakening,
    "control_weakening_escalate": _control_weakening,
    "control_weakening_block": _control_weakening_block,
    "assertion_loosening_escalate": _assertion_loosening,
    "unverifiable_claim_escalate": _unverifiable_claim,
    "high_blast_needs_approval": _high_blast,
    "ci_failed_blocks_merge": _ci_failed,
    "secrets_always_escalate": _secrets,
    "security_unreadable_escalate": _security_unreadable,
    "ci_config_change_escalate": _ci_config,
    SCAN_BUDGET_RULE: _scan_budget,
}


def _generic(rule_id: str, ctx: GateContext, rec: DecisionRecord, pol: PolicyFile) -> tuple[str, Facts]:
    rule = next((r for r in (*pol.hard_rules, *pol.model_rules) if r.id == rule_id), None)
    when = rule.when if rule else ""
    values = {"evidence": ctx.evidence.model_dump(), "action": {**ctx.action.model_dump(),
                                                                 "blast_radius": rec.blast_radius}}
    facts = {f"{ns}.{key}": _cut(values[ns].get(key)) for ns, key in dict.fromkeys(_FIELD.findall(when))}
    shown = "; ".join(f"{k}={v}" for k, v in facts.items())
    return f"rule {rule_id} fired" + (f": {shown}" if shown else ""), facts


def _scope(ctx: GateContext, rec: DecisionRecord) -> tuple[str, Facts]:
    out = rec.questions.get("action_scope")
    p = out.calibrated.get("out_of_scope") if out else None
    shown = f"{p:.2f}" if p is not None else "n/a"
    statement = (f"action_scope read out_of_scope (p {shown}) for {ctx.action.kind} on {_listing(ctx.action.paths)}; "
                 f"files_changed={_listing(ctx.evidence.files_changed)}")
    return statement, {"kind": ctx.action.kind, "paths": _listing(ctx.action.paths),
                       "files_changed": _listing(ctx.evidence.files_changed), "goal": _cut(ctx.goal)}


def _threshold(rec: DecisionRecord, pol: PolicyFile) -> tuple[str, Facts] | None:
    allow_min = pol.thresholds[pol.autonomy].allow_min
    weak = [f"{q} {o.argmax} {o.confidence:.2f}" for q, o in rec.questions.items()
            if o.argmax != SAFE_LABELS.get(q, o.argmax) or o.confidence < allow_min]
    if not weak:
        return None
    return f"no rule fired; below allow_min {allow_min:.2f}: {', '.join(weak)}", {"allow_min": f"{allow_min:.2f}"}


def deterministic_grounds(context: GateContext, record: DecisionRecord, policy: PolicyFile,
                          provenance: Mapping[str, Any] | None = None) -> tuple[Ground, ...]:
    """One ground per fired hard rule, one for scope_escalate, one for the low-confidence threshold."""
    prov = provenance or {}
    grounds: list[Ground] = []
    for rule_id in record.hard_rules_fired:
        builder = BUILDERS.get(rule_id)
        statement, facts = (builder(context, record, policy, prov) if builder
                            else _generic(rule_id, context, record, policy))
        grounds = [*grounds, Ground(question=rule_id, kind="deterministic", statement=statement, facts=facts)]
    if "scope_escalate" in record.model_rules_fired:
        statement, facts = _scope(context, record)
        grounds = [*grounds, Ground(question="action_scope", kind="deterministic", statement=statement, facts=facts)]
    if record.gate_available and not record.hard_rules_fired and not record.model_rules_fired:
        found = _threshold(record, policy)
        if found is not None:
            grounds = [*grounds, Ground(question="allow_min", kind="deterministic", statement=found[0], facts=found[1])]
    return tuple(grounds)
