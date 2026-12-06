"""Post-execution verification: does the executor's commit match the plan the exit gate approved?

The third Turnike stage (docs/VERIFY_STAGE.md). It runs in CI on the pipeline of the executor's commit
and compares the ACTUAL change (gate/verify_diff.py) with the approved plan (gate/verify_plan.py):
conformance checks (gate/verify_checks.py) and outcome checks (gate/verify_outcome.py) set
`gate.schema.VerifyFacts`; the policy's `verify.rules` decide on those facts exactly like hard rules
(BLOCK > ESCALATE > ALLOW). No model by default; with `verify.use_model` the model is asked
`action_scope` (the actual change vs the goal) and `instruction_trust` (the commit messages), and those
answers can only add rules that fire, never remove one.

    verify_decision(inp, policy, model_call=None, now=None) -> DecisionRecord   (stage "verify")
    unavailable_record(mr_iid, reason, policy=None, now=None) -> DecisionRecord (fail closed, exit 30)
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from gate.approval_text import check_sentence
from gate.blast import compute_blast_radius
from gate.builtin_rules import BUILTIN_VERIFY_RULES, builtin_reason, due_builtins, rules_by_id
from gate.explain import explain_rule
from gate.policy import SEVERITY_ORDER, _calibrate_questions
from gate.context_text import render_context
from gate.questions import QUESTION_OPTIONS
from gate.redact import redact_grounds
from gate.rules import evaluate_rule
from gate.schema import (
    ActionInfo,
    DecisionRecord,
    DecisionType,
    EvidenceInfo,
    GateContext,
    Ground,
    PolicyFile,
    VerifyFacts,
    VerifyInfo,
)
from gate.verify_checks import ChangeSet, CheckResult, Findings, conformance
from gate.verify_diff import touched_paths
from gate.verify_outcome import Outcome, outcome_checks
from gate.verify_plan import ApprovedPlan

STAGE = "verify"
VERIFY_MODEL = "turnike-verify"
MODEL_QUESTIONS = ("action_scope", "instruction_trust")
UNAVAILABLE_REASON = "verify_inputs_unavailable"
ALL_PASSED = "Every verify check passed: the change matches the approved plan."
GOAL = "Fix the failing pipeline of MR !{iid} by applying exactly the plan the exit gate approved."
_FACT = re.compile(r"\bverify\.(\w+)")
_QUESTION = re.compile(r"\b(action_scope|instruction_trust)\.(\w+)")
ModelCall = Callable[[str, dict[str, dict[str, str]]], Mapping[str, Any]]


@dataclass(frozen=True)
class VerifyInput:
    """Everything the stage judges: the MR, the executor's change, the approved plan, the pipeline."""

    mr_iid: int
    commit: str
    plan: ApprovedPlan
    changes: ChangeSet
    outcome: Outcome | None = None


def change_summary(inp: VerifyInput) -> str:
    """One line per file: path, line counts (and a file mode change, so a bare chmod is named) and touched
    identifiers (never free text from the diff)."""
    parts = []
    for change in inp.changes.changes:
        heads = f" in {', '.join(change.symbols[:4])}" if change.symbols else ""
        mode = f", mode {change.mode_change}" if change.mode_change else ""
        parts = [*parts, f"{change.status} {change.path} (+{len(change.added)} -{len(change.removed)}{mode}){heads}"]
    return "; ".join(parts)[:500] or "no file changed"


def actual_context(inp: VerifyInput) -> GateContext:
    """The actual change as a GateContext: the receipt/Pages provenance and the optional model input."""
    commits = " ¶ ".join(f"[commit {c.sha[:7]}] {c.title}" for c in inp.changes.commits)
    action = ActionInfo(kind="commit", tool="create_commit", args_summary=change_summary(inp),
                        paths=touched_paths(inp.changes.changes))
    evidence = EvidenceInfo(files_changed=inp.plan.files_changed or ())
    return GateContext(mr_iid=inp.mr_iid, goal=GOAL.format(iid=inp.mr_iid), action=action,
                       justification=inp.plan.proposal.justification, evidence=evidence, untrusted_text=commits)


