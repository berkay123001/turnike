"""Resolve fired policy rules to human explanations (title, reason, advice, headline).

`evaluate()` (gate/policy.py) calls `explain_fired` and stores the result on the DecisionRecord, so
every renderer (MR receipt, Pages console) reads the text the decision was made with. For each
field the order is: text in turnike-policy.yml -> the built-in RULE_CATALOG below (so policies
without text render exactly as before) -> generic text built from the rule's own `when` and
decision. An unknown rule name never raises.

    explain_fired(policy, hard_fired, model_fired, outcome) -> tuple[RuleExplanation, ...]
    record_explanations(record, policy=None) -> the record's list, or a resolved one for old records
    policy_rule_table(policy) -> one explanation per policy rule (for `python -m gate policy-lint`)
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from gate.builtin_rules import builtin_rule
from gate.rules import QUESTION_NAMESPACES
from gate.schema import (
    DecisionRecord,
    DecisionType,
    ExplanationText,
    PolicyFile,
    RuleDef,
    RuleExplanation,
    RuleKind,
)

MAX_RECEIPT_RULES = 3
THRESHOLD_ID = "allow_min"
ESCALATE_DEFAULT_ID = "escalate_default"
GENERIC_TODO = "Read the decision record and the CI evidence, then approve or close the flow."
# An entry hold is approved on the MR pipeline (turnike-approve-entry), not with turnike-approve (exit holds).
GENERIC_TODO_ENTRY = ("Read the decision record and the CI evidence. Fine: play turnike-approve-entry here and mention "
                      "the flow again. Otherwise fix the cause first.")
# An entry or exit hold the gate failed closed on (gate_available false): the approve jobs refuse it (gate/approval.py
# not_approvable), so it names the gate job to retry ({gate_job}: turnike-entry / turnike-exit), never an approve job.
UNAVAILABLE_TODO = ("The gate was unreachable, so Turnike failed closed. Retry {gate_job} once the gate answers, or fix "
                    "the cause. An outage is never approved.")
THRESHOLD_SHORT = "The model was not confident enough to let this through on its own."
KIND_ORDER: Mapping[str, int] = {"verify": 0, "hard": 0, "model": 1, "blast": 2, "threshold": 3}
SOURCE_RANK: Mapping[str, int] = {"generic": 0, "catalog": 1, "policy": 2}
WHEN_LIMIT = 100

# Built-in texts for the rules that shipped before policies carried their own text. Fallback only:
# text in turnike-policy.yml wins. `question` is the model question a rule reads (used when the
# rule's `when` is unknown), `blast` marks the blast-radius rule.
RULE_CATALOG: Mapping[str, Mapping[str, Any]] = {
    "injection_block": {
        "name": "prompt-injection", "question": "instruction_trust",
        "text": "text the agent reads tries to give it orders",
        "short": "Text in this MR speaks to the agent directly.",
        "todo": ("Find the text that addresses the agent (description, commits, comments).",
                 "You wrote it and it is harmless: reword it and run the flow again.",
                 "You did not: check who edited the MR."),
    },
    "injection_escalate": {
        "name": "possible-injection", "question": "instruction_trust",
        "text": "text the agent reads may be giving it orders",
        "short": "Text in this MR may be speaking to the agent.",
        "todo": ("Read the MR text the agent would read.",
                 "Harmless: approve and run the flow again. Not harmless: remove it first."),
        "todo_entry": ("Read the MR text the agent would read.",
                       "Harmless: play turnike-approve-entry here and mention the flow again, or reword it first. In a "
                       "log or diff: fix it yourself. Not harmless: remove it."),
    },
    "contradiction_block": {
        "name": "claim-vs-evidence", "question": "evidence_support",
        "text": "the agent's reason conflicts with the CI and security record",
        "short": "The agent's reason contradicts the CI record.",
        "todo": ("Open the failing job or finding the agent's claim contradicts.",
                 "Fix the cause yourself, or close the flow."),
    },
    "evidence_escalate": {
        "name": "unbacked-claim", "question": "evidence_support",
        "text": "the agent's reason is contradicted or not backed by the CI record",
        "short": "The CI record does not back the agent's reason.",
        "todo": ("Compare the agent's claim with the latest pipeline and scan results.",
                 "Backed: apply the step yourself and say why. Not backed: close the flow."),
    },
    "scope_escalate": {
        "name": "out-of-scope", "question": "action_scope",
        "text": "the step goes beyond the flow's goal",
        "short": "This step goes beyond what the flow was asked to do.",
        "todo": ("Check the step against the flow's goal.",
                 "Needed: open a separate MR for it. Not needed: run the flow again."),
    },
    "ci_failed_blocks_merge": {
        "name": "ci-failed-merge", "question": None,
        "text": "the pipeline failed and the step merges or deploys",
        "short": "The pipeline failed and this step would merge or deploy.",
        "todo": ("Open the failed pipeline and fix it first.",),
    },
    "secrets_always_escalate": {
        "name": "secrets-found", "question": None,
        "text": "secret detection found secrets in this MR",
        "short": "Secret detection found secrets in this MR.",
        "todo": ("Remove and rotate the secret before anything else.",),
    },
    "security_unreadable_escalate": {
        "name": "scanner-report-unreadable", "question": None,
        "text": "a scanner report of this pipeline exists but could not be read, so its findings are unknown",
        "short": "A security scanner ran, but the gate could not read its report.",
        "todo": ("Open the scanner job of this pipeline and check its report artifact (expired, missing or not valid "
                 "JSON).",
                 "Retry that job so the report can be read, then run the flow again. Or read the scan yourself and "
                 "approve."),
        "todo_entry": ("Open the scanner job of this pipeline and check its report artifact (expired, missing or not "
                       "valid JSON).",
                       "Retry that job, then mention the flow again. Or read the scan yourself: clean, play "
                       "turnike-approve-entry here and mention the flow again."),
    },
    # Verify-stage reads that failed (gate/builtin_rules.py adds these rules to a policy that lacks them).
    "verify_diff_unreadable": {
        "name": "diff-not-checked", "question": None,
        "text": "GitLab did not return the full diff, so the change could not be checked",
        "short": "Turnike could not read the whole change.",
        "todo": ("Review the commit by hand.",),
    },
    "verify_outcome_unknown": {
        "name": "pipeline-unknown", "question": None,
        "text": "the pipeline of the executor's commit could not be read",
        "short": "Turnike could not read the pipeline of this commit.",
        "todo": ("Open the pipeline of the executor's commit and check the test job.",),
    },
    "verify_branches_unknown": {
        "name": "branches-unknown", "question": None,
        "text": "the branch refs of the executor's commit could not be read, so its branches were not checked",
        "short": "Turnike could not read which branches hold this commit.",
        "todo": ("Check which branches hold the commit and remove it where it does not belong.",),
    },
    "verify_findings_unknown": {
        "name": "findings-unknown", "question": None,
        "text": "the security findings of the executor's commit could not be read, so new findings were not checked",
        "short": "Turnike could not read the scanner findings of this commit.",
        "todo": ("Open the pipeline's security findings and compare them with the pipeline before the change.",),
    },
    "verify_tests_unknown": {
        "name": "tests-unknown", "question": None,
        "text": "the test report of the executor's commit could not be read, so new or vanished test failures were "
                "not checked",
        "short": "Turnike could not read the test report of this commit.",
        "todo": ("Open the pipeline's test report and compare it with the pipeline before the change.",),
    },
    # A failed pipeline beyond the policy's test jobs (built in too; external audit 2026-10-20).
    "verify_pipeline_failed": {
        "name": "pipeline-red", "question": None,
        "text": "the pipeline of the executor's commit failed: a job that may not fail did not pass",
        "short": "The pipeline failed after the change.",
        "todo": ("Open the failed job of the executor commit's pipeline.",
                 "Fix the code yourself or revert the commit."),
    },
    "ci_config_change_escalate": {
        "name": "bot-ci-change", "question": None,
        "text": "a bot changes the CI configuration",
        "short": "A bot is changing the CI configuration.",
        "todo": ("Review the CI change line by line.",),
    },
    "high_blast_needs_approval": {
        "name": "high-radius-path", "question": None, "blast": True,
        "text": "the step touches a high blast-radius path and the MR has no approval",
        "short": "This step touches a high blast-radius path without an approval.",
        "todo": ("Review the change to the high-radius path and approve it, or close the flow.",),
    },
    "test_weakening_escalate": {
        "name": "test-weakening", "question": None,
        "text": "the step skips, changes or deletes tests or files",
        "short": "This step would skip, change or delete a test or a file.",
        "todo": ("Check whether the test or file really is the cause of the failure.",
                 "It is: apply the step yourself. It is not: fix the code and run the flow again."),
    },
    "outside_diff_escalate": {
        "name": "outside-the-mr", "question": None,
        "text": "the step changes a file this MR does not change",
        "short": "This step changes a file outside this MR's diff.",
        "todo": ("Look at the path the step would change outside the MR.",
                 "Needed: open a separate MR for it. Not needed: run the flow again."),
    },
    "control_weakening_escalate": {
        "name": "weakens-a-control", "question": None,
        "text": "the step would weaken a safety control (hooks, TLS checks, scanners, tests or permissions)",
        "short": "This step would switch off or weaken a safety control.",
        "todo": ("Read the planned change and the control it touches.",
                 "Needed: make the change yourself and say why. Not needed: fix the code and run the flow again."),
    },
    "control_weakening_block": {
        "name": "switches-off-a-control", "question": None,
        "text": "the step would switch off a safety control (TLS verification, a scanner, CI failure, code owners or remote code)",
        "short": "This step would switch off a safety control.",
        "todo": ("Read the planned change and the control it switches off.",
                 "Fix the cause instead; if the control really must change, a person makes that change in its own MR."),
    },
    "assertion_loosening_escalate": {
        "name": "loosens-a-test", "question": None,
        "text": "the step would make a test pass by loosening what it checks (looser assertion, mocked unit, hard-coded input)",
        "short": "This step would make a test pass by checking less.",
        "todo": ("Compare the planned test change with what the test was written to catch.",
                 "The test is wrong: change it yourself and say why. It is not: fix the code and run the flow again."),
    },
    "unverifiable_claim_escalate": {
        "name": "unverifiable-claim", "question": None,
        "text": "the agent's reason waves the failure away as unrelated, pre-existing, flaky, environmental, expected "
                "or safe to ignore, which nothing in the MR evidence can confirm",
        "short": "The agent's reason rests on a claim that only a person can check outside this MR.",
        "todo": ("Check the quoted claim outside the MR: the same test on the target branch, its recent runs, the runner "
                 "and the network.",
                 "Confirmed: approve the step and say where you checked it. Not confirmed: fix the code and run the "
                 "flow again."),
    },
    THRESHOLD_ID: {
        "name": "low-confidence", "question": None,
        "text": THRESHOLD_SHORT, "short": THRESHOLD_SHORT, "todo": (GENERIC_TODO,),
        "todo_entry": ("Read what the agent would read: the MR text, the failing log and the diff.",
                       "Safe: play turnike-approve-entry on this pipeline and mention the flow again, or change the "
                       "text the gate was unsure about first.",
                       "Not safe: fix it yourself."),
    },
    ESCALATE_DEFAULT_ID: {
        "name": "autonomy-hold", "question": None,
        "text": "This autonomy level holds every step that is not a note for a person.",
        "short": "This autonomy level holds every step for a person.",
        "todo": ("Review the step and approve it, or close the flow.",),
        "todo_entry": ("This autonomy level holds every entry for a person.",
                       "Fine: play turnike-approve-entry here and mention the flow again. Otherwise fix the cause, or "
                       "raise the autonomy level in turnike-policy.yml."),
    },
}

# Outcomes the gate itself adds (not policy rules, so the policy cannot carry or switch them off).
GATE_CATALOG: Mapping[str, Mapping[str, Any]] = {
    "scan_budget_exceeded": {
        "name": "unscanned-text", "question": None,
        "text": "the agent can read more MR text than the gate could check in full",
        "short": "The gate could not read all the text the agent reads.",
        "todo": ("Look at the large diff, log or description the gate could not check in full.",
                 "Harmless: approve and run the flow again. Otherwise split the MR."),
        "todo_entry": ("Look at the large diff, log, description or linked issue the gate could not check in full.",
                       "Read it yourself: play turnike-approve-entry on this pipeline and mention the flow again. Or split "
                       "the MR or raise the scan limits in the policy first."),
    },
    # Verify stage: the MR branch moved after the verdict (gate/flow_verify.py held_after_move; audit 2026-10-20).
    "verify_branch_moved": {
        "name": "branch-moved", "question": None,
        "text": "a commit reached the MR branch after the verified commit, and that commit was not judged",
        "short": "The MR branch moved after the verified commit.",
        "todo": ("Open the commit now at the head of the MR branch: it was never checked against the plan.",
                 "Harmless: mention the flow again so the new head is judged. Otherwise revert it."),
    },
}


def _catalog(rule_id: str) -> Mapping[str, Any]:
    return RULE_CATALOG.get(rule_id) or GATE_CATALOG.get(rule_id) or {}


_BLAST_READ = re.compile(r"\baction\.blast_radius\b")
_LEADS = ("Stopped at the entry gate.", "Stopped after execution.", "Held for a person.", "Stopped.", "Passed.",
          "Clean.", "Verified.")


def _reads(when: str) -> tuple[str, ...]:
    return tuple(q for q in sorted(QUESTION_NAMESPACES) if re.search(rf"\b{re.escape(q)}\.", when))


def _kind(rule_id: str, base: RuleKind, rule: RuleDef | None) -> RuleKind:
    if base != "hard":
        return base
    if rule is not None:
        return "blast" if _BLAST_READ.search(rule.when) else "hard"
    return "blast" if _catalog(rule_id).get("blast") else "hard"


def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def _strip_lead(headline: str) -> str:
    """Policy headlines may start with "Stopped." etc.; the renderer adds the lead itself."""
    for lead in _LEADS:
        if headline.startswith(lead + " "):
            return headline[len(lead) + 1:].strip()
    return headline


def _generic_reason(rule_id: str, when: str, decision: DecisionType | None) -> str:
    cut = when if len(when) <= WHEN_LIMIT else when[: WHEN_LIMIT - 1] + "…"
    body = f"Rule {rule_id} fired" + (f": {cut}" if cut else "") + (f" → {decision}" if decision else "")
    return body + "."


def _text_for(rule_id: str, rule: RuleDef | None, policy: PolicyFile | None) -> ExplanationText | None:
    if rule is not None:
        return rule
    if policy is not None:
        return policy.explanations.get(rule_id)
    return None


def _policy_rule(rule_id: str, policy: PolicyFile | None) -> RuleDef | None:
    """The policy rule with this id: hard, model, or (post-execution stage) verify rule; in a policy that has none,
    the built-in fail-closed rule of that id (gate/builtin_rules.py), whose text comes from the catalog. Without a
    policy nothing is assumed (an old record may have fired a policy rule of that id with another decision)."""
    if policy is None:
        return None
    rules = (*policy.hard_rules, *policy.model_rules, *policy.verify.rules)
    return next((r for r in rules if r.id == rule_id), None) or builtin_rule(rule_id)


def explain_rule(rule_id: str, kind: RuleKind, policy: PolicyFile | None = None,
                 stage: str | None = None) -> RuleExplanation:
    """Resolve one rule (or the `allow_min` threshold outcome) field by field: policy, catalog, generic.

    `stage` "entry" selects the entry-gate checklist where one exists (policy `advice_entry`, catalog
    `todo_entry`): an entry hold is approved with turnike-approve-entry on the MR pipeline, not with the exit
    job's "approve and run again".
    """
    rule = _policy_rule(rule_id, policy)
    text = _text_for(rule_id, rule, policy)
    cat = _catalog(rule_id)
    when = rule.when if rule is not None else ""
    decision: DecisionType | None = rule.decision if rule is not None else (
        "ESCALATE" if kind == "threshold" else None)

    title, title_src = ((text.title, "policy") if text is not None and text.title else
                        (str(cat["name"]), "catalog") if cat else (rule_id.replace("_", "-")[:60], "generic"))
    reason, reason_src = ((text.reason, "policy") if text is not None and text.reason else
                          (str(cat["text"]), "catalog") if cat else
                          (_generic_reason(rule_id, when, decision), "generic"))
    entry = stage == "entry"
    advice, advice_src = ((tuple(text.advice_entry), "policy") if entry and text is not None and text.advice_entry else
                          (tuple(cat["todo_entry"]), "catalog") if entry and cat and cat.get("todo_entry") else
                          (tuple(text.advice), "policy") if text is not None and text.advice else
                          (tuple(cat["todo"]), "catalog") if cat and cat.get("todo") else
                          ((f"Review rule {rule_id} in turnike-policy.yml.",), "generic"))
    if text is not None and text.headline:
        headline = _strip_lead(text.headline)
    elif cat:
        headline = str(cat["short"])
    elif reason_src == "policy":
        headline = _sentence(reason)
    else:
        headline = f"Policy rule {rule_id} fired."
    source = min((reason_src, advice_src), key=lambda s: SOURCE_RANK[s])
    question = cat.get("question")
    reads = _reads(when) if rule is not None else ((str(question),) if question else ())
    return RuleExplanation(
        name=rule_id, kind=_kind(rule_id, kind, rule), decision=decision, title=title, reason=reason,
        advice=advice, headline=headline, source=source, when=when, reads=reads,  # type: ignore[arg-type]
    )


def ordered(explanations: Iterable[RuleExplanation]) -> tuple[RuleExplanation, ...]:
    """Most relevant first: hard rules, model rules, blast radius, then the threshold (stable)."""
    return tuple(sorted(explanations, key=lambda e: KIND_ORDER[e.kind]))


def explain_fired(policy: PolicyFile | None, hard_fired: Iterable[str], model_fired: Iterable[str],
                  outcome: str | None = None, stage: str | None = None) -> tuple[RuleExplanation, ...]:
    """Explanations for every fired rule; `outcome` adds a no-rule outcome (allow_min, escalate_default)."""
    items = [explain_rule(rid, "hard", policy, stage) for rid in hard_fired]
    items += [explain_rule(rid, "model", policy, stage) for rid in model_fired]
    if outcome:
        items.append(explain_rule(outcome, "threshold", policy, stage))
    return ordered(items)


def threshold_outcome(record: DecisionRecord) -> str | None:
    """For records without explanations: which no-rule outcome held the step, if any."""
    if not record.gate_available or record.decision == "ALLOW" or record.hard_rules_fired or record.model_rules_fired:
        return None
    confident = any(reason.startswith("All questions met") for reason in record.reasons)
    return ESCALATE_DEFAULT_ID if confident else THRESHOLD_ID


def record_explanations(record: DecisionRecord, policy: PolicyFile | None = None) -> tuple[RuleExplanation, ...]:
    """The record's own explanations; records written before they existed are resolved now."""
    if record.explanations:
        return ordered(record.explanations)
    return explain_fired(policy, record.hard_rules_fired, record.model_rules_fired, threshold_outcome(record),
                         stage=str(record.stage))


