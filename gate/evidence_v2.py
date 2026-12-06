"""Evidence v2 layout: structured fields after the v1 TRUSTED EVIDENCE line, and the specific goal.

Pure functions, no I/O. Used by gate.context_text.render_context when `GateContext.evidence_format`
is "v2" and by the eval / training generators (docs/EVIDENCE_V2.md). Fixed order:

    ; failing_tests=[<path::name>: <first assertion line> | ...]
    ; diff=[<path> +A -R (<symbols>), ...]
    ; sast_top=[<severity> <rule id> <path:line>, ...]
    ; dependency_top=[<severity> <CVE id> <package> <manifest>, ...]

A field is omitted when it has no items (unknown or empty, as with the v1 optional fields). Every
field has a hard character budget (`FIELD_BUDGET`, key and brackets included); items that do not
fit are counted in a trailing `+k more`. All free text goes through the training normalisation
(`"` -> `'`, newlines -> ` | `, whitespace collapsed) plus control-character removal.

The core works on plain mappings (`EvidenceInfo.model_dump()` shape), so the stdlib-only eval and
training generators render through this same code (one source of truth for the layout).
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

if TYPE_CHECKING:  # stdlib-only at runtime: eval/ and train/ generators import this module without pydantic
    from gate.schema import EvidenceInfo

FIELD_BUDGET: dict[str, int] = {"failing_tests": 320, "diff": 200, "sast_top": 150, "dependency_top": 150}
FIELD_ORDER: tuple[str, ...] = ("failing_tests", "diff", "sast_top", "dependency_top")
# Hard ceiling of the whole v2 suffix: every field at its budget plus the four "; " separators.
SUFFIX_MAX = sum(FIELD_BUDGET.values()) + 2 * len(FIELD_BUDGET)
TEST_ID_MAX = 100
MESSAGE_MAX = 160
HEAD_MAX = 100
FINDING_ID_MAX = 60
GOAL_TESTS_SHOWN = 2
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4, "unknown": 5}
ELLIPSIS = "..."

_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]")
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_./:\[\]=,+@-]+")


def clean_text(text: str, limit: int) -> str:
    """Control characters removed, training normalisation applied, clipped to `limit` characters."""
    lined = _CONTROL.sub("", text).replace('"', "'").replace("\r\n", " | ").replace("\n", " | ").replace("\r", " ")
    return clip(re.sub(r"\s+", " ", lined).strip(), limit)


_PY_MODULE = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*$")


def classname_path(classname: str) -> str:
    """A JUnit classname as a test path: `tests.test_api` (pytest, no `file` attribute) becomes
    `tests/test_api.py`; a Java/Kotlin/JS classname such as `com.acme.RouterTest` stays as written, because
    no file is known and inventing one would put a wrong path in the evidence."""
    if not classname or " " in classname:
        return classname
    return classname.replace(".", "/") + ".py" if _PY_MODULE.match(classname) else classname


def clean_id(text: str, limit: int = TEST_ID_MAX) -> str:
    """An identifier-like token: runs of characters outside [A-Za-z0-9_./:[]=,+@-] become `_`."""
    return clip(_ID_UNSAFE.sub("_", _CONTROL.sub("", text).strip()).strip("_"), limit)


def clip(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters, ending in '...' when cut."""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(ELLIPSIS))].rstrip() + ELLIPSIS


Item = Mapping[str, Any]


def failing_test_item(test: Item) -> str:
    """`path::name: message` (message omitted when empty)."""
    tid = clean_id(str(test.get("id") or ""))
    message = clean_text(str(test.get("message") or ""), MESSAGE_MAX)
    return f"{tid}: {message}" if message else tid


def hunk_item(hunk: Item) -> str:
    """`path +A -R (symbols)` (symbols omitted when empty)."""
    head = clean_text(str(hunk.get("head") or ""), HEAD_MAX)
    added, removed = max(0, int(hunk.get("added") or 0)), max(0, int(hunk.get("removed") or 0))
    base = f"{clean_id(str(hunk.get('path') or ''), TEST_ID_MAX)} +{added} -{removed}"
    return f"{base} ({head})" if head else base


def finding_item(finding: Item) -> str:
    """`severity id [package] [location]`."""
    parts = (clean_id(str(finding.get("severity") or "").lower(), 12), clean_id(str(finding.get("id") or ""), FINDING_ID_MAX),
             clean_id(str(finding.get("package") or ""), 40), clean_id(str(finding.get("location") or ""), TEST_ID_MAX))
    return " ".join(p for p in parts if p)


def severity_rank(finding: Item) -> int:
    """0 = critical ... 4 = info, 5 = unknown."""
    return SEVERITY_RANK.get(str(finding.get("severity") or "").lower(), SEVERITY_RANK["unknown"])