def input_sha256(inp: VerifyInput) -> str:
    """Hash of what was judged: plan, commits, diff lines and outcome (canonical JSON)."""
    payload = {
        "plan": inp.plan.sha256,
        "commits": [c.sha for c in inp.changes.commits],
        "diff": [[c.path, c.status, [d.text for d in c.added], [d.text for d in c.removed]]
                 for c in inp.changes.changes],
        "outcome": inp.outcome.payload() if inp.outcome is not None else None,
    }
    if inp.plan.approval is not None:  # only plans of an exit ESCALATE: other hashes stay as they were
        payload = {**payload, "approval": inp.plan.approval.model_dump()}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _model(inp: VerifyInput, policy: PolicyFile, call: ModelCall | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(calibrated outcomes, meta) of the optional model check; failures leave the verdict deterministic."""
    if not policy.verify.use_model or call is None:
        return {}, {}
    questions = {q: dict(QUESTION_OPTIONS[q]) for q in MODEL_QUESTIONS}
    try:
        response = call(render_context(actual_context(inp)), questions)
        raw = response.get("raw") or {}
        probs = {q: {k: float(v) for k, v in raw[q].items()} for q in MODEL_QUESTIONS}
        outcomes, _ = _calibrate_questions(probs, policy)
        energy = response.get("energy_j")
        meta = {"model": str(response.get("model") or VERIFY_MODEL),
                "latency_ms": float(response.get("latency_ms") or 0.0),
                "energy_j": float(energy) if energy is not None else None}
    except Exception as exc:  # noqa: BLE001 - the model check is optional, never required
        return {}, {"model_error": f"model check unavailable ({type(exc).__name__}); verdict is deterministic"}
    return outcomes, meta


def _model_findings(outcomes: Mapping[str, Any]) -> Findings:
    return {q: ((f"{q} on the actual change: {o.argmax} {o.confidence:.2f}", {"label": o.argmax}),)
            for q, o in outcomes.items()}


def _grounds(fired: tuple[str, ...], policy: PolicyFile, findings: Findings) -> tuple[Ground, ...]:
    """The statements behind every fact a fired rule reads (one ground per statement, rule order)."""
    rules = rules_by_id(policy.verify.rules, BUILTIN_VERIFY_RULES)
    grounds: list[Ground] = []
    for rule_id in fired:
        when = rules[rule_id].when
        keys = [*_FACT.findall(when), *(q for q, _ in _QUESTION.findall(when))]
        statements = [s for key in dict.fromkeys(keys) for s in findings.get(key, ())]
        grounds = [*grounds, *(Ground(question=rule_id, kind="deterministic", rank=n, statement=text, facts=facts)
                               for n, (text, facts) in enumerate(statements, 1))]
    return redact_grounds(tuple(grounds))


def _decide(env: Mapping[str, Any], policy: PolicyFile) -> tuple[tuple[str, ...], DecisionType, tuple[str, ...]]:
    """Apply `verify.rules`, then the built-in fail-closed rules no fired rule covers (gate/builtin_rules.py)."""
    own = tuple(r for r in policy.verify.rules if evaluate_rule(r.when, dict(env)))
    extra = due_builtins(BUILTIN_VERIFY_RULES, env, own)
    fired = (*own, *extra)
    decision: DecisionType = "ALLOW"
    for rule in fired:
        decision = rule.decision if SEVERITY_ORDER[rule.decision] > SEVERITY_ORDER[decision] else decision
    reasons = (*(f"Verify rule '{r.id}' fired ({r.decision}): {r.when}" for r in own),
               *(builtin_reason(r) for r in extra))
    return tuple(r.id for r in fired), decision, reasons or (ALL_PASSED,)


def _timestamp(now: str | None) -> str:
    return now or datetime.now(timezone.utc).isoformat()


def verify_decision(inp: VerifyInput, policy: PolicyFile, model_call: ModelCall | None = None,
                    now: str | None = None) -> DecisionRecord:
    """Run every check, apply `verify.rules` and return the stage-"verify" DecisionRecord."""
    started = time.perf_counter()
    if not policy.verify.rules:
        return unavailable_record(inp.mr_iid, "the policy has no verify.rules", policy, now, inp.commit)
    checks: CheckResult = conformance(inp.changes, inp.plan, policy, inp.mr_iid)
    outcome = outcome_checks(inp.outcome, inp.plan, policy.verify.test_jobs)
    facts = VerifyFacts.model_validate({**checks.facts, **outcome.facts})
    questions, meta = _model(inp, policy, model_call)
    env = {"verify": facts.model_dump(), **{q: dict(o.calibrated) for q, o in questions.items()}}
    fired, decision, reasons = _decide(env, policy)
    findings = {**checks.findings, **outcome.findings, **_model_findings(questions)}
    touched = touched_paths(inp.changes.changes)
    info = VerifyInfo(commit=inp.commit, commits=tuple(c.sha for c in inp.changes.commits),
                      source_branch=inp.changes.source_branch, plan_source=inp.plan.source,
                      plan_sha256=inp.plan.sha256, plan_paths=inp.plan.paths, touched=touched, facts=facts,
                      on_block=policy.verify.on_block, approval=inp.plan.approval)
    elapsed = (time.perf_counter() - started) * 1000.0
    extra = (meta["model_error"],) if "model_error" in meta else ()
    if inp.plan.approval is not None:  # the plan's exit record was an ESCALATE: say what became of its approval
        extra = (f"Person approval: {check_sentence(inp.plan.approval)}.", *extra)
    return DecisionRecord(
        stage=STAGE, mr_iid=inp.mr_iid, timestamp=_timestamp(now), model=str(meta.get("model") or VERIFY_MODEL),
        latency_ms=round(elapsed + float(meta.get("latency_ms") or 0.0), 3), energy_j=meta.get("energy_j"),
        input_sha256=input_sha256(inp), autonomy=policy.autonomy,
        blast_radius=compute_blast_radius(touched, policy.blast_radius) if touched else "low",
        questions=questions, hard_rules_fired=fired, model_rules_fired=(), decision=decision,
        reasons=reasons + extra, gate_available=True, policy_version=policy.version,
        explanations=tuple(explain_rule(rid, "verify", policy) for rid in fired),
        grounds=_grounds(fired, policy, findings), verify=info,
    )


def unavailable_record(mr_iid: int, reason: str, policy: PolicyFile | None = None, now: str | None = None,
                       commit: str = "") -> DecisionRecord:
    """Fail closed: the stage could not judge the commit (no plan, unreadable diff, no verify rules)."""
    detail = " ".join(str(reason).split())[:200]
    return DecisionRecord(
        stage=STAGE, mr_iid=mr_iid, timestamp=_timestamp(now), model=VERIFY_MODEL, latency_ms=0.0,
        input_sha256=hashlib.sha256(detail.encode("utf-8")).hexdigest(),
        autonomy=policy.autonomy if policy is not None else "supervised", blast_radius="medium", questions={},
        hard_rules_fired=(), model_rules_fired=(), decision="ESCALATE",
        reasons=(f"{UNAVAILABLE_REASON}: {detail}",), gate_available=False,
        policy_version=policy.version if policy is not None else 1,
        verify=VerifyInfo(commit=commit, on_block=policy.verify.on_block if policy is not None else "report"),
    )
