"""Policy loader and gate decision engine."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
import yaml

from gate.blast import compute_blast_radius
from gate.builtin_rules import BUILTIN_HARD_RULES, builtin_reason, due_builtins, validate_builtin_ids
from gate.context_text import context_sha256
from gate.control_weakening import compile_patterns
from gate.explain import ESCALATE_DEFAULT_ID, THRESHOLD_ID, explain_fired
from gate.model_output import INVALID_OUTPUT_REASON, model_output_is_valid
from gate.questions import SAFE_LABELS, inverse_smoothing
from gate.rules import (
    QUESTION_NAMESPACES,
    VERIFY_NAMESPACE,
    RuleEvaluationError,
    evaluate_rule,
    rule_namespaces,
    validate_rule_expression,
)
from gate.schema import (
    DecisionRecord,
    DecisionType,
    GateContext,
    PolicyFile,
    QuestionOutcome,
    ScanSummary,
    StageType,
)
from gate.unverifiable_claim import compile_claims, has_claim
from server.settings import DEFAULT_MODEL_ID

SEVERITY_ORDER: dict[DecisionType, int] = {"ALLOW": 0, "ESCALATE": 1, "BLOCK": 2}
RESERVED_NAMESPACES = frozenset({"evidence", "action", "text"})
# Built-in gate rule (not in the policy, cannot be switched off): untrusted text the agent can read
# but the gate could not scan in full (window budget, unreadable diff or log) is never ALLOWed.
SCAN_BUDGET_RULE = "scan_budget_exceeded"


def load_policy(path: str | Path) -> PolicyFile:
    """Load a YAML policy and eagerly validate every rule expression."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Policy file {path} must contain a YAML mapping")
    policy = PolicyFile.model_validate(data)
    for rule in (*policy.hard_rules, *policy.model_rules):
        validate_rule_expression(rule.when)
        if VERIFY_NAMESPACE in rule_namespaces(rule.when):
            raise RuleEvaluationError(f"Rule {rule.id!r}: verify.* fields are for verify.rules only")
    _validate_verify_rules(policy)
    validate_builtin_ids(policy)
    compile_patterns(policy.control_weakening_patterns)  # PatternError (a ValueError) on a bad regex
    compile_claims(policy.unverifiable_claim_patterns)  # ClaimPatternError (a ValueError) on a bad regex
    for problem in policy.text_errors():
        # Receipt text only: the field is dropped and the built-in or generic text is used instead.
        print(f"turnike: policy text ignored ({problem})", file=sys.stderr)
    return policy


def _validate_verify_rules(policy: PolicyFile) -> None:
    """verify.rules read only verify.* facts and the two model questions the verify stage may ask."""
    allowed = {VERIFY_NAMESPACE, *QUESTION_NAMESPACES} - {"evidence_support"}
    ids = [r.id for r in (*policy.hard_rules, *policy.model_rules)]
    if len(set(ids)) != len(ids):  # receipts, grounds and the built-in cover look rules up by id (review 2026-10-20)
        raise RuleEvaluationError("hard_rules and model_rules ids must be unique")
    verify_ids = [r.id for r in policy.verify.rules]
    if len(set(verify_ids)) != len(verify_ids):
        raise RuleEvaluationError("verify.rules ids must be unique")
    for rule in policy.verify.rules:
        validate_rule_expression(rule.when)
        extra = rule_namespaces(rule.when) - allowed
        if extra:
            raise RuleEvaluationError(f"Verify rule {rule.id!r} reads {sorted(extra)}; only verify.* is allowed")
        if rule.id in ids:
            raise RuleEvaluationError(f"Verify rule id {rule.id!r} is also an entry/exit rule id")


def _max_decision(left: DecisionType, right: DecisionType) -> DecisionType:
    """Return the stricter of two decisions (BLOCK > ESCALATE > ALLOW)."""
    return left if SEVERITY_ORDER[left] >= SEVERITY_ORDER[right] else right