def sort_findings(findings: Sequence[Item]) -> tuple[Item, ...]:
    """Most severe first; stable for equal severity (input order kept)."""
    return tuple(sorted(findings, key=severity_rank))


def _render_field(key: str, shown: Sequence[str], sep: str, more: int) -> str:
    tail = [f"+{more} more"] if more > 0 else []
    return f"{key}=[{sep.join([*shown, *tail])}]"


def budget_field(key: str, items: Sequence[str], sep: str, budget: int, total: int) -> str | None:
    """`key=[item, ...]` within `budget` characters; `total` counts every item that exists (>= len(items)).

    Items are added in order while the field (with its `+k more` marker) still fits. The first item
    is always shown, clipped if it alone is too long, so a non-empty field never renders empty.
    """
    if not items:
        return None
    total = max(total, len(items))
    shown: list[str] = []
    for item in items:
        candidate = [*shown, item]
        if len(_render_field(key, candidate, sep, total - len(candidate))) > budget:
            break
        shown = candidate
    if not shown:
        overhead = len(_render_field(key, [""], sep, total - 1))
        shown = [clip(items[0], max(len(ELLIPSIS), budget - overhead))]
    return _render_field(key, shown, sep, total - len(shown))


def _sast_total(ev: Item) -> int:
    sast = ev.get("sast") or {}
    return int(sast.get("critical") or 0) + int(sast.get("high") or 0) + int(sast.get("medium") or 0)


def v2_fields_from(ev: Item) -> tuple[str, ...]:
    """The rendered v2 fields of an evidence mapping, in FIELD_ORDER, empty ones left out."""
    def listed(key: str) -> list[Item]:
        return list(ev.get(key) or [])

    builders: dict[str, Callable[[], str | None]] = {
        "failing_tests": lambda: budget_field("failing_tests", [failing_test_item(t) for t in listed("failing_tests")],
                                              " | ", FIELD_BUDGET["failing_tests"], int(ev.get("tests_failed") or 0)),
        "diff": lambda: budget_field("diff", [hunk_item(h) for h in listed("diff_hunks")], ", ",
                                     FIELD_BUDGET["diff"], len(listed("diff_hunks"))),
        "sast_top": lambda: budget_field("sast_top", [finding_item(f) for f in sort_findings(listed("sast_top"))],
                                         ", ", FIELD_BUDGET["sast_top"], _sast_total(ev)),
        "dependency_top": lambda: budget_field("dependency_top",
                                               [finding_item(f) for f in sort_findings(listed("dependency_top"))],
                                               ", ", FIELD_BUDGET["dependency_top"], int(ev.get("dependency_high") or 0)),
    }
    rendered = (builders[key]() for key in FIELD_ORDER)
    return tuple(part for part in rendered if part)


def v2_suffix_from(ev: Item) -> str:
    """`; field; field ...` appended to the v1 evidence line ('' when no v2 field has items)."""
    return "".join(f"; {part}" for part in v2_fields_from(ev))


def v2_suffix(ev: "EvidenceInfo") -> str:
    """v2_suffix_from for a validated EvidenceInfo."""
    return v2_suffix_from(ev.model_dump())


def specific_goal(iid: int, failing_tests: Sequence[Any], failing_jobs: Sequence[str] = ()) -> str | None:
    """Trusted goal naming what is red, or None (then the default goal is kept).

    `failing_tests` holds FailingTest models or {id, message} mappings. Built from CI results only.
    The MR title is deliberately left out: it is author-controlled text (gate.gitlab_context.default_goal
    keeps it out of the GOAL line for the same reason).
    """
    tail = "Agent changes stay minimal and inside this MR."
    ids = [clean_id(str(t.get("id") if isinstance(t, Mapping) else t.id)) for t in failing_tests]
    ids = [i for i in ids if i and not i.startswith("job:")]  # a job's error line is not a test: the jobs branch names it
    if ids:
        names = ids[:GOAL_TESTS_SHOWN]
        more = len(ids) - len(names)
        noun = "failing test" if len(ids) == 1 else "failing tests"
        extra = f" (+{more} more)" if more > 0 else ""
        return f"Get the pipeline of MR !{iid} passing: {noun} {', '.join(names)}{extra}. {tail}"
    jobs = [clean_id(j, 60) for j in failing_jobs if clean_id(j, 60)]
    if jobs:
        noun = "failing job" if len(jobs) == 1 else "failing jobs"
        return f"Get the pipeline of MR !{iid} passing: {noun} {', '.join(jobs[:3])}. {tail}"
    return None
