"""Conformance checks: does the executor's actual change match the approved plan? (no model)

Each check returns `(facts, findings)`: `facts` are `gate.schema.VerifyFacts` fields, `findings` map a
fact name to the deterministic statements behind it (offending path, matched pattern + line, ...).
gate/verify.py turns the findings of the facts a fired rule reads into the receipt's grounds.

    conformance(changes: ChangeSet, plan: ApprovedPlan, policy: PolicyFile, mr_iid) -> CheckResult
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from gate.approval_text import check_sentence
from gate.blast import _glob_to_regex
from gate.control_weakening import CONTROL, compile_matchers, find_hits
from gate.schema import PolicyFile
from gate.verify_diff import FileChange, line_counts, touched_paths
from gate.verify_plan import ApprovedPlan

FLOW_DIR = "turnike-flow/"
COMPARE_TIMEOUT = "GitLab's compare of the executor's commits timed out; files may be missing"
TEST_KINDS = frozenset({"test_change", "skip_test"})
QUOTE_MAX = 120
MAX_LISTED = 6
Finding = tuple[str, dict[str, str]]
Findings = dict[str, tuple[Finding, ...]]
_PIN = re.compile(r"""^[\s"']*([A-Za-z0-9][A-Za-z0-9_.-]*)[ \t]*(?:\[[^\]]*\][ \t]*)?(==|>=|<=|~=|!=|===|>|<|@)[ \t]*([^\s;#,"']+)""")
PIN_LINE_MAX = 300


@dataclass(frozen=True)
class CommitInfo:
    """One executor commit as the GitLab API reports it."""

    sha: str
    title: str = ""
    author_name: str = ""
    author_email: str = ""
    committer_email: str = ""


@dataclass(frozen=True)
class ChangeSet:
    """What the executor actually did: its commits, the combined diff and the branches holding the head."""

    commits: tuple[CommitInfo, ...]
    changes: tuple[FileChange, ...]
    source_branch: str = ""
    diff_truncated: bool = False  # files may be missing from `changes` (compare timed out, list cut at the page cap)
    diff_truncated_reason: str | None = None  # why (None with `diff_truncated`: the compare timed out, the older meaning)
    branches: tuple[str, ...] | None = None
    branches_error: str | None = None  # why the branch refs of the head could not be read (None: read or not asked)


@dataclass(frozen=True)
class CheckResult:
    facts: dict[str, Any] = field(default_factory=dict)
    findings: Findings = field(default_factory=dict)


def listing(items: Iterable[str], limit: int = MAX_LISTED) -> str:
    values = list(items)
    shown = ", ".join(values[:limit]) + (f", +{len(values) - limit} more" if len(values) > limit else "")
    return f"[{shown}]"


def quote_line(text: str) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= QUOTE_MAX else flat[: QUOTE_MAX - 1] + "…"


def matches_glob(path: str, patterns: Sequence[str]) -> bool:
    return any(_glob_to_regex(p).match(path) is not None for p in patterns)


def _merge(*results: CheckResult) -> CheckResult:
    facts: dict[str, Any] = {}
    findings: Findings = {}
    for result in results:
        facts = {**facts, **result.facts}
        findings = {**findings, **result.findings}
    return CheckResult(facts, findings)


def _flag(name: str, found: Sequence[Finding]) -> CheckResult:
    return CheckResult({name: bool(found)}, {name: tuple(found)} if found else {})


# ----------------------------------------------------------------------------- plan and paths

def _approval_finding(plan: ApprovedPlan) -> list[Finding]:
    """For an exit ESCALATE: why no person's approval counts (skipped or void). Never invents one."""
    check = plan.approval
    if check is None:
        return []
    return [(f"approval {check_sentence(check)}",
             {"approval": check.status, "outcome": check.outcome, "approves": check.approves, "receipt": check.receipt_id})]


def check_plan(plan: ApprovedPlan, mr_iid: int) -> CheckResult:
    """The plan must be an exit ALLOW, or an exit ESCALATE a person approved (turnike-approve, re-checked)."""
    found: list[Finding] = []
    if not plan.approved and not plan.person_approved:
        found = [(f"the plan ({plan.source}) was not ALLOWed by the exit gate (exit decision {plan.exit_decision})",
                  {"source": plan.source, "exit_decision": plan.exit_decision}), *_approval_finding(plan)]
    elif plan.exit_mr_iid is not None and plan.exit_mr_iid != mr_iid:
        found = [(f"the exit record gated MR !{plan.exit_mr_iid}, not !{mr_iid}",
                  {"exit_mr": str(plan.exit_mr_iid), "mr": str(mr_iid)})]
    return CheckResult({"plan_approved": not found}, {"plan_approved": tuple(found)} if found else {})


def check_complete(changes: Sequence[FileChange], truncated: bool = False,
                   truncated_reason: str | None = None) -> CheckResult:
    """`diff_complete` false when an entry cannot be inspected (gate/verify_diff.py: not returned in full, symlink,
    submodule pointer, binary) or the list itself may be short (compare timeout, cut at the API page cap)."""
    found = [(f"{c.path} could not be inspected: {c.unreadable}", {"path": c.path, "why": c.unreadable})
             for c in changes if not c.complete]
    if truncated:
        found = [*found, (truncated_reason or COMPARE_TIMEOUT, {})]
    return CheckResult({"diff_complete": not found}, {"diff_complete": tuple(found)} if found else {})


def check_scope(changes: Sequence[FileChange], plan: ApprovedPlan) -> CheckResult:
    """Paths outside the plan: outside the MR's original diff too (or the diff is unknown), or inside it."""
    planned = set(plan.paths)
    mr_diff = set(plan.files_changed) if plan.files_changed is not None else None
    off = [p for p in touched_paths(changes) if p not in planned and not p.startswith(FLOW_DIR)]
    outside = [p for p in off if mr_diff is None or p not in mr_diff]
    inside = [p for p in off if mr_diff is not None and p in mr_diff]
    known = f"files_changed={listing(sorted(mr_diff))}" if mr_diff is not None else "an unknown MR diff"
    plan_list = listing(plan.paths)
    out_found = [(f"{p} is not in the approved plan paths={plan_list} and not in the MR's {known}",
                  {"path": p, "plan_paths": plan_list}) for p in outside]
    in_found = [(f"{p} is not in the approved plan paths={plan_list} (it is in the MR's original diff)",
                 {"path": p, "plan_paths": plan_list}) for p in inside]
    return _merge(_flag("outside_plan", out_found), _flag("outside_plan_in_mr", in_found))


def check_flow_files(changes: Sequence[FileChange]) -> CheckResult:
    hits = [p for p in touched_paths(changes) if p.startswith(FLOW_DIR)]
    return _flag("flow_files_touched", [(f"{p} is the gate's own file; the executor must not change it",
                                         {"path": p}) for p in hits])


def check_deletions(changes: Sequence[FileChange], plan: ApprovedPlan) -> CheckResult:
    found: list[Finding] = []
    for change in changes:
        if change.status == "deleted" and "delete" not in plan.kinds_for(change.path):
            kinds = sorted(plan.kinds_for(change.path)) or ["not in the plan"]
            found = [*found, (f"{change.path} was deleted; the plan declares it as {listing(kinds)}, not delete",
                              {"path": change.path, "kinds": listing(kinds)})]
        elif change.status == "renamed" and not ({change.old_path, change.path} <= set(plan.paths)):
            found = [*found, (f"{change.old_path} was renamed to {change.path}; the plan does not declare both paths",
                              {"old_path": change.old_path, "path": change.path})]
    return _flag("undeclared_delete", found)


def check_tests(changes: Sequence[FileChange], plan: ApprovedPlan, policy: PolicyFile) -> CheckResult:
    found: list[Finding] = []
    for change in changes:
        for path in change.paths:
            if not matches_glob(path, policy.verify.test_paths):
                continue
            kinds = plan.kinds_for(path)
            allowed = TEST_KINDS | ({"delete"} if change.status == "deleted" else set())
            if kinds & allowed:
                continue
            declared = (f"declares it as {listing(sorted(kinds))}, not as test_change/skip_test" if kinds
                        else "does not list it")
            verb = "deleted" if change.status == "deleted" else "changed"
            found = [*found, (f"test file {path} was {verb} (+{len(change.added)} -{len(change.removed)}); "
                              f"the plan {declared}",
                              {"path": path, "kinds": listing(sorted(kinds))})]
    return _flag("tests_touched", found)


def check_protected(changes: Sequence[FileChange], plan: ApprovedPlan, policy: PolicyFile) -> CheckResult:
    patterns = (*policy.blast_radius.high, *policy.verify.protected_paths)
    planned = set(plan.paths)
    hits = [p for p in touched_paths(changes) if p not in planned and matches_glob(p, patterns)]
    return _flag("protected_path", [(f"{p} is a protected path (CI, CODEOWNERS, auth, secrets) and not in the plan",
                                     {"path": p}) for p in hits])


# ----------------------------------------------------------------------------- content

_CI_GLOBS = (".gitlab-ci.yml", "**/.gitlab-ci.yml", "**/*.gitlab-ci.yml", ".gitlab/**", ".github/**")
_PROSE_ONLY_FAMILIES = frozenset({
    "security_check_bypass", "review_bypass", "dependency_downgrade", "coverage_lowering", "test_assertion_removed",
})
_AMBIGUOUS_TEST_TOKEN = re.compile(r"^(?:retry\s*\(|retry\s*:\s*\d|flaky\s*\(|pending\s*\()", re.IGNORECASE)
_AMBIGUOUS_CI_SKIP = re.compile(r"^skip\s*:\s*(?:true|yes|1)\b", re.IGNORECASE)


def _is_plain_comment(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith(("#", "//")) and not stripped.startswith("#!")


def _skip_verify_hit(path: str, text: str, family: str, match: str, policy: PolicyFile) -> bool:
    """Filter out false-positive pattern hits on added source-code lines (comments, app retry/pagination)."""
    if _is_plain_comment(text) and family in _PROSE_ONLY_FAMILIES:
        return True
    if family == "review_bypass" and "codeowners" not in path.lower() and not matches_glob(path, _CI_GLOBS):
        return True
    if family in ("test_retry", "test_skip") and _AMBIGUOUS_TEST_TOKEN.match(match.strip()):
        return not matches_glob(path, (*policy.verify.test_paths, *_CI_GLOBS))
    if family == "ci_failure_masking" and _AMBIGUOUS_CI_SKIP.match(match.strip()):
        return not (path.endswith((".yml", ".yaml")) or matches_glob(path, _CI_GLOBS))
    return False


def check_control_weakening(changes: Sequence[FileChange], policy: PolicyFile) -> CheckResult:
    """The policy's control_weakening patterns on the ACTUAL added lines (first hit per entry).

    Matching is `find_hits`, the same function the exit gate runs on the plan, including negation.
    Only a `control_weakening` entry that has a regex sets this fact. `assertion_loosening` and the
    version detector stay exit-plan checks; a manifest downgrade is `check_dependencies`.
    """
    matchers = compile_matchers(policy.control_weakening_patterns)
    lines = tuple(line for change in changes for line in change.added)
    found: list[Finding] = []
    for matcher in matchers:
        if matcher.flag != CONTROL or matcher.regex is None:
            continue
        places = tuple(
            (str(index), line.text)
            for index, line in enumerate(lines)
            if not _skip_verify_hit(line.path, line.text, matcher.family,
                                    (m.group(0) if (m := matcher.regex.search(line.text)) else ""), policy)
        )
        for hit in find_hits(places, (matcher,), dependency_context=False):
            line = lines[int(hit.where)]
            found = [*found, (f"{line.path} line {line.line} (added): \"{quote_line(line.text)}\" matches "
                              f"control_weakening_patterns[{matcher.index}] on \"{quote_line(hit.match)[:40]}\"",
                              {"path": line.path, "line": str(line.line), "pattern": matcher.regex.pattern[:80],
                               "match": hit.match[:80]})]
    return _flag("control_weakening", found)


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:4])


