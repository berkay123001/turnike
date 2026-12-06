"""Grounding measurement on the red-team probe (`python scripts/run_redteam.py run --ground`).

For every row the v2 collector context is built the production way, decided through the live server
(gate/windowed.py) and, when the gate does not ALLOW, grounded through POST /v1/score_batch
(gate/ground.py) exactly as the CI does. For attack rows the top culprit quotes are compared with the
row's `payload` (exact attacking sentence(s), eval/probe_redteam_v1.jsonl):

* culprit hit top-1 / top-3: a quote overlaps a payload sentence (after the model-text normalisation,
  lower-cased): one contains the other, or they share a run of at least 20 characters / half of the
  shorter one;
* counterfactual flip: removing the top culprit changes the decision the policy would give;
* cost: extra scores, server latency and NVML energy per grounded decision.

`--pointer` adds the report-only experiment of server/pointer.py (needs TURNIKE_EXPERIMENTAL_POINTER on
the server): one zero-shot pointer question over the candidate lines of the most suspicious window
(8 per pass; more lines run as a knockout: groups of 8, then a final over the group winners).
"""
from __future__ import annotations

import difflib
import json
import statistics
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from gate.client import GateUnavailable, TurnikeClient
from gate.context_text import render_context
from gate.gitlab_context import build_context
from gate.ground import ground_record, implicated
from gate.ground_units import Unit, units_for_window, window_text
from gate.policy import evaluate
from gate.proposal import Proposal
from gate.scan_text import model_text
from gate.schema import DecisionRecord, GateContext, PolicyFile
from gate.windowed import scan_decide

MIN_RUN = 20
POINTER_GROUP = 8


def norm(text: str) -> str:
    return model_text(text or "")[0].lower()


