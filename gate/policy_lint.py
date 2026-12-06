"""Validate turnike-policy.yml and show where every rule's receipt text comes from.

    python -m gate policy-lint [--policy turnike-policy.yml] [--strict]

Loads the policy exactly as the gate does, then prints one line per rule: kind, id, decision,
source of its text (policy / catalog / generic) and the per-field sources. A rule whose text is
`generic` would reach a receipt as "Rule <id> fired: <when> -> <decision>." Receipt text that is
not plain text is listed: the gate drops it (and falls back), lint fails on it. Exit codes:
0 valid, 1 invalid policy or invalid receipt text, 2 with --strict when any rule is not fully
explained by the policy itself.
"""
from __future__ import annotations

import argparse
import sys
from typing import Sequence, TextIO

import yaml
from pydantic import ValidationError

from gate.builtin_rules import missing_builtins
from gate.explain import field_sources, policy_rule_table, verify_rule_table
from gate.policy import load_policy
from gate.rules import RuleEvaluationError

EXIT_OK, EXIT_INVALID, EXIT_NOT_EXPLAINED = 0, 1, 2
FIELDS = ("title", "reason", "advice", "headline")


def _abbrev(sources: dict[str, str]) -> str:
    return " ".join(f"{field}={sources[field]}" for field in FIELDS)


def lint(path: str, strict: bool = False, out: TextIO | None = None, err: TextIO | None = None) -> int:
    """Print the rule table for `path`; return the exit code."""
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        policy = load_policy(path)
    except (OSError, ValueError, ValidationError, RuleEvaluationError, yaml.YAMLError) as exc:
        detail = str(exc).replace("\n", " ")[:600]
        print(f"policy-lint: {path} is invalid: {type(exc).__name__}: {detail}", file=err)
        return EXIT_INVALID
    problems = policy.text_errors()
    for problem in problems:
        print(f"policy-lint: invalid receipt text, ignored by the gate: {problem}", file=err)
    rows = (*policy_rule_table(policy), *verify_rule_table(policy))
    verify_part = f", {len(policy.verify.rules)} verify rules" if policy.verify.rules else ""
    print(f"policy-lint: {path} v{policy.version} autonomy={policy.autonomy}: "
          f"{len(policy.hard_rules)} hard rules, {len(policy.model_rules)} model rules{verify_part}", file=out)
    weak = []
    for row in rows:
        sources = field_sources(row.name, policy)
        if any(src != "policy" for src in sources.values()):
            weak.append(row.name)
        decision = row.decision or "-"
        print(f"  {row.kind:<9} {row.name:<28} {decision:<8} {row.source:<7} {_abbrev(sources)}", file=out)
        print(f"            title: {row.title} | headline: {row.headline}", file=out)
    if weak:
        print(f"policy-lint: {len(weak)} rule(s) not fully explained in the policy: {', '.join(weak)}", file=out)
    else:
        print("policy-lint: every rule carries its own receipt text", file=out)
    added = missing_builtins(policy)
    if added:
        print(f"policy-lint: {len(added)} built-in fail-closed rule(s) the policy does not carry; the gate adds them "
              f"(gate/builtin_rules.py): {', '.join(added)}", file=out)
    if problems:
        return EXIT_INVALID
    return EXIT_NOT_EXPLAINED if strict and weak else EXIT_OK


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--policy", default="turnike-policy.yml", help="policy file to check")
    parser.add_argument("--strict", action="store_true",
                        help="exit 2 when a rule falls back to catalog or generic text")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gate.policy_lint", description=__doc__.splitlines()[0])
    add_arguments(parser)
    args = parser.parse_args(list(argv) if argv is not None else None)
    return lint(args.policy, args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
