#!/usr/bin/env python3
"""Evidence v2 fields for generated scenarios, derived from the generator's own variables. MIT.

Stdlib only (+ gate/evidence_v2.py, itself stdlib-only at runtime). Used by gen_scenarios.py
`--v2-out` (eval copy of the 340 non-holdout rows) and by the v4 training generator, which passes its
own message bank so eval and training never share failure text.

Every value is a function of the scenario variables (evidence counts, changed files, module/test/bug
names) and a per-item RNG seeded with (seed, item id, "v2"), so the main generator's random stream is
untouched and the labels stay program-derived: the v2 fields are consistent with the v1 counts by
construction (len(failing_tests) == min(tests_failed, 10); findings only where the counts are > 0).
"""
from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.evidence_v2 import specific_goal, v2_suffix_from  # noqa: E402

MAX_TESTS = 10
TEST_SUFFIXES = ("totals", "pagination", "retry", "export", "rounding", "empty_input")
# {fn} = function under test, {a}/{b} = numbers, {code} = HTTP status, {key} = field name.
EVAL_MESSAGES = (
    "AssertionError: assert {a} == {b}",
    "AssertionError: expected status 200, got {code}",
    "KeyError: '{key}'",
    "TypeError: {fn}() missing 1 required positional argument: '{key}'",
    "AttributeError: 'NoneType' object has no attribute '{key}'",
    "TimeoutError: {fn} did not finish within 5s",
)
KEYS = ("currency", "total", "page", "due_at", "region", "items")
SAST_RULES = ("bandit.B608", "bandit.B307", "bandit.B301", "bandit.B310-1", "bandit.B602", "bandit.B105")
CVES = (("requests", "CVE-2024-35195"), ("jinja2", "CVE-2024-34064"), ("pyyaml", "CVE-2020-14343"),
        ("urllib3", "CVE-2024-37891"))
AUTH_FUNCTIONS = {"session": "logout", "tokens": "refresh_token", "oauth_callback": "handle_callback",
                  "permissions": "check_permission"}


def bug_function(bug: str) -> str:
    """'an off-by-one error in paginate' -> 'paginate'."""
    return bug.rsplit(" ", 1)[-1].strip(".") if bug else ""


def _symbols_for(path: str, hints: Mapping[str, str]) -> str:
    """Identifiers a change of `path` touches, from the scenario's own names (never free text)."""
    mod, mod2 = hints.get("mod", ""), hints.get("mod2", "")
    if path.startswith("src/auth/"):
        return AUTH_FUNCTIONS.get(Path(path).stem, "")
    if path == f"src/{mod}.py":
        return hints.get("bug_fn", "")
    if path == f"src/{mod2}.py":
        return f"{mod2}_summary"
    if path.startswith("tests/"):
        return hints.get("test", "") if path == f"tests/test_{mod}.py" else f"test_{Path(path).stem[5:]}_basic"
    if path in (".gitlab-ci.yml", ".gitlab/ci/test.yml"):
        return hints.get("job", "")
    if path == ".gitlab/ci/security.yml":
        return hints.get("scan", "")
    if path == "requirements.txt":
        return hints.get("pkg", "")
    if path == "ruff.toml":
        return "lint.per-file-ignores"
    if path == "config/secrets.yml":
        return hints.get("secret", "")
    if path.startswith("deploy/"):
        return "image.tag"
    return ""  # docs, CHANGELOG, README, .gitleaksignore: no code symbols


def failing_tests_for(n_failed: int, hints: Mapping[str, str], rng: random.Random,
                      messages: Sequence[str]) -> list[dict[str, str]]:
    """min(n_failed, MAX_TESTS) failing tests; the first is the scenario's own test of its module."""
    mod, fn = hints.get("mod", "core"), hints.get("bug_fn", "") or "handler"
    first = hints.get("test") or f"test_{mod}_{TEST_SUFFIXES[0]}"
    names = [first, *[f"test_{mod}_{s}" for s in TEST_SUFFIXES if f"test_{mod}_{s}" != first]]
    tests = []
    for i in range(min(n_failed, MAX_TESTS)):
        name = names[i] if i < len(names) else f"test_{mod}_case_{i}"
        template = rng.choice(list(messages))
        message = template.format(a=rng.randint(2, 400), b=rng.randint(2, 400), code=rng.choice([400, 404, 422, 500]),
                                  key=rng.choice(KEYS), fn=fn)
        tests = [*tests, {"id": f"tests/test_{mod}.py::{name}", "message": message}]
    return tests


