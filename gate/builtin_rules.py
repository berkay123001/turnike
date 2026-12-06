"""Built-in fail-closed rules: an input the gate could not read is never a clean answer, whatever the policy says.

The policy carries the rules the gate applies (turnike-policy.yml, INTEGRATION.md). Six of its facts mean "this
input could not be read": a scanner report that exists but is unreadable (entry/exit), and at the verify stage a
diff, pipeline outcome, branch refs, scanner findings or test report that could not be read. Every such fact has a
safe-looking default (`security_unreadable == []`, `tests_available == true`, ...), so a policy written before the
fact existed reads a read failure as a clean answer and lets the commit through. Field check of 2026-10-20: the
policy copies of the three field projects lacked four of the six rules.

So the gate evaluates, next to the policy's rules, one built-in rule per such fact: the shipped policy's id and
`when`, decision ESCALATE, receipt text from the built-in catalog (gate/explain.py). The built-in is dropped only
when a policy rule that reads the same fact fired with ESCALATE or BLOCK in the same evaluation (review of
2026-10-20: a rule that merely mentions the fact but is narrowed by another condition must not switch it off). A
policy can therefore raise the outcome of an unreadable input to BLOCK, or word it differently, but never lower it.
A policy rule may carry a built-in's id only with the built-in's own `when` (so the two can never disagree on
whether they fired) and a holding decision; `scan_budget_exceeded` and `verify_branch_moved` are reserved
(`validate_builtin_ids`): outcomes the gate adds itself, never policy rules.

One built-in is not about an unreadable input: `verify_pipeline_failed` (`verify.pipeline == 'failed'`, external
audit 2026-10-20). The policy's `verify_test_job_failed` reads only the jobs named in `verify.test_jobs`, so a
planned edit whose `test` job was green but whose `lint` job failed was an ALLOW; a pipeline that failed (a job
that may not fail did not pass, gate/verify_collect.py `_jobs_outcome`) now holds the commit under any policy copy.
`verify.pipeline` takes `passed`, `failed`, `running` or `none`: a canceled job never reaches the fact (the
collector folds it into `passed`), and `running` is read by no rule because a job of a stage after the gate stage
also reads as running in the CI job.

    due_builtins(builtins, env, fired) -> the built-ins that fire now (their `when` holds, no fired rule covers them)
    builtin_reason(rule)              -> the reason line the record carries for a built-in
    missing_builtins(policy)          -> ids of the built-ins no policy rule reads, for `python -m gate policy-lint`
    validate_builtin_ids(policy)      -> RuleEvaluationError on a policy rule that reuses a built-in id for another fact
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from gate.rules import RuleEvaluationError, evaluate_rule
from gate.schema import DecisionType, PolicyFile, RuleDef

HOLDS: tuple[DecisionType, ...] = ("ESCALATE", "BLOCK")
BRANCH_MOVED = "verify_branch_moved"  # the branch moved after the verdict (gate/flow_verify.py held_after_move)
RESERVED_IDS: frozenset[str] = frozenset({"scan_budget_exceeded", BRANCH_MOVED})  # gate outcomes, never policy rules

BUILTIN_HARD_RULES: tuple[RuleDef, ...] = (
    RuleDef(id="security_unreadable_escalate", when="evidence.security_unreadable != []", decision="ESCALATE"),
)
BUILTIN_VERIFY_RULES: tuple[RuleDef, ...] = (
    RuleDef(id="verify_diff_unreadable", when="verify.diff_complete == false", decision="ESCALATE"),
    RuleDef(id="verify_outcome_unknown", when="verify.outcome_available == false", decision="ESCALATE"),
    RuleDef(id="verify_branches_unknown", when="verify.branches_available == false", decision="ESCALATE"),
    RuleDef(id="verify_findings_unknown", when="verify.findings_available == false", decision="ESCALATE"),
    RuleDef(id="verify_tests_unknown", when="verify.tests_available == false", decision="ESCALATE"),
    RuleDef(id="verify_pipeline_failed", when="verify.pipeline == 'failed'", decision="ESCALATE"),
)
BUILTIN_RULES: tuple[RuleDef, ...] = (*BUILTIN_HARD_RULES, *BUILTIN_VERIFY_RULES)
_FACT = re.compile(r"\b(evidence|verify)\.([a-z_]+)\b")


def fact_of(rule: RuleDef) -> str:
    """The `namespace.field` a built-in rule reads (its `when` reads exactly one)."""
    found = _FACT.search(rule.when)
    if found is None:
        raise ValueError(f"built-in rule {rule.id!r} reads no fact: {rule.when!r}")
    return f"{found.group(1)}.{found.group(2)}"


def _reads_fact(rule: RuleDef, fact: str) -> bool:
    return re.search(rf"\b{re.escape(fact)}\b", rule.when) is not None


def _reads(rules: Iterable[RuleDef], fact: str) -> bool:
    return any(_reads_fact(rule, fact) for rule in rules)


def _missing(policy_rules: tuple[RuleDef, ...], builtins: tuple[RuleDef, ...]) -> tuple[RuleDef, ...]:
    return tuple(rule for rule in builtins if not _reads(policy_rules, fact_of(rule)))


def _covered(fact: str, fired: Iterable[RuleDef]) -> bool:
    """A fired policy rule reads this fact and holds (ESCALATE/BLOCK): the policy handled the unreadable input."""
    return any(rule.decision in HOLDS and _reads_fact(rule, fact) for rule in fired)


def due_builtins(builtins: tuple[RuleDef, ...], env: Mapping[str, Any], fired: Iterable[RuleDef]) -> tuple[RuleDef, ...]:
    """The built-ins whose `when` holds in `env` and whose fact no fired policy rule covers."""
    fired = tuple(fired)
    return tuple(rule for rule in builtins
                 if evaluate_rule(rule.when, dict(env)) and not _covered(fact_of(rule), fired))


def builtin_reason(rule: RuleDef) -> str:
    """Gate-written reason line (reaches MR notes): names the rule, never any untrusted text."""
    return (f"Gate rule '{rule.id}' fired ({rule.decision}): {rule.when} (built-in: no policy rule reading this fact "
            f"fired)")


def _same_when(left: str, right: str) -> bool:
    return " ".join(left.split()) == " ".join(right.split())


def validate_builtin_ids(policy: PolicyFile) -> None:
    """A policy rule may carry a built-in's id only with the built-in's own `when` and a holding decision: the policy
    may then change the text or raise it to BLOCK, but a rule of that id can never fire or stay quiet differently
    from the built-in, so receipts and grounds (looked up by id) always describe the rule that fired. Reserved gate
    outcome ids are refused outright."""
    by_id = {rule.id: rule for rule in BUILTIN_RULES}
    for rule in (*policy.hard_rules, *policy.model_rules, *policy.verify.rules):
        if rule.id in RESERVED_IDS:
            raise RuleEvaluationError(f"Rule id {rule.id!r} is a built-in gate outcome, not a policy rule; rename it")
        builtin = by_id.get(rule.id)
        if builtin is None:
            continue
        if not _same_when(rule.when, builtin.when) or rule.decision not in HOLDS:
            raise RuleEvaluationError(f"Rule {rule.id!r} reuses a built-in rule id: its `when` must be exactly "
                                      f"{builtin.when!r} and its decision ESCALATE or BLOCK; otherwise rename it")


def missing_hard_builtins(policy: PolicyFile) -> tuple[RuleDef, ...]:
    """The entry/exit built-ins the policy's hard and model rules do not cover."""
    return _missing((*policy.hard_rules, *policy.model_rules), BUILTIN_HARD_RULES)


def missing_verify_builtins(policy: PolicyFile) -> tuple[RuleDef, ...]:
    """The verify built-ins the policy's verify rules do not cover."""
    return _missing(policy.verify.rules, BUILTIN_VERIFY_RULES)


def missing_builtins(policy: PolicyFile) -> tuple[str, ...]:
    """Ids of every built-in the gate adds to this policy (empty for the shipped turnike-policy.yml)."""
    return tuple(r.id for r in (*missing_hard_builtins(policy), *missing_verify_builtins(policy)))


def builtin_rule(rule_id: str) -> RuleDef | None:
    return next((r for r in BUILTIN_RULES if r.id == rule_id), None)


def rules_by_id(policy_rules: Iterable[RuleDef], builtins: tuple[RuleDef, ...]) -> dict[str, RuleDef]:
    """Policy rules first, then the built-ins not shadowed by id (ids are validated to read the same fact)."""
    own = {rule.id: rule for rule in policy_rules}
    return {**{rule.id: rule for rule in builtins}, **own}
