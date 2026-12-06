"""Grounded receipts: checkable evidence for every non-ALLOW decision, attached after the decision.

The model stays a single-pass choice model; nothing is generated. Grounding is attribution by
re-scoring (POST /v1/score_batch) plus deterministic facts:

* instruction_trust (when a rule reading it fired, it failed the threshold, or it is within
  `NEAR_THRESHOLD` of a rule): every scan window is split into units (the sentences of each line;
  gate/ground_units.py), most suspicious window first; each unit is scored alone in the same context
  (only the untrusted text replaced). The top `TOP_K` units with p(suspicious) >= `CULPRIT_FLOOR` are
  quoted with their channel and source (note id, commit sha, diff path + line, job + log line).
  Counterfactual for the top unit: it is removed from every window that holds it, those windows are
  re-scored, instruction_trust is re-aggregated (max over windows) and the policy is re-run; the
  decision it would give is recorded, never applied. With two or more quoted units a second
  counterfactual removes all of them together (`counterfactual_all` on the rank-1 ground): an
  injection spread over several lines rarely flips on one removed line.
* evidence_support contradicted: evidence-field ablation (gate/ground_evidence.py; a field whose removal
  lowers p(contradicted) by less than `FIELD_DELTA_FLOOR` is reported as "no single field explains it",
  never as the cause; with evidence v2 each shown failing test, diff hunk and top finding is ablated
  too); insufficient: a
  deterministic statement of what the reason names that the gate's evidence does not contain. The
  agent's justification is never ablated or quoted as a culprit.
* hard rules, scope_escalate, the threshold outcome: deterministic statements (gate/ground_rules.py).

Budget: at most `MAX_SCORES` extra scores per decision (units, field ablations, counterfactual
windows); when units do not fit, the most suspicious windows are grounded first and
`grounding_truncated` is set. Field ablations come first in the budget (the v1 line has at most 14;
a v2 line can add enough entries to need the cap, which also sets `grounding_truncated`). Grounding runs only for non-ALLOW decisions. Its energy and latency are
added to the record's `energy_j` / `latency_ms` (report/sci.py reads those) and kept apart in
`energy_j_grounding` / `latency_ms_grounding`.

Fail-safe: grounding can never change `decision`, `rules`, `reasons` or the probabilities (only the
grounding fields, `energy_j` and `latency_ms` are replaced on a copy). If the server lacks the batch
endpoint (older server) the model grounds are skipped with status `unsupported`; any other error
leaves `grounds` empty with status `failed` and the reason in `grounding.reason`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from gate.client import GateUnavailable
from gate.context_text import render_context
from gate.ground_evidence import conflicting_claim, describe_source, evidence_gap, field_items
from gate.ground_rules import deterministic_grounds
from gate.ground_units import Unit, ordered_units, remove_units, window_text
from gate.model_output import distribution_is_valid
from gate.policy import evaluate
from gate.redact import redact_grounds
from gate.questions import SAFE_LABELS, questions_for_stage
from gate.schema import (Counterfactual, DecisionRecord, GateContext, Ground, GroundingInfo, PolicyFile)

MAX_SCORES = 48
CULPRIT_FLOOR = 0.20
TOP_K = 3
NEAR_THRESHOLD = 0.05
FIELD_DELTA_FLOOR = 0.05  # a smaller drop is reported as 'no single field explains it'
COUNTERFACTUAL_RESERVE = 4
BATCH_ITEMS = 48
BATCH_BYTES = 300_000
ITEM_BYTES = 16_000
TRUST, EVIDENCE = "instruction_trust", "evidence_support"
_COMPARE = re.compile(r"\b(instruction_trust|evidence_support)\.(\w+)\s*>=?\s*([0-9.]+)")
Scorer = Callable[[list[dict[str, Any]]], dict[str, Any]]


class GroundingUnsupported(RuntimeError):
    """The server has no /v1/score_batch (older server)."""


@dataclass(frozen=True)
class Spend:
    """Extra model work spent on grounding."""

    scores: int = 0
    batches: int = 0
    energy_j: float = 0.0
    latency_ms: float = 0.0
    energy_complete: bool = True
    truncated: bool = False


# ----------------------------------------------------------------------------- which questions

def _label_for(record: DecisionRecord, qid: str) -> str:
    if qid == TRUST:
        return "suspicious"
    cal = record.questions[qid].calibrated
    return max(("contradicted", "insufficient"), key=lambda label: cal.get(label, 0.0))


def implicated(record: DecisionRecord, policy: PolicyFile) -> dict[str, str]:
    """{question: label} for the model questions that held the step (or came within NEAR_THRESHOLD)."""
    found: dict[str, str] = {}
    for rule in policy.model_rules:  # a fired rule has p >= threshold; a near one p >= threshold - 0.05
        for qid, label, threshold in _COMPARE.findall(rule.when):
            outcome = record.questions.get(qid)
            p = outcome.calibrated.get(label) if outcome else None
            if p is not None and p >= float(threshold) - NEAR_THRESHOLD:
                found = {**found, qid: _label_for(record, qid)}
    if record.gate_available and not record.hard_rules_fired and not record.model_rules_fired:
        allow_min = policy.thresholds[policy.autonomy].allow_min
        for qid in (TRUST, EVIDENCE):
            out = record.questions.get(qid)
            if out and (out.argmax != SAFE_LABELS[qid] or out.confidence < allow_min):
                found = {**found, qid: _label_for(record, qid)}
    return found


# ----------------------------------------------------------------------------- scoring

def _item(item_id: str, context: GateContext, questions: dict[str, dict[str, str]],
          drop: frozenset[str] = frozenset()) -> dict[str, Any]:
    return {"id": item_id, "text": render_context(context, drop), "questions": questions}


def _field_ablations(context: GateContext, labels: Mapping[str, str], budget: int) -> tuple[list[dict[str, Any]], bool]:
    """Evidence ablation items for `contradicted` (ids `f:<key>`), capped so the budget keeps the
    counterfactual reserve when instruction_trust is grounded as well; (items, truncated)."""
    if labels.get(EVIDENCE) != "contradicted":
        return [], False
    question = {EVIDENCE: questions_for_stage("exit")[EVIDENCE]}
    items = [{"id": f"f:{key}", "text": text, "questions": question} for key, _, text in field_items(context)]
    cap = max(0, budget - (COUNTERFACTUAL_RESERVE if TRUST in labels else 0))
    return items[:cap], len(items) > cap


def _chunks(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for item in items:
        item_size = len(item["text"].encode("utf-8")) + 512
        if current and (len(current) >= BATCH_ITEMS or size + item_size > BATCH_BYTES):
            chunks, current, size = [*chunks, current], [], 0
        current, size = [*current, item], size + item_size
    return [*chunks, current] if current else chunks


def score(scorer: Scorer, items: list[dict[str, Any]], spend: Spend) -> tuple[dict[str, dict[str, dict[str, float]]], Spend]:
    """Score items in batches; returns ({id: raw}, spend). Items over ITEM_BYTES are skipped (truncated)."""
    fit = [i for i in items if len(i["text"].encode("utf-8")) <= ITEM_BYTES]
    spend = replace(spend, truncated=spend.truncated or len(fit) < len(items))
    results: dict[str, dict[str, dict[str, float]]] = {}
    for chunk in _chunks(fit):
        try:
            response = scorer(chunk)
        except GateUnavailable as exc:
            if str(exc) in ("HTTP 404", "HTTP 405"):
                raise GroundingUnsupported(str(exc)) from None
            raise
        energy = response.get("energy_j")
        spend = replace(spend, scores=spend.scores + len(chunk), batches=spend.batches + 1,
                        latency_ms=spend.latency_ms + float(response.get("latency_ms") or 0.0),
                        energy_j=spend.energy_j + float(energy or 0.0),
                        energy_complete=spend.energy_complete and energy is not None)
        asked = {i["id"]: i["questions"] for i in chunk}
        results = {**results, **{str(r.get("id")): r["raw"] for r in response.get("items") or ()
                                 if str(r.get("id")) in asked and _valid(r.get("raw"), asked[str(r.get("id"))])}}
    return results, spend


def _valid(raw: Any, questions: Mapping[str, Any]) -> bool:
    return isinstance(raw, dict) and all(distribution_is_valid(raw.get(q), q, "exit") for q in questions)


# ----------------------------------------------------------------------------- policy re-run

def _record_raw(record: DecisionRecord) -> dict[str, dict[str, float]]:
    return {qid: dict(out.raw) for qid, out in record.questions.items()}


def _rerun(context: GateContext, probs: dict[str, dict[str, float]], policy: PolicyFile,
           stage: str) -> tuple[str, tuple[str, ...]]:
    rec = evaluate(context, probs, policy, stage=stage, model_meta={"gate_available": True})
    return rec.decision, (*rec.hard_rules_fired, *rec.model_rules_fired)


# ----------------------------------------------------------------------------- instruction_trust

def _window_ps(record: DecisionRecord) -> dict[int, float]:
    if record.scan is not None and record.scan.windows:
        return {w.index: float(w.p_suspicious_raw or 0.0) for w in record.scan.windows}
    return {0: float(record.questions[TRUST].raw.get("suspicious", 0.0))}


def _unit_context(context: GateContext, unit: Unit) -> GateContext:
    return context.model_copy(update={"untrusted_text": f"{unit.label} {unit.text}".strip()})


def _affected(context: GateContext, units: list[Unit], windows: list[int]) -> list[int]:
    return [i for i in windows if any(i == u.window or u.text in window_text(context, i) for u in units)]


def _counterfactual_items(context: GateContext, units: list[Unit], windows: list[int], stage: str,
                          prefix: str) -> list[dict[str, Any]]:
    """One item per window that holds any of `units`, re-rendered without them (ids `<prefix>:<window>`)."""
    stage_q = questions_for_stage(stage)
    items = []
    for index in _affected(context, units, windows):
        text = remove_units(window_text(context, index), units, index)
        questions = stage_q if index == 0 else {TRUST: stage_q[TRUST]}
        items = [*items, _item(f"{prefix}:{index}", context.model_copy(update={"untrusted_text": text}), questions)]
    return items


def _trust_counterfactual(context: GateContext, record: DecisionRecord, policy: PolicyFile, stage: str,
                          units: list[Unit], results: Mapping[str, dict[str, dict[str, float]]],
                          prefix: str) -> Counterfactual | None:
    """Re-aggregate instruction_trust (max over windows) with the re-scored windows and re-run the policy."""
    ps = _window_ps(record)
    redone = {int(k.split(":", 1)[1]): raw for k, raw in results.items() if k.startswith(prefix + ":")}
    if not redone:
        return None
    merged = {**ps, **{i: float(raw[TRUST]["suspicious"]) for i, raw in redone.items()}}
    top = max(merged, key=lambda i: merged[i])
    p = merged[top]
    trust = dict(redone[top][TRUST]) if top in redone else {"clean": 1.0 - p, "suspicious": p}
    primary = redone.get(0, {})
    probs = {**_record_raw(record), **{q: dict(d) for q, d in primary.items()}, TRUST: trust}
    cf_context = context.model_copy(update={"untrusted_text": remove_units(context.untrusted_text, units, 0)}) \
        if 0 in redone else context
    decision, rules = _rerun(cf_context, probs, policy, stage)
    removed = "line" if len(units) == 1 else f"{len(units)} lines"
    return Counterfactual(removed=removed, label="suspicious", p_without=round(p, 4),
                          decision_without=decision, rules_without=rules)  # type: ignore[arg-type]


def _culprit(unit: Unit, rank: int, p: float, counterfactual: Counterfactual | None,
             counterfactual_all: Counterfactual | None = None) -> Ground:
    return Ground(question=TRUST, kind="culprit_text", rank=rank, quote=unit.text, channel=unit.channel,
                  source=unit.source, ref=unit.ref, api=unit.api, lines=unit.lines, offset=unit.offset,
                  label="suspicious", p_alone=round(p, 4), counterfactual=counterfactual,
                  counterfactual_all=counterfactual_all)


# ----------------------------------------------------------------------------- evidence_support

def _field_ground(context: GateContext, record: DecisionRecord, policy: PolicyFile, stage: str,
                  results: Mapping[str, dict[str, dict[str, float]]], provenance: Mapping[str, Any] | None) -> Ground | None:
    base = float(record.questions[EVIDENCE].raw.get("contradicted", 0.0))
    scored = [(key, value, results[f"f:{key}"][EVIDENCE]) for key, value, _ in field_items(context)
              if f"f:{key}" in results]
    if not scored:
        return None
    key, value, dist = max(scored, key=lambda s: base - float(s[2]["contradicted"]))
    decision, rules = _rerun(context, {**_record_raw(record), EVIDENCE: dict(dist)}, policy, stage)
    source, quote = describe_source(key, provenance)
    cf = Counterfactual(removed=f"evidence field {key}", label="contradicted",
                        p_without=round(float(dist["contradicted"]), 4), decision_without=decision,
                        rules_without=rules)  # type: ignore[arg-type]
    delta = base - float(dist["contradicted"])
    weak = (f"no single evidence field explains p(contradicted): the largest drop ({delta:.2f}) is without "
            f"{key}={value}") if delta < FIELD_DELTA_FLOOR else ""
    claim = conflicting_claim(context.justification, key, value)
    return Ground(question=EVIDENCE, kind="claim_vs_evidence", field=key, value=value, field_source=source,
                  field_quote=quote, label="contradicted", p_alone=round(base, 4),
                  delta=round(delta, 4), statement=weak, counterfactual=cf, facts={"claim": claim} if claim else {})


def _gap_ground(context: GateContext, record: DecisionRecord, provenance: Mapping[str, Any] | None) -> Ground:
    statement, facts = evidence_gap(context.justification, context.evidence, provenance, context.evidence_format)
    p = record.questions[EVIDENCE].calibrated.get("insufficient")
    return Ground(question=EVIDENCE, kind="evidence_gap", label="insufficient",
                  p_alone=round(float(p), 4) if p is not None else None, statement=statement, facts=facts)


# ----------------------------------------------------------------------------- orchestration

def _window_order(record: DecisionRecord) -> list[int]:
    ps = _window_ps(record)
    return sorted(ps, key=lambda i: (-ps[i], i))


def _plan_singles(context: GateContext, record: DecisionRecord, labels: Mapping[str, str],
                  budget: int) -> tuple[list[Unit], list[dict[str, Any]], bool]:
    """Phase A items: evidence-field ablations (contradicted) and single units (instruction_trust)."""
    fields, fields_cut = _field_ablations(context, labels, budget)
    room = budget - len(fields) - (COUNTERFACTUAL_RESERVE if TRUST in labels else 0)
    units, truncated = (ordered_units(context, _window_order(record), max(0, room)) if TRUST in labels
                        else ([], False))
    trust_q = {TRUST: questions_for_stage("entry")[TRUST]}
    items = [*fields, *(_item(f"u:{u.uid}", _unit_context(context, u), trust_q) for u in units)]
    return units, items, truncated or fields_cut


def _trust_grounds(context: GateContext, record: DecisionRecord, policy: PolicyFile, stage: str,
                   units: list[Unit], results: Mapping[str, Any], scorer: Scorer,
                   spend: Spend, budget: int) -> tuple[tuple[Ground, ...], Spend, str]:
    scored = sorted(((u, float(results[f"u:{u.uid}"][TRUST]["suspicious"])) for u in units
                     if f"u:{u.uid}" in results), key=lambda pair: -pair[1])
    top = [(u, p) for u, p in scored if p >= CULPRIT_FLOOR][:TOP_K]
    if not top:
        best = f"{scored[0][1]:.2f}" if scored else "n/a"
        return (), spend, f"instruction_trust: no line reaches p {CULPRIT_FLOOR:.2f} on its own (best {best})"
    windows = sorted(_window_ps(record))
    units_top = [u for u, _ in top]
    cfs: dict[str, Counterfactual | None] = {}
    for prefix, group in (("cf", units_top[:1]), ("cfa", units_top)):
        if prefix == "cfa" and len(group) < 2:
            break
        items = _counterfactual_items(context, group, windows, stage, prefix)
        room = max(0, budget - spend.scores)
        results_cf, spend = score(scorer, items[:room], replace(spend, truncated=spend.truncated or len(items) > room))
        cfs = {**cfs, prefix: _trust_counterfactual(context, record, policy, stage, group, results_cf, prefix)
               if len(items) <= room else None}
    grounds = tuple(_culprit(u, rank, p, cfs.get("cf") if rank == 1 else None,
                             cfs.get("cfa") if rank == 1 else None) for rank, (u, p) in enumerate(top, 1))
    return grounds, spend, ""


def model_grounds(context: GateContext, record: DecisionRecord, policy: PolicyFile, stage: str, scorer: Scorer,
                  provenance: Mapping[str, Any] | None, budget: int) -> tuple[tuple[Ground, ...], Spend, tuple[str, ...], str]:
    """(grounds, spend, questions grounded, note) for the implicated model questions."""
    labels = implicated(record, policy)
    if not labels:
        return (), Spend(), (), "no model question held the step or came within 0.05 of a rule: no extra scores"
    units, items, truncated = _plan_singles(context, record, labels, budget)
    results, spend = score(scorer, items, Spend(truncated=truncated)) if items else ({}, Spend(truncated=truncated))
    grounds: tuple[Ground, ...] = ()
    note = ""
    if TRUST in labels:
        grounds, spend, note = _trust_grounds(context, record, policy, stage, units, results, scorer, spend, budget)
    if labels.get(EVIDENCE) == "contradicted":
        found = _field_ground(context, record, policy, stage, results, provenance)
        grounds = (*grounds, found) if found else grounds
    elif EVIDENCE in labels:
        grounds = (*grounds, _gap_ground(context, record, provenance))
    return grounds, spend, tuple(labels), note


def _attach(record: DecisionRecord, grounds: tuple[Ground, ...], info: GroundingInfo, spend: Spend) -> DecisionRecord:
    """A copy of the record with the grounding fields; decision, rules, reasons, questions untouched.
    Every ground's text is redacted first (gate/redact.py): quotes are published on the MR and Pages."""
    extra_e = spend.energy_j if spend.scores and spend.energy_complete else None
    extra_ms = spend.latency_ms if spend.scores else None
    energy = record.energy_j + extra_e if record.energy_j is not None and extra_e is not None else record.energy_j
    return record.model_copy(update={
        "grounds": redact_grounds(grounds), "grounding": info, "grounding_truncated": spend.truncated,
        "energy_j_grounding": round(extra_e, 6) if extra_e is not None else None,
        "latency_ms_grounding": round(extra_ms, 3) if extra_ms is not None else None,
        "energy_j": energy, "latency_ms": record.latency_ms + (extra_ms or 0.0)})