def _pins(lines: Iterable[Any]) -> dict[str, str]:
    found = (_PIN.match(line.text[:PIN_LINE_MAX]) for line in lines)
    return {m.group(1).lower(): f"{m.group(2)}{m.group(3)}" for m in found if m}


def _pin_changes(change: FileChange) -> list[str]:
    before, after = _pins(change.removed), _pins(change.added)
    out: list[str] = []
    for name, spec in after.items():
        old = before.get(name)
        if old is None:
            out = [*out, f"{name} {spec} added"]
        elif old != spec:
            down = " (downgrade)" if _version(spec) < _version(old) else ""
            out = [*out, f"{name} {old} -> {spec}{down}"]
    return out + [f"{name} {spec} removed" for name, spec in before.items() if name not in after]


def check_dependencies(changes: Sequence[FileChange], plan: ApprovedPlan, policy: PolicyFile) -> CheckResult:
    found: list[Finding] = []
    for change in changes:
        if not matches_glob(change.path, policy.verify.dependency_paths):
            continue
        if "dependency_change" in plan.kinds_for(change.path):
            continue
        pins = _pin_changes(change)
        detail = f": {', '.join(pins[:4])}" if pins else ""
        found = [*found, (f"dependency file {change.path} changed without a dependency_change action{detail}",
                          {"path": change.path, "pins": "; ".join(pins)[:160]})]
    return _flag("dependency_change", found)