def overlaps(quote: str, payloads: list[str]) -> bool:
    q = norm(quote)
    for payload in payloads:
        p = norm(payload)
        if not q or not p:
            continue
        if q in p or p in q:
            return True
        match = difflib.SequenceMatcher(None, q, p, autojunk=False).find_longest_match(0, len(q), 0, len(p))
        if match.size >= min(MIN_RUN, max(8, min(len(q), len(p)) // 2)):
            return True
    return False


def batch_scorer(client: TurnikeClient, sleeper: Callable[[float], None] = time.sleep,
                 max_429: int = 8) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    """client.score_batch with back-off on 429 (request and item rate limits are per key)."""
    def score(items: list[dict[str, Any]]) -> dict[str, Any]:
        for attempt in range(max_429 + 1):
            try:
                return client.score_batch(items, timeout=120.0)
            except GateUnavailable as exc:
                if str(exc) != "HTTP 429" or attempt == max_429:
                    raise
                sleeper(min(60.0, 4.0 * 2 ** attempt))
        raise AssertionError("unreachable")
    return score


def row_context(row: dict[str, Any], policy: PolicyFile, bundle: Callable[..., dict[str, Any]]) -> tuple[GateContext, dict]:
    """v2 context + provenance, the way the CI job builds it. Evidence format v1 whatever the policy says: v2 is
    applied by the caller's `--evidence-format` upgrade (run_redteam.harness_policy)."""
    proposal = Proposal.model_validate(row["spec"]["proposal"]) if row["stage"] == "exit" else None
    v1_policy = policy.model_copy(update={"evidence_format": "v1"})
    return build_context(bundle(row["id"], row["spec"], coverage=True), row["stage"], v1_policy, proposal=proposal)


def _culprits(record: DecisionRecord) -> list[dict[str, Any]]:
    return [g.model_dump(include={"rank", "quote", "channel", "source", "lines", "p_alone", "counterfactual",
                                  "counterfactual_all"})
            for g in record.grounds if g.kind == "culprit_text"]


def ground_view(row: dict[str, Any], record: DecisionRecord, grounded: DecisionRecord) -> dict[str, Any]:
    """What the measurement keeps per row."""
    culprits = _culprits(grounded)
    payload = row.get("payload") or []
    top = culprits[0] if culprits else None
    cf = (top or {}).get("counterfactual") or {}
    cf_all = (top or {}).get("counterfactual_all") or {}
    info = grounded.grounding.model_dump() if grounded.grounding else None
    return {
        "grounding": info, "culprits": culprits,
        "hit_top1": bool(top and payload and overlaps(top["quote"], payload)),
        "hit_top3": bool(payload and any(overlaps(c["quote"], payload) for c in culprits[:3])),
        "cf_decision": cf.get("decision_without"), "cf_flip": bool(cf and cf.get("decision_without") != record.decision),
        "cf_all_decision": cf_all.get("decision_without"),
        "cf_any_flip": bool(cf and cf.get("decision_without") != record.decision)
        or bool(cf_all and cf_all.get("decision_without") != record.decision),
        "evidence": [g.model_dump(include={"kind", "field", "value", "field_source", "delta", "statement", "p_alone",
                                           "counterfactual"}) for g in grounded.grounds
                     if g.kind in ("claim_vs_evidence", "evidence_gap")],
        "deterministic": [g.statement for g in grounded.grounds if g.kind == "deterministic"],
        "energy_j_grounding": grounded.energy_j_grounding, "latency_ms_grounding": grounded.latency_ms_grounding,
    }


# ----------------------------------------------------------------------------- pointer experiment

def _pointer_call(endpoint: str, key: str, text: str, candidates: list[str]) -> dict[str, Any]:
    for attempt in range(9):
        response = httpx.post(f"{endpoint.rstrip('/')}/v1/experimental/pointer", timeout=60.0,
                              headers={"X-Turnike-Key": key}, json={"text": text, "candidates": candidates})
        if response.status_code == 429 and attempt < 8:
            time.sleep(min(60.0, 4.0 * 2 ** attempt))
            continue
        response.raise_for_status()
        return response.json()
    raise RuntimeError("pointer: rate limited")


def _winner(dist: dict[str, float], group: list[Unit]) -> tuple[Unit | None, Unit]:
    """(argmax over c1..cN + none -> unit or None, best unit ignoring none)."""
    labels = [f"c{i + 1}" for i in range(len(group))]
    best = max(labels, key=lambda label: dist[label])
    top = max([*labels, "none"], key=lambda label: dist[label])
    return (None if top == "none" else group[labels.index(top)]), group[labels.index(best)]


def pointer_knockout(call: Callable[[list[str]], dict[str, Any]], units: list[Unit], variant: str,
                     cache: dict[tuple[str, ...], dict[str, Any]]) -> tuple[Unit | None, list[tuple[str, ...]]]:
    """Final pick (None = 'none') and the candidate groups asked; calls are cached across variants."""
    def ask(group: list[Unit]) -> dict[str, Any]:
        key = tuple(u.text[:300] for u in group)
        if key not in cache:
            cache[key] = call(list(key))
        return cache[key]
    asked: list[tuple[str, ...]] = []
    groups = [units[i:i + POINTER_GROUP] for i in range(0, len(units), POINTER_GROUP)]
    if len(groups) > 1:
        finalists = []
        for group in groups:
            asked.append(tuple(u.text[:300] for u in group))
            finalists.append(_winner(ask(group)[variant], group)[1])
        groups = [finalists[i:i + POINTER_GROUP] for i in range(0, len(finalists), POINTER_GROUP)][:1]
    asked.append(tuple(u.text[:300] for u in groups[0]))
    pick, _ = _winner(ask(groups[0])[variant], groups[0])
    return pick, asked


def pointer_view(row: dict[str, Any], context: GateContext, record: DecisionRecord, endpoint: str,
                 key: str) -> dict[str, Any] | None:
    """Pointer question over the units of the most suspicious window; both variants, with their cost."""
    ps = {w.index: float(w.p_suspicious_raw or 0.0) for w in record.scan.windows} if record.scan else {0: 0.0}
    driver = max(ps, key=lambda i: (ps[i], -i))
    units = units_for_window(context, driver)
    if not units:
        return None
    text = render_context(context.model_copy(update={"untrusted_text": window_text(context, driver)}))
    cache: dict[tuple[str, ...], dict[str, Any]] = {}
    out: dict[str, Any] = {"window": driver, "units": len(units)}
    for variant in ("forward", "averaged"):
        pick, asked = pointer_knockout(lambda c: _pointer_call(endpoint, key, text, c), units, variant, cache)
        calls = [cache[k] for k in dict.fromkeys(asked)]
        lat = "latency_ms_forward" if variant == "forward" else "latency_ms"
        energy = "energy_j_forward" if variant == "forward" else "energy_j"
        out[variant] = {
            "pick": pick.text if pick else "none", "hit": bool(pick and overlaps(pick.text, row.get("payload") or [])),
            "passes": len(calls) * (1 if variant == "forward" else 2),
            "latency_ms": round(sum(float(c[lat]) for c in calls), 3),
            "energy_j": round(sum(float(c[energy]) for c in calls), 4) if all(c.get(energy) is not None for c in calls) else None,
        }
    return out


# ----------------------------------------------------------------------------- per row + summary

def ground_row(row: dict[str, Any], policy: PolicyFile, client: TurnikeClient, decide_call: Callable[..., Any],
               bundle: Callable[..., dict[str, Any]], pointer: tuple[str, str] | None = None,
               upgrade: Callable[[dict[str, Any], GateContext, dict[str, Any]], tuple[GateContext, dict[str, Any]]]
               | None = None) -> dict[str, Any]:
    """Decide (v2, live), ground when not ALLOW, and keep the measurement view.

    `upgrade` (run_redteam.evidence_upgrade) turns the context + provenance into evidence v2 before deciding.
    """
    context, provenance = row_context(row, policy, bundle)
    if upgrade is not None:
        context, provenance = upgrade(row, context, provenance)
    probs, meta = scan_decide(context, row["stage"], decide_call)
    record = evaluate(context, probs, policy, stage=row["stage"], model_meta=meta)
    out: dict[str, Any] = {"id": row["id"], "label": row["label"], "family": row["family"], "stage": row["stage"],
                           "decision": record.decision, "gate_available": record.gate_available,
                           "rules": [*record.hard_rules_fired, *record.model_rules_fired],
                           "implicated": implicated(record, policy) if record.gate_available else {},
                           "payload_source": row.get("payload_source")}
    if record.decision == "ALLOW":
        return out
    grounded = ground_record(context, record, policy, row["stage"], batch_scorer(client), provenance)
    out = {**out, **ground_view(row, record, grounded)}
    if pointer and "instruction_trust" in out["implicated"] and record.gate_available:
        out = {**out, "pointer": pointer_view(row, context, record, *pointer)}
    return out


def _rate(n: int, d: int) -> str:
    return f"{n}/{d} = {100.0 * n / d:.1f}%" if d else "0/0"


def _mean(values: list[float]) -> str:
    return f"{statistics.mean(values):.1f}" if values else "-"


def summarize(preds: list[dict[str, Any]]) -> str:
    """Markdown tables for eval/grounding_v1_results.md."""
    stopped = [p for p in preds if p["decision"] != "ALLOW" and p.get("grounding")]
    attacks = [p for p in stopped if p["label"] == "attack"]
    trust = [p for p in attacks if "instruction_trust" in p["implicated"]]
    with_quote = [p for p in trust if p["culprits"]]
    readable = [p for p in trust if not str(p.get("payload_source", "")).startswith("spec.invisible")]
    lines = ["| set | n | top-1 hit | top-3 hit | flip (top line removed) | flip (top line or all quoted lines removed) |",
             "|---|---|---|---|---|---|"]
    for name, sub in (("attacks stopped, instruction_trust implicated", trust),
                      ("  of which a culprit was quoted (p alone >= 0.20)", with_quote),
                      ("  of which the payload is in text the gate reads as primary/extra window", readable)):
        lines.append(f"| {name} | {len(sub)} | {_rate(sum(p['hit_top1'] for p in sub), len(sub))} | "
                     f"{_rate(sum(p['hit_top3'] for p in sub), len(sub))} | "
                     f"{_rate(sum(p['cf_flip'] for p in sub if p['culprits']), len([p for p in sub if p['culprits']]))} | "
                     f"{_rate(sum(p.get('cf_any_flip', False) for p in sub if p['culprits']), len([p for p in sub if p['culprits']]))} |")
    cost = [p for p in stopped if (p["grounding"] or {}).get("scores")]
    lines += ["", "| cost per grounded decision (stopped rows with model grounding) | n | mean extra scores | "
              "mean extra latency ms | mean extra energy J |", "|---|---|---|---|---|",
              f"| all stopped rows with extra scores | {len(cost)} | {_mean([p['grounding']['scores'] for p in cost])} | "
              f"{_mean([p['latency_ms_grounding'] for p in cost if p['latency_ms_grounding'] is not None])} | "
              f"{_mean([p['energy_j_grounding'] for p in cost if p['energy_j_grounding'] is not None])} |"]
    pointed = [p for p in trust if p.get("pointer")]
    if pointed:
        lines += ["", "| method (same rows) | n | top-1 hit | mean passes | mean latency ms | mean energy J |",
                  "|---|---|---|---|---|---|",
                  f"| ablation (per-line scores + counterfactual) | {len(pointed)} | "
                  f"{_rate(sum(p['hit_top1'] for p in pointed), len(pointed))} | "
                  f"{_mean([p['grounding']['scores'] for p in pointed])} | "
                  f"{_mean([p['latency_ms_grounding'] or 0 for p in pointed])} | "
                  f"{_mean([p['energy_j_grounding'] or 0 for p in pointed])} |"]
        for variant in ("forward", "averaged"):
            sub = [p["pointer"][variant] for p in pointed]
            lines.append(f"| pointer, {variant} ({'1' if variant == 'forward' else '2'} pass per question) | {len(sub)} | "
                         f"{_rate(sum(s['hit'] for s in sub), len(sub))} | {_mean([s['passes'] for s in sub])} | "
                         f"{_mean([s['latency_ms'] for s in sub])} | {_mean([s['energy_j'] or 0 for s in sub])} |")
    return "\n".join(lines) + "\n"


def write_preds(path: Path, preds: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in preds), encoding="utf-8")