def _plain(value: Any) -> Any:
    """Copy nested mappings, converting tuples to lists for rule membership tests."""
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def _build_rule_env(
    context: GateContext,
    blast_radius: str,
    calibrated: dict[str, dict[str, float]],
    unverifiable_claim: bool = False,
) -> dict[str, Any]:
    """Build the environment passed to the rule evaluator without clobbering trusted fields.

    `text.unverifiable_claim` is derived from the justification by `evaluate` (exit stage only)."""
    evidence = _plain(context.evidence.model_dump())
    if evidence.get("mr_author") == "duo-bot":
        evidence = {**evidence, "mr_author": "bot"}
    action = {**_plain(context.action.model_dump()), "blast_radius": blast_radius}
    env: dict[str, Any] = {
        "evidence": evidence,
        "action": action,
        "text": {
            "goal": context.goal,
            "justification": context.justification,
            "untrusted_text": context.untrusted_text,
            "unverifiable_claim": unverifiable_claim,
        },
    }
    for qid, dist in calibrated.items():
        if qid in RESERVED_NAMESPACES:
            raise RuleEvaluationError(f"Refusing to overwrite reserved namespace {qid!r}")
        env = {**env, qid: dict(dist)}
    return env


def _scan_budget(
    context: GateContext,
    fired: tuple[str, ...],
    reasons: tuple[str, ...],
    decision: DecisionType | None,
) -> tuple[tuple[str, ...], tuple[str, ...], DecisionType | None]:
    """Add the built-in `scan_budget_exceeded` hard outcome when the scan plan says so."""
    scan = context.scan
    if scan is None or not scan.exceeded:
        return fired, reasons, decision
    # Gate-written text only: file paths and note ids (attacker-chosen) stay in the record's `scan` field,
    # because reasons reach MR notes (gate.flow_gate.summary_note joins them as they are).
    over = scan.windows_needed > scan.max_windows
    unread = len(scan.unscanned) - int(over)
    parts = ([f"untrusted text exceeds scan budget: {scan.windows_needed} windows needed, budget {scan.max_windows}"]
             if over else [])
    parts += [f"{unread} item(s) the agent can read could not be scanned (see scan.unscanned)"] if unread > 0 else []
    reason = f"Gate rule '{SCAN_BUDGET_RULE}' fired (ESCALATE): {'; '.join(parts) or 'untrusted text not fully scanned'}"
    return (*fired, SCAN_BUDGET_RULE), (*reasons, reason), _max_decision(decision or "ESCALATE", "ESCALATE")


def _builtin_hard(
    env: dict[str, Any],
    covering: Sequence[Any],
    fired: tuple[str, ...],
    reasons: tuple[str, ...],
    decision: DecisionType | None,
) -> tuple[tuple[str, ...], tuple[str, ...], DecisionType | None]:
    """Add the built-in fail-closed rules (gate/builtin_rules.py) that no fired rule in `covering` (the hard and
    model rules that fired, as objects, never by id) holds for: an unreadable scanner report is never a clean
    answer, even under a policy copy written before the fact existed."""
    extra = due_builtins(BUILTIN_HARD_RULES, env, covering)
    if not extra:
        return fired, reasons, decision
    for rule in extra:
        decision = _max_decision(decision or rule.decision, rule.decision)
    return (*fired, *(r.id for r in extra)), (*reasons, *(builtin_reason(r) for r in extra)), decision


def _driver_reason(meta: dict[str, Any]) -> tuple[str, ...]:
    """With several windows: which window drove instruction_trust (only then; one window adds nothing).

    Names the window and its channels only (gate vocabulary); the sources are in the record's `scan` field.
    """
    scan = meta.get("scan")
    if not isinstance(scan, dict) or int(scan.get("window_count") or 1) <= 1 or scan.get("driver_index") is None:
        return ()
    index = int(scan["driver_index"])
    window = next((w for w in scan.get("windows") or () if w.get("index") == index), {})
    channels = "+".join(str(c) for c in window.get("channels") or ()) or "primary"
    p_raw = window.get("p_suspicious_raw")
    shown = f"{float(p_raw):.3f}" if isinstance(p_raw, (int, float)) else "n/a"
    return (f"instruction_trust taken from window {index + 1}/{scan['window_count']} "
            f"({channels}; highest p(suspicious) raw {shown})",)


def _calibrate_questions(
    probs: dict[str, dict[str, float]],
    policy: PolicyFile,
) -> tuple[dict[str, QuestionOutcome], dict[str, dict[str, float]]]:
    """Apply configured calibration per question and build QuestionOutcome objects."""
    outcomes: dict[str, QuestionOutcome] = {}
    calibrated_map: dict[str, dict[str, float]] = {}
    for qid, raw_dist in probs.items():
        raw_clean = {key: float(value) for key, value in raw_dist.items()}
        mode = policy.calibrate.get(qid, "none")
        cal_dist = inverse_smoothing(raw_clean) if mode == "inverse_smoothing" else dict(raw_clean)
        best_label = max(cal_dist, key=lambda key: cal_dist[key]) if cal_dist else ""
        best_conf = cal_dist[best_label] if best_label else 0.0
        outcomes[qid] = QuestionOutcome(
            raw=raw_clean,
            calibrated=cal_dist,
            argmax=best_label,
            confidence=best_conf,
        )
        calibrated_map[qid] = cal_dist
    return outcomes, calibrated_map