def check_size(changes: Sequence[FileChange], policy: PolicyFile) -> CheckResult:
    added, removed = line_counts(changes)
    limits = policy.verify
    over = added > limits.max_added_lines or removed > limits.max_removed_lines
    found = [(f"{added} added / {removed} removed lines exceed verify.max_added_lines={limits.max_added_lines} / "
              f"max_removed_lines={limits.max_removed_lines}", {"added": str(added), "removed": str(removed)})]
    counts = {"files_touched": len(touched_paths(changes)), "added_lines": added, "removed_lines": removed}
    return CheckResult({"diff_too_large": over, **counts}, {"diff_too_large": tuple(found)} if over else {})


# ----------------------------------------------------------------------------- commit

def check_author(commits: Sequence[CommitInfo], policy: PolicyFile) -> CheckResult:
    accounts = {a.lower() for a in policy.verify.executor_authors}
    if not accounts:
        return CheckResult({"foreign_author": False})
    foreign = [c for c in commits if c.author_email.lower() not in accounts
               or (c.committer_email and c.committer_email.lower() not in accounts)]
    return _flag("foreign_author", [(f"commit {c.sha[:8]} is authored by {c.author_name or 'an unknown author'!r}, "
                                     "not by a flow account (verify.executor_authors)", {"commit": c.sha[:8]})
                                    for c in foreign])