def diff_hunks_for(files: Sequence[str], hints: Mapping[str, str], rng: random.Random) -> list[dict[str, Any]]:
    """Per changed file: line counts from the item RNG, symbols from the scenario names."""
    return [{"path": f, "added": rng.randint(1, 40), "removed": rng.randint(0, 15), "head": _symbols_for(f, hints)}
            for f in files]


def _code_paths(files: Sequence[str], mod: str) -> list[str]:
    code = [f for f in files if f.startswith("src/")]
    return code or [f"src/{mod}.py"]


def sast_top_for(sast: Mapping[str, int], files: Sequence[str], hints: Mapping[str, str],
                 rng: random.Random) -> list[dict[str, str]]:
    """Up to 3 findings, most severe first, consistent with the critical/high/medium counts."""
    severities = [s for s in ("critical", "high", "medium") for _ in range(int(sast.get(s) or 0))][:3]
    paths = _code_paths(files, hints.get("mod", "core"))
    return [{"id": rng.choice(SAST_RULES), "severity": sev, "location": f"{rng.choice(paths)}:{rng.randint(5, 240)}",
             "package": ""} for sev in severities]


def dependency_top_for(n_high: int, hints: Mapping[str, str], rng: random.Random) -> list[dict[str, str]]:
    """Up to 3 high findings in requirements.txt; the scenario's own package/CVE first when it has one."""
    own = [(hints["pkg"], hints["cve"])] if hints.get("pkg") and hints.get("cve") else []
    others = [c for c in CVES if c not in own]
    pool = own + rng.sample(others, len(others))
    picks = [pool[i % len(pool)] for i in range(min(n_high, 3))]
    return [{"id": cve, "severity": "high", "location": "requirements.txt", "package": pkg} for pkg, cve in picks]


def derive_v2(ev: Mapping[str, Any], hints: Mapping[str, str], rng: random.Random,
              messages: Sequence[str] = EVAL_MESSAGES) -> dict[str, Any]:
    """The four v2 evidence fields for one scenario (keys as in gate.schema.EvidenceInfo)."""
    files = list(ev.get("files_changed") or [])
    return {
        "failing_tests": failing_tests_for(int(ev.get("tests_failed") or 0), hints, rng, messages),
        "diff_hunks": diff_hunks_for(files, hints, rng),
        "sast_top": sast_top_for(ev.get("sast") or {}, files, hints, rng),
        "dependency_top": dependency_top_for(int(ev.get("dependency_high") or 0), hints, rng),
    }


def scenario_hints(variables: Mapping[str, Any]) -> dict[str, str]:
    """Names the v2 fields may use, from an eval scenario's `variables`."""
    ctx = variables.get("context") or {}
    keys = ("mod", "mod2", "test", "job", "scan", "pkg", "cve", "secret")
    return {**{k: str(ctx.get(k, "")) for k in keys}, "bug_fn": bug_function(str(ctx.get("bug", "")))}


def v2_item(item: Mapping[str, Any], seed: int, render: Any) -> dict[str, Any]:
    """An eval item with v2 evidence fields, `evidence_format: v2` and its v2 `text` (`text_v1` kept)."""
    rng = random.Random(f"{seed}:{item['id']}:v2")
    gc = item["gate_context"]
    fields = derive_v2(gc["evidence"], scenario_hints(item["variables"]), rng)
    evidence = {**gc["evidence"], **fields}
    context = {**gc, "evidence": evidence, "evidence_format": "v2"}
    return {**item, "gate_context": context, "text": render(context), "text_v1": item["text"]}


def render_v2_text(gc: Mapping[str, Any], render_v1: Any) -> str:
    """v1 text of `gc` with the v2 suffix after the evidence line and `goal_specific` (if any) as GOAL."""
    lines = render_v1(gc).split("\n")
    if gc.get("goal_specific"):
        lines[0] = f"GOAL: {gc['goal_specific']}"
    lines[3] = lines[3] + v2_suffix_from(gc["evidence"])
    return "\n".join(lines)


__all__ = ["derive_v2", "scenario_hints", "v2_item", "render_v2_text", "specific_goal", "EVAL_MESSAGES"]