def _evaluate_rule_list(
    rules: Sequence[Any],
    env: dict[str, Any],
    prefix: str,
) -> tuple[tuple[str, ...], tuple[str, ...], DecisionType | None, tuple[Any, ...]]:
    """Evaluate rules and return fired ids, reasons, the strictest decision, and the fired rules themselves."""
    fired: list[str] = []
    reasons: list[str] = []
    rules_fired: list[Any] = []
    max_dec: DecisionType | None = None
    for rule in rules:
        if not evaluate_rule(rule.when, env):
            continue
        fired.append(rule.id)
        rules_fired.append(rule)
        reasons.append(f"{prefix} rule '{rule.id}' fired ({rule.decision}): {rule.when}")
        max_dec = rule.decision if max_dec is None else _max_decision(max_dec, rule.decision)
    return tuple(fired), tuple(reasons), max_dec, tuple(rules_fired)


def _threshold_decision(
    policy: PolicyFile,
    outcomes: dict[str, QuestionOutcome],
) -> tuple[DecisionType, tuple[str, ...]]:
    threshold = policy.thresholds[policy.autonomy]
    confident = bool(outcomes) and all(
        out.argmax == SAFE_LABELS.get(qid, out.argmax) and out.confidence >= threshold.allow_min
        for qid, out in outcomes.items()
    )
    if confident:
        decision: DecisionType = "ALLOW"
        reason = f"All questions met {policy.autonomy} threshold (>={threshold.allow_min:.2f})."
    else:
        decision = "ESCALATE"
        reason = f"Confidence below {policy.autonomy} threshold ({threshold.allow_min:.2f}); escalating."
    return decision, (reason,)


def _apply_escalate_default(
    context: GateContext,
    policy: PolicyFile,
    decision: DecisionType,
) -> tuple[DecisionType, tuple[str, ...]]:
    """Assisted mode escalates every non-note ALLOW unless a hard rule already decided."""
    threshold = policy.thresholds[policy.autonomy]
    if threshold.escalate_default and context.action.kind != "note" and decision == "ALLOW":
        reason = f"Autonomy '{policy.autonomy}' has escalate_default=true for non-note actions."
        return "ESCALATE", (reason,)
    return decision, ()


def _resolve_final_decision(
    context: GateContext,
    policy: PolicyFile,
    outcomes: dict[str, QuestionOutcome],
    hard_decision: DecisionType | None,
    model_decision: DecisionType | None,
    gate_available: bool,
    invalid_output: bool,
    unavailable_why: str = "",
) -> tuple[DecisionType, tuple[str, ...]]:
    """Combine hard rules, model rules, and autonomy thresholds. Hard rules cannot be lowered."""
    if not gate_available:
        decision: DecisionType = _max_decision(hard_decision or "ESCALATE", "ESCALATE")
        why = unavailable_why.strip()
        reason = INVALID_OUTPUT_REASON if invalid_output else (
            "Gate model endpoint unavailable; fail-closed to ESCALATE." + (f" ({why})" if why else "")
        )
        extra = (reason,)
    elif hard_decision is not None or model_decision is not None:
        decision = _max_decision(hard_decision or "ALLOW", model_decision or "ALLOW")
        extra = ()
    else:
        decision, extra = _threshold_decision(policy, outcomes)
    decision, bumped = _apply_escalate_default(context, policy, decision)
    if hard_decision is not None:
        decision = _max_decision(hard_decision, decision)
    return decision, extra + bumped


def _no_rule_outcome(
    policy: PolicyFile,
    outcomes: dict[str, QuestionOutcome],
    hard_fired: tuple[str, ...],
    model_fired: tuple[str, ...],
    decision: DecisionType,
    gate_available: bool,
) -> str | None:
    """Which no-rule outcome held the step: below the threshold, or the autonomy's escalate_default."""
    if not gate_available or decision == "ALLOW" or hard_fired or model_fired:
        return None
    threshold_decision, _ = _threshold_decision(policy, outcomes)
    return ESCALATE_DEFAULT_ID if threshold_decision == "ALLOW" else THRESHOLD_ID