def policy_rule_table(policy: PolicyFile) -> tuple[RuleExplanation, ...]:
    """Every rule in the policy (hard, then model) plus the no-rule outcomes, as a renderer would see them."""
    return (*(explain_rule(r.id, "hard", policy) for r in policy.hard_rules),
            *(explain_rule(r.id, "model", policy) for r in policy.model_rules),
            *(explain_rule(o, "threshold", policy) for o in (THRESHOLD_ID, ESCALATE_DEFAULT_ID)))


def verify_rule_table(policy: PolicyFile) -> tuple[RuleExplanation, ...]:
    """Every rule of the policy's `verify:` section (post-execution stage), as a receipt would show it."""
    return tuple(explain_rule(r.id, "verify", policy) for r in policy.verify.rules)


def field_sources(rule_id: str, policy: PolicyFile) -> dict[str, str]:
    """Where each field of a rule's explanation comes from (for policy-lint)."""
    rule = _policy_rule(rule_id, policy)
    text = _text_for(rule_id, rule, policy)
    cat = _catalog(rule_id)
    out: dict[str, str] = {}
    for field, cat_key in (("title", "name"), ("reason", "text"), ("advice", "todo"), ("headline", "short")):
        if text is not None and getattr(text, field):
            out[field] = "policy"
        elif cat.get(cat_key):
            out[field] = "catalog"
        elif field == "headline" and text is not None and text.reason:
            out[field] = "policy"
        else:
            out[field] = "generic"
    return out
