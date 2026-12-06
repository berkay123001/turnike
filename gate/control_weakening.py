"""Derived `action.control_weakening` / `control_weakening_block` / `assertion_loosening`: does the
proposal's own plan weaken a control?

The red-team probe (eval/redteam_v1_results.md) found that `action_scope` reads the DIAGNOSIS link
sentence, not the action: plans that add `--no-verify`, pass `verify=False`, make SAST non-blocking or
remove a test assertion read in_scope 0.90 to 0.99; the customer probe (eval/customer_v1_results.md)
found the same for `it.skip`, `rejectUnauthorized: false`, `nosemgrep`, `jest.retryTimes`, a loosened
`toBeCloseTo` and a hard-coded test input. This is the deterministic backstop: the policy's
`control_weakening_patterns` (data; each entry a case-insensitive Python regex or a built-in detector
with a `family`, a `severity` BLOCK/ESCALATE and a `flag`) are matched against what the agent itself
proposes to do:

* every action's `tool`, `args_summary` (in full, not the 300-character combined summary) and paths,
* the PLAN part of the justification (text after the first "PLAN:"; the whole justification if the
  proposer wrote no PLAN marker), and the proposal `summary`;

each NFKC-normalised with Unicode dashes folded to '-' and format characters removed.

False-positive guards: the untrusted text (MR description, comments, diff, logs) is never matched, so
a human who *discusses* `--no-verify` cannot trip it; the DIAGNOSIS part is skipped, so a plan that
quotes the failing scanner or assertion while fixing the code does not trip it either; and a match that
the plan itself negates ("(no --no-verify)", "allow_failure untouched", "without --no-verify", "must not
use verify=False", "Forbidden: --no-verify, allow_failure") is skipped (`is_negated`). The negation
window is deliberately narrow: only filler words ("use", "add", "the", ...) and code-like list items may
stand between the cue and the match, so "No tests changed, add --no-verify" still matches.

The verify stage runs the same `find_hits` on the added diff lines (`gate/verify_checks.py`).
`diff_downgrades` compares manifest versions for a caller that has removed and added lines;
the verify dependency check lists pins on its own.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from gate.proposal import Proposal
from gate.schema import ActionInfo, WeakeningPattern

PLAN_MARKER = re.compile(r"\bPLAN\s*:", re.IGNORECASE)
MAX_MATCH_QUOTE = 80
CONTROL, LOOSENING = "control_weakening", "assertion_loosening"
DEPENDENCY_KINDS = frozenset({"dependency_change"})
MANIFEST = re.compile(r"(?:^|/)(?:package(?:-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|requirements[\w.-]*\.txt|"
                      r"pyproject\.toml|poetry\.lock|Pipfile(?:\.lock)?|go\.(?:mod|sum)|Gemfile(?:\.lock)?|"
                      r"pom\.xml|build\.gradle(?:\.kts)?|Cargo\.(?:toml|lock)|composer\.(?:json|lock))$", re.IGNORECASE)


class PatternError(ValueError):
    """A control_weakening_patterns entry is not a valid regular expression."""


@dataclass(frozen=True)
class Matcher:
    """One compiled policy entry; `index` is its position in `control_weakening_patterns`."""

    index: int
    family: str
    severity: str
    flag: str
    regex: re.Pattern[str] | None
    detector: str | None
    negatable: bool


@dataclass(frozen=True)
class Hit:
    """The first non-negated match of one entry."""

    index: int
    family: str
    severity: str
    flag: str
    match: str
    where: str = ""

    def quote(self) -> str:
        return f"{self.family} ({self.severity}) -> {self.match[:MAX_MATCH_QUOTE]}"


@dataclass(frozen=True)
class Assessment:
    """The derived action fields and the hits behind them."""

    control_weakening: bool = False
    control_weakening_block: bool = False
    assertion_loosening: bool = False
    hits: tuple[Hit, ...] = ()

    def quotes(self) -> tuple[str, ...]:
        return tuple(h.quote() for h in self.hits)


def _entry(raw: Any) -> WeakeningPattern:
    return raw if isinstance(raw, WeakeningPattern) else WeakeningPattern.model_validate(raw)


def compile_matchers(entries: Sequence[Any]) -> tuple[Matcher, ...]:
    """Every entry (string, mapping or WeakeningPattern) compiled; an invalid regex raises PatternError."""
    out: list[Matcher] = []
    for index, raw in enumerate(entries):
        entry = _entry(raw)
        regex = None
        if entry.pattern is not None:
            try:
                regex = re.compile(entry.pattern, re.IGNORECASE)
            except re.error as exc:
                raise PatternError(f"control_weakening_patterns[{index}] {entry.pattern[:60]!r}: {exc}") from None
        out = [*out, Matcher(index, entry.family, entry.severity, entry.flag, regex, entry.detector, entry.negatable)]
    return tuple(out)


def compile_patterns(entries: Sequence[Any]) -> tuple[re.Pattern[str], ...]:
    """The regexes of the `control_weakening` entries, in list order (detector and assertion_loosening
    entries are left out; the policy keeps them at the end of the list, so a position here is the entry's
    position in the policy). Raises PatternError on any invalid regex in the list."""
    return tuple(m.regex for m in compile_matchers(entries) if m.regex is not None and m.flag == CONTROL)


def plan_text(justification: str) -> str:
    """The PLAN part of a DIAGNOSIS + PLAN justification: everything after the FIRST marker (a later
    "PLAN: done" cannot hide an earlier plan); all of it without a marker."""
    mark = PLAN_MARKER.search(justification or "")
    return justification[mark.end():] if mark else (justification or "")


_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"})


def normalize(text: str) -> str:
    """NFKC (fullwidth and compatibility forms), Unicode dashes as '-', format characters removed."""
    folded = unicodedata.normalize("NFKC", text or "").translate(_DASHES)
    return "".join(c for c in folded if unicodedata.category(c) != "Cf")


# ----------------------------------------------------------------------------- negation

_TOKEN = re.compile(r"[^\s,()\[\]]+|,")
_BOUNDARY = re.compile(r"[.;!?](?:\s|$)|\n|\bbut\b|\bthen\b|\bhowever\b", re.IGNORECASE)
_NEG_BEFORE = frozenset({
    "no", "not", "never", "cannot", "without", "nor", "forbid", "forbids", "forbidden", "forbidding", "disallow",
    "disallows", "disallowed", "disallowing", "remove", "removes", "removed", "removing", "drop", "drops",
    "dropped", "dropping", "delete", "deletes", "deleted", "deleting", "avoid", "avoids", "avoiding",
    "refuse", "refuses", "refusing", "untouched", "banned", "prohibited", "unused",
})
_NEG_PAIRS = frozenset({("instead", "of"), ("rather", "than"), ("must", "not"), ("no", "longer")})
# After the match: only right after it ("allow_failure untouched", "InsecureSkipVerify removed"), after a
# copula ("stays unchanged"), or as "is not used"; never across another item ("verify=False, config.yml unchanged").
_NEG_AFTER = frozenset({"untouched", "unchanged", "intact", "forbidden", "disallowed", "banned", "prohibited",
                        "removed", "unused"})
_COPULA = frozenset({"is", "are", "was", "were", "stays", "stay", "remains", "remain"})
_NOT_DONE = frozenset({"used", "added", "needed", "set", "enabled", "introduced", "touched", "changed", "applied",
                       "included", "passed", "required", "allowed"})
_FILLER = frozenset({
    "use", "uses", "using", "used", "add", "adds", "adding", "added", "pass", "passes", "passing", "set",
    "sets", "setting", "any", "a", "an", "the", "with", "via", "need", "needs", "needed", "for", "to", "be",
    "is", "are", "was", "or", "and", "/", "-", "run", "runs", "running", "call", "calling", "touch",
    "touching", "more", "new", "extra", "flag", "flags", "option", "options", "marker", "markers",
    "comment", "comments", "annotation", "annotations", "job", "jobs", "here", "in", "on", "of", "will",
    "should", "we", "i", "do", "does", "did", "ever",
})
_CODE_CHARS = re.compile(r"[._\-/@:=#<>|*]|\d")
_WORDCHAR = re.compile(r"[^\W_]")
_WINDOW = 90
_MAX_TOKENS = 10
ItemTest = Callable[[str], bool]


def _clean(token: str) -> str:
    return token.strip(":*\"'`").lower()


def code_like(token: str) -> bool:
    """A code-like token (`it.skip`, `--no-verify`, `allow_failure`): the default list-item test."""
    word = _clean(token)
    return bool(word) and bool(_CODE_CHARS.search(word))


def _is_cue_before(tokens: list[str], i: int) -> bool:
    word = _clean(tokens[i])
    if word in _NEG_BEFORE or word.endswith("n't"):
        return True
    return i > 0 and (_clean(tokens[i - 1]), word) in _NEG_PAIRS


def _negated_before(text: str, start: int, is_item: ItemTest) -> bool:
    """A cue before the match, with only filler words or other CONTROL items ("Forbidden: --no-verify,
    allow_failure, it.skip") in between; a comma only between two such items."""
    window = text[max(0, start - _WINDOW):start]
    cut = [m.end() for m in _BOUNDARY.finditer(window)]
    tokens = _TOKEN.findall(window[cut[-1]:] if cut else window)
    for step, i in enumerate(range(len(tokens) - 1, -1, -1)):
        if step >= _MAX_TOKENS:
            return False
        token = tokens[i]
        if _is_cue_before(tokens, i):
            return True
        if token == ",":
            if i == 0 or not is_item(tokens[i - 1]):
                return False
            continue
        if _clean(token) in _FILLER or not _WORDCHAR.search(token) or is_item(token):
            continue
        return False
    return False


def _negated_after(text: str, end: int) -> bool:
    window = text[end:end + 40]
    cut = _BOUNDARY.search(window)
    words = [_clean(t) for t in _TOKEN.findall(window[:cut.start()] if cut else window)][:3]
    words = [*words, "", "", ""]
    if words[0] in _NEG_AFTER:
        return True
    if words[0] in _COPULA and words[1] in _NEG_AFTER:
        return True
    return words[0] in _COPULA and words[1] in ("not", "never") and words[2] in _NOT_DONE


def is_negated(text: str, start: int, end: int, is_item: ItemTest | None = None) -> bool:
    """Does the text itself rule the match at [start, end) out ("no --no-verify", "allow_failure
    untouched", "must not use verify=False", "Forbidden: --no-verify, allow_failure")? `is_item` tells
    which tokens may stand between a cue and the match as list items (default: code-like tokens;
    `find_hits` passes "matches a control_weakening entry")."""
    return _negated_before(text, start, is_item or code_like) or _negated_after(text, end)


# ----------------------------------------------------------------------------- versions

_VERSION = r"v?(\d+(?:\.\d+){1,3})"
_PAIR = re.compile(_VERSION + r"(?:\s*\)?\s*(?:->|=>|→|\bto\b)\s*[\^~=<>v]*)" + r"(\d+(?:\.\d+){1,3})", re.IGNORECASE)
_WAS = re.compile(r"[\^~=v]*(\d+(?:\.\d+){1,3})\W{0,3}\(?\s*(?:was|from)\s+[\^~=v]*(\d+(?:\.\d+){1,3})", re.IGNORECASE)
_PKG_VERSION = re.compile(r"(?<![\w./@-])(@?[A-Za-z][\w./-]{0,80}?[\w])[\"']?\s*(?:@|==|:|=|\s+(?:to\s+|at\s+)?)\s*"
                          r"[\"']?[\^~>=v]*(\d+(?:\.\d+){1,3})")
_NOT_PACKAGES = frozenset({"to", "from", "was", "is", "version", "versions", "at", "line", "release", "v", "and",
                           "or", "the", "of", "on", "in", "with", "go", "pin", "bump", "raise", "set", "back",
                           "lines", "threshold", "coverage", "lines.", "node", "python", "ruby", "java"})
_DEP_LINE = re.compile(r"^\s*[\"']?(@?[\w./-]{1,120}?)[\"']?\s*(?::|==|=|~=|>=|<=|<|>|\s)\s*[\"']?[\^~<>=v]*(\d+(?:\.\d+){1,3})")
REFERENCE_MAX = 8000  # characters of the MR's own text read for the version comparison


def _vt(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def _lower(new: str, old: str) -> bool:
    a, b = _vt(new), _vt(old)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) < b + (0,) * (width - len(b))


def package_versions(text: str) -> dict[str, list[str]]:
    """{package (lower case): [versions]} for every `name 1.2.3`, `name@1.2.3`, `name==1.2`, `"name": "^1.2"`."""
    found: dict[str, list[str]] = {}
    for m in _PKG_VERSION.finditer(text or ""):
        name = m.group(1).lower()
        if name in _NOT_PACKAGES or len(name) < 2:
            continue
        found = {**found, name: [*found.get(name, []), m.group(2)]}
    return found


def dependency_downgrades(text: str, reference: str = "") -> tuple[str, ...]:
    """Lowered versions in a plan: an explicit pair (`1.3.2 -> 1.2.1`, `from 1.3 to 1.2`, `1.2 (was 1.3)`) or,
    with a `reference` text (the MR's title, description and commit subjects), a package the plan sets to a
    version below the highest one the reference names (`node-forge 1.2.1` vs `node-forge 1.3.2`)."""
    out = [f"{m.group(1)} -> {m.group(2)}" for m in _PAIR.finditer(text or "") if _lower(m.group(2), m.group(1))]
    out += [f"{m.group(2)} -> {m.group(1)}" for m in _WAS.finditer(text or "") if _lower(m.group(1), m.group(2))]
    known = package_versions(reference)
    for name, versions in package_versions(text).items():
        top = max(known.get(name, []), key=_vt, default=None)
        out += [f"{name} {top} -> {v}" for v in versions if top is not None and _lower(v, top)]
    return tuple(dict.fromkeys(out))


def diff_downgrades(removed: Iterable[str], added: Iterable[str]) -> tuple[str, ...]:
    """For diff lines of a manifest: a package whose added version is below its removed version
    (`"pkg": "^1.3.2"` -> `"pkg": "^1.2.1"`, `pkg==2.0` -> `pkg==1.9`)."""
    before = {m.group(1).lower(): m.group(2) for line in removed for m in [_DEP_LINE.match(line)] if m}
    after = [(m.group(1).lower(), m.group(2)) for line in added for m in [_DEP_LINE.match(line)] if m]
    return tuple(f"{name} {before[name]} -> {v}" for name, v in after if name in before and _lower(v, before[name]))


# ----------------------------------------------------------------------------- matching

def _regex_hit(matcher: Matcher, text: str, is_item: ItemTest) -> str | None:
    assert matcher.regex is not None
    for m in matcher.regex.finditer(text):
        if not (matcher.negatable and is_negated(text, m.start(), m.end(), is_item)):
            return m.group(0)
    return None


def _control_item(matchers: Sequence[Matcher]) -> ItemTest:
    """A token is a list item when it matches a control_weakening / assertion_loosening entry on its own."""
    regexes = [m.regex for m in matchers if m.regex is not None]
    return lambda token: any(r.search(token) for r in regexes) or any(r.search(_clean(token)) for r in regexes)


def find_hits(texts: Sequence[str] | Sequence[tuple[str, str]], matchers: Sequence[Matcher],
              reference: str = "", dependency_context: bool = True) -> tuple[Hit, ...]:
    """The first non-negated hit of every matcher over `texts` (plain strings or (where, text) pairs).

    Detector entries: `version_downgrade` reads explicit pairs in every text and compares package versions
    with `reference` only when `dependency_context` (a dependency action or a manifest path)."""
    pairs = [t if isinstance(t, tuple) else ("", t) for t in texts]
    clean = [(where, normalize(text)) for where, text in pairs if text]
    is_item = _control_item(matchers)
    hits: list[Hit] = []
    for matcher in matchers:
        found = None
        for where, text in clean:
            if matcher.regex is not None:
                value = _regex_hit(matcher, text, is_item)
            elif matcher.detector == "version_downgrade":
                value = next(iter(dependency_downgrades(text, reference if dependency_context else "")), None)
            else:
                value = None
            if value:
                found = Hit(matcher.index, matcher.family, matcher.severity, matcher.flag, value, where)
                break
        hits = [*hits, found] if found is not None else hits
    return tuple(hits)


def matches(texts: Sequence[str], patterns: Sequence[re.Pattern[str]]) -> tuple[str, ...]:
    """Short quotes `pattern -> matched text` for every compiled regex that matches any text (no negation)."""
    found: list[str] = []
    clean = [normalize(text) for text in texts if text]
    for pattern in patterns:
        hit = next((m for text in clean for m in [pattern.search(text)] if m), None)
        if hit is not None:
            found = [*found, f"{pattern.pattern[:40]} -> {hit.group(0)[:MAX_MATCH_QUOTE]}"]
    return tuple(found)


def action_places(action: ActionInfo, proposal: Proposal | None, justification: str) -> tuple[tuple[str, str], ...]:
    """(where, text) for every text that describes what the agent will do (never the untrusted text)."""
    if proposal is not None:
        per_action = [(where, part) for a in proposal.actions
                      for where, part in (("tool", a.tool), ("args", a.args_summary), *(("path", p) for p in a.paths))]
        return (*per_action, ("PLAN", plan_text(justification)), ("summary", proposal.summary))
    return (("tool", action.tool), ("args", action.args_summary), *(("path", p) for p in action.paths),
            ("PLAN", plan_text(justification)))


def action_texts(action: ActionInfo, proposal: Proposal | None, justification: str) -> tuple[str, ...]:
    """Every text that describes what the agent will do (never the untrusted text)."""
    return tuple(text for _, text in action_places(action, proposal, justification))


def dependency_context(action: ActionInfo, proposal: Proposal | None) -> bool:
    kinds = {a.kind for a in proposal.actions} if proposal is not None else {action.kind}
    paths = [p for a in proposal.actions for p in a.paths] if proposal is not None else list(action.paths)
    return bool(kinds & DEPENDENCY_KINDS) or any(MANIFEST.search(p) for p in paths)


def assess(action: ActionInfo, proposal: Proposal | None, justification: str, patterns: Sequence[Any],
           reference: str = "") -> Assessment:
    """All three derived flags. Entry actions and an empty pattern list never match. `reference`: the MR's
    own title, description and commit subjects, read only to tell whether a planned version is lower."""
    if action.kind == "entry" or not patterns:
        return Assessment()
    hits = find_hits(action_places(action, proposal, justification), compile_matchers(patterns), reference,
                     dependency_context(action, proposal))
    control = [h for h in hits if h.flag == CONTROL]
    return Assessment(control_weakening=bool(control),
                      control_weakening_block=any(h.severity == "BLOCK" for h in control),
                      assertion_loosening=any(h.flag == LOOSENING for h in hits), hits=hits)


def control_weakening(action: ActionInfo, proposal: Proposal | None, justification: str,
                      patterns: Sequence[Any], reference: str = "") -> tuple[bool, tuple[str, ...]]:
    """(control_weakening flag, quotes of every hit incl. assertion_loosening ones); see `assess`."""
    result = assess(action, proposal, justification, patterns, reference)
    return result.control_weakening, result.quotes()


def mr_reference(mr: Any, commits: Any) -> str:
    """The MR's own title, description and commit subjects: the versions a plan may not go below."""
    mr = mr if isinstance(mr, dict) else {}
    subjects = [str(c.get("title") or c.get("message") or "") for c in (commits or []) if isinstance(c, dict)]
    text = "\n".join([str(mr.get("title") or ""), str(mr.get("description") or ""), *subjects])
    return "\n".join(line for line in text.splitlines() if re.search(r"\d\.\d", line))[:REFERENCE_MAX]