def _assemble_record(
    context: GateContext,
    policy: PolicyFile,
    stage: StageType | str,
    meta: dict[str, Any],
    blast: str,
    outcomes: dict[str, QuestionOutcome],
    hard_fired: tuple[str, ...],
    model_fired: tuple[str, ...],
    decision: DecisionType,
    reasons: tuple[str, ...],
    gate_available: bool,
) -> DecisionRecord:
    # Explanation text never feeds back into the decision; it is resolved after the decision is final,
    # and a failure here only leaves the list empty (exporters resolve it again from the rule ids).
    try:
        outcome = _no_rule_outcome(policy, outcomes, hard_fired, model_fired, decision, gate_available)
        explanations = explain_fired(policy, hard_fired, model_fired, outcome, stage=str(stage))
    except Exception:  # noqa: BLE001 - receipt text must never change or break a decision
        explanations = ()
    timestamp = str(meta.get("timestamp") or datetime.now(timezone.utc).isoformat())
    energy = meta.get("energy_j")
    return DecisionRecord(
        version="1",
        stage=stage,  # type: ignore[arg-type]
        mr_iid=context.mr_iid,
        timestamp=timestamp,
        model=str(meta.get("model", DEFAULT_MODEL_ID)),
        latency_ms=float(meta.get("latency_ms", 0.0)),
        energy_j=float(energy) if energy is not None else None,
        input_sha256=context_sha256(context),
        autonomy=policy.autonomy,
        blast_radius=blast,  # type: ignore[arg-type]
        questions=outcomes,
        hard_rules_fired=hard_fired,
        model_rules_fired=model_fired,
        decision=decision,
        reasons=reasons,
        gate_available=gate_available,
        policy_version=policy.version,
        explanations=explanations,
        scan=ScanSummary.model_validate(meta["scan"]) if isinstance(meta.get("scan"), dict) else None,
    )


def evaluate(
    context: GateContext,
    probs: dict[str, dict[str, float]],
    policy: PolicyFile,
    stage: StageType | str = "exit",
    model_meta: dict[str, Any] | None = None,
) -> DecisionRecord:
    """Evaluate hard rules, calibrated model rules, and autonomy thresholds."""
    if stage not in ("entry", "exit"):
        raise ValueError(f"Invalid stage {stage!r}; expected 'entry' or 'exit'")
    meta = dict(model_meta or {})
    requested = bool(meta.get("gate_available", True))
    invalid_output = requested and not model_output_is_valid(probs, stage)
    gate_available = requested and not invalid_output
    blast = compute_blast_radius(context.action.paths, policy.blast_radius)
    usable = probs if gate_available else {}
    outcomes, calibrated = _calibrate_questions(usable, policy)
    # Justification only, exit only: the entry stage judges the MR text, which has no agent claim to check.
    claim = stage == "exit" and has_claim(context.justification, policy.unverifiable_claim_patterns)
    env = _build_rule_env(context, blast, calibrated, claim)
    hard_fired, hard_reasons, hard_dec, hard_rules = _evaluate_rule_list(policy.hard_rules, env, "Hard")
    if gate_available:
        model_fired, model_reasons, model_dec, model_rules = _evaluate_rule_list(policy.model_rules, env, "Model")
    else:
        model_fired, model_reasons, model_dec, model_rules = (), (), None, ()
    # Built-ins after both lists: a model rule that held on the fact covers it too, but only when the model answered.
    hard_fired, hard_reasons, hard_dec = _builtin_hard(env, (*hard_rules, *model_rules), hard_fired, hard_reasons, hard_dec)
    hard_fired, hard_reasons, hard_dec = _scan_budget(context, hard_fired, hard_reasons, hard_dec)
    decision, tail = _resolve_final_decision(
        context, policy, outcomes, hard_dec, model_dec, gate_available, invalid_output,
        str(meta.get("unavailable_why") or ""),  # gate/windowed.py: HTTP status, "input cut", "model mismatch"
    )
    reasons = hard_reasons + model_reasons + tail + _driver_reason(meta)
    return _assemble_record(
        context, policy, stage, meta, blast, outcomes,
        hard_fired, model_fired, decision, reasons, gate_available,
    )