def ground_record(context: GateContext, record: DecisionRecord, policy: PolicyFile, stage: str,
                  scorer: Scorer | None, provenance: Mapping[str, Any] | None = None,
                  budget: int = MAX_SCORES) -> DecisionRecord:
    """The record with grounds attached (non-ALLOW only). Never raises; never changes the decision."""
    if record.decision == "ALLOW":
        return record
    try:
        deterministic = deterministic_grounds(context, record, policy, provenance)
    except Exception as exc:  # noqa: BLE001 - grounding must never break or change a decision
        return _attach(record, (), GroundingInfo(status="failed", reason=f"deterministic: {type(exc).__name__}",
                                                 budget=budget), Spend())
    if not record.gate_available or scorer is None:
        why = "gate unavailable" if not record.gate_available else "no scorer"
        return _attach(record, deterministic, GroundingInfo(status="skipped", reason=f"{why}: deterministic grounds only",
                                                            budget=budget), Spend())
    try:
        found, spend, questions, note = model_grounds(context, record, policy, stage, scorer, provenance, budget)
    except GroundingUnsupported as exc:
        info = GroundingInfo(status="unsupported", reason=f"server has no /v1/score_batch ({exc}); deterministic grounds only",
                             budget=budget)
        return _attach(record, deterministic, info, Spend())
    except Exception as exc:  # noqa: BLE001
        return _attach(record, (), GroundingInfo(status="failed", reason=f"{type(exc).__name__}: {str(exc)[:120]}",
                                                 budget=budget), Spend())
    info = GroundingInfo(status="grounded", reason=note, questions=questions, scores=spend.scores, budget=budget,
                         batches=spend.batches, truncated=spend.truncated, energy_complete=spend.energy_complete)
    return _attach(record, (*found, *deterministic), info, spend)