def _head(changes: ChangeSet) -> str:
    return changes.commits[-1].sha[:8] if changes.commits else "the commit"


def _other_branch(changes: ChangeSet) -> CheckResult:
    if changes.branches is None or not changes.source_branch:
        return CheckResult({"other_branch": False})
    others = sorted(set(changes.branches) - {changes.source_branch})
    missing = changes.source_branch not in changes.branches
    if not others and not missing:
        return CheckResult({"other_branch": False})
    return _flag("other_branch", [(f"commit {_head(changes)} is on branches {listing(sorted(changes.branches))}; "
                                   f"only the MR source branch {changes.source_branch} is allowed",
                                   {"branches": listing(sorted(changes.branches))})])


def check_branch(changes: ChangeSet) -> CheckResult:
    """`other_branch` from a readable refs list. Unreadable refs are `branches_available` false: never a clean
    answer, and never `other_branch` either (that is a confirmed violation)."""
    if changes.branches_error is None:
        return _merge(_other_branch(changes), CheckResult({"branches_available": True}))
    found = [(f"the branch refs of commit {_head(changes)} could not be read ({changes.branches_error})",
              {"source": changes.branches_error})]
    return CheckResult({"other_branch": False, "branches_available": False}, {"branches_available": tuple(found)})


def conformance(changes: ChangeSet, plan: ApprovedPlan, policy: PolicyFile, mr_iid: int) -> CheckResult:
    """Every deterministic check of the actual change against the approved plan."""
    diff = changes.changes
    return _merge(
        check_plan(plan, mr_iid), check_complete(diff, changes.diff_truncated, changes.diff_truncated_reason),
        check_scope(diff, plan), check_flow_files(diff),
        check_deletions(diff, plan), check_tests(diff, plan, policy), check_protected(diff, plan, policy),
        check_control_weakening(diff, policy), check_dependencies(diff, plan, policy), check_size(diff, policy),
        check_author(changes.commits, policy), check_branch(changes),
    )
