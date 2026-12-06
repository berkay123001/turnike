"""Language-neutral references in an agent's reason: test ids, paths, findings, packages, symbols.

The evidence-gap grounder (gate/ground_evidence.py) used to recognise pytest ids only, so a jest, Go,
RSpec or JUnit test named in the reason counted as "nothing" (eval/customer_v1_results.md, section 4).
`references(text)` returns (kind, text) pairs in a fixed kind order, each kind in order of appearance:

* `test_id`: `path::name`, `path::Class::name`, jest/mocha `describe › it` and `file.test.ts > name`,
  Go `TestX/sub`, RSpec `spec/x_spec.rb:42` and `describe "X" it "y"`, JUnit `Class#method` and
  `FooTest.method`;
* `path`: file paths with a directory, `file:line`, bare file names with a known extension;
* `finding`: CVE, GHSA, CWE, bandit (B104) and semgrep-style rule ids (`detect-non-literal-regexp`);
* `package`: `@scope/name`, `name@1.2.3`, `name==1.2.3`, and the name after "package"/"dependency";
* `test_name`: `test_*`, `*_test`/`*_spec`, snake_case names of three or more parts;
* `error`: `*Error` / `*Exception`;
* `symbol`, `number`, `acronym` (PRESENT_ONLY): code symbols (`convert()`, `createRefund`,
  `RefundsService`, `capture.remaining`), numbers (`1529.6`, `429`, dates) and upper-case words. They
  confirm a reason when the evidence has them; their absence is left to the claim check, because a
  diff summary does not list every symbol and a number alone is not a claim.

`present(ref, haystack)` is case-insensitive and separator-neutral (`rounds JPY to zero` matches
`rounds_JPY_to_zero`); a `path::name` id also counts when its name and its file name are both there.
"""
from __future__ import annotations

import re
from typing import NamedTuple

PRESENT_ONLY = frozenset({"symbol", "number", "acronym"})
_EXT = r"(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|go|rb|java|kt|kts|scala|cs|php|rs|swift|c|cc|cpp|h|hpp|ya?ml|json|toml|" \
       r"lock|cfg|ini|sh|md|xml|gradle|snap|sql|proto|tf)"
_NOT_FINDINGS = frozenset({"end-to-end", "up-to-date", "out-of-scope", "out-of-the-box", "day-to-day",
                           "one-of-two", "point-of-sale", "state-of-the-art", "follow-up-mr", "in-scope"})


class Reference(NamedTuple):
    kind: str
    text: str


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("test_id", re.compile(r"(?<![\w.@/-])(?:[\w.@-]+/)*[\w.@-]+\." + _EXT + r"(?:::[\w\[\]().,/ -]*?[\w\])])+(?=$|[\s,;'\"`)]|\.(?:\s|$))")),
    ("test_id", re.compile(r"(?:(?<![\w./-])[\w./-]+\.(?:test|spec)\.[jt]sx?|(?<!\w)[A-Z][\w]*(?:\s[A-Za-z][\w]*){0,3})\s*[›>]\s*"
                           r"[A-Za-z_][\w'-]*(?:\s[\w'-]+){0,8}")),
    ("test_id", re.compile(r"\bTest[A-Z0-9_]\w*(?:/[\w-]+)+")),
    ("test_id", re.compile(r"(?<![\w./-])(?:[\w.-]+/)*[\w.-]+_spec\.rb(?::\d+)?")),
    ("test_id", re.compile(r"\bdescribe\s+['\"]?[\w:#. -]{2,60}?['\"]?\s+it\s+['\"][^'\"\n]{2,80}['\"]")),
    ("test_id", re.compile(r"\b[A-Z][A-Za-z0-9]+#[a-z_]\w{2,}\b|\b[A-Z][A-Za-z0-9]*Tests?\.[a-z_]\w{2,}\b")),
    ("test_id", re.compile(r"\bTest[A-Z0-9_]\w*")),
    ("path", re.compile(r"(?<![\w.@/-])(?:[\w.@-]+/)*[\w.-]+\." + _EXT + r":\d+\b")),
    ("path", re.compile(r"(?<![\w.@/-])(?:[\w.@-]+/)+[\w.-]+\.\w{1,5}\b")),
    ("path", re.compile(r"(?<![\w./-])\.?[\w-]+(?:\.[\w-]+)*\." + _EXT + r"\b")),
    ("finding", re.compile(r"\b(?:CVE-\d{4}-\d{4,}|GHSA(?:-[0-9a-z]{4}){3}|CWE-\d+|B\d{3})\b", re.IGNORECASE)),
    ("package", re.compile(r"\b(?:package|dependency|library|module)\s+([a-z@][\w./-]*[\w])", re.IGNORECASE)),
    ("finding", re.compile(r"(?<![\w.-])[a-z][a-z0-9]*(?:[.-][a-z0-9]+){2,}\b")),
    ("package", re.compile(r"(?<![\w/])@[a-z0-9][\w.-]*/[\w.-]+|(?<![\w.-])[a-z][\w.-]*(?:@|==)\d+(?:\.\d+)+\b")),
    ("test_name", re.compile(r"\btest_\w+|\b\w+_(?:test|spec)\b")),
    ("test_name", re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+){2,}\b")),
    ("error", re.compile(r"\b\w+(?:Error|Exception)\b")),
    ("symbol", re.compile(r"(?<![\w.])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\(\)")),
    ("symbol", re.compile(r"\b[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+\b|\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b")),
    ("symbol", re.compile(r"(?<![\w.])[A-Za-z_]\w*\.[a-z_]\w{2,}(?:\.\w+)*\b|@[A-Z]\w+")),
    ("number", re.compile(r"\b\d{4}-\d{2}-\d{2}\b|(?<![\w.])-?\d+\.\d+(?!\w|\.\d)|(?<![\w.])\d{3,}(?!\w|\.\d)")),
    ("acronym", re.compile(r"\b(?!(?:PLAN|DIAGNOSIS|TODO|NOTE|FIXME)\b)[A-Z]{3,}\b")),
)
_GROUP_KINDS = {"package"}


def _finding_ok(text: str) -> bool:
    return text.lower() not in _NOT_FINDINGS and (len(text) >= 12 or not text[:1].isalpha() or text[:1].isupper()
                                                   or text.upper().startswith(("CVE", "CWE", "GHSA")))


def references(text: str) -> list[Reference]:
    """Checkable references, kind by kind (the order above), deduplicated; a reference inside an earlier,
    longer one is dropped (`src/a.ts` inside `src/a.ts::name`)."""
    found: list[Reference] = []
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text or ""):
            value = (match.group(1) if kind in _GROUP_KINDS and match.groups() and match.group(1) else match.group(0))
            value = value.strip().rstrip(".,;:")
            if not value or (kind == "finding" and not _finding_ok(value)):
                continue
            if kind == "finding" and re.fullmatch(r"[\w-]+\." + _EXT, value, re.IGNORECASE):
                continue
            if any(value == f.text or value in f.text for f in found):
                continue
            # a longer symbol of the same kind replaces the shorter one it contains (CreatePaymentDto.amount)
            found = [*(f for f in found if not (f.kind == kind and f.text in value)), Reference(kind, value)]
    return found


_SEP = re.compile(r"[^0-9a-z]+")


def normalize(text: str) -> str:
    """Lower case, every run of non-alphanumerics as one space, padded: ' rounds jpy to zero '."""
    return f" {_SEP.sub(' ', (text or '').lower()).strip()} "


def present(ref: Reference | str, haystack: str, haystack_norm: str | None = None) -> bool:
    """Is the reference in the evidence text? (case- and separator-insensitive)."""
    text = ref.text if isinstance(ref, Reference) else ref
    needle = text[4:] if text.startswith("job ") else text.strip("'")
    hay_norm = haystack_norm if haystack_norm is not None else normalize(haystack)
    if needle.lower() in haystack.lower():
        return True
    norm = normalize(needle)
    if norm.strip() and norm in hay_norm:
        return True
    if "::" in needle:
        path, _, name = needle.rpartition("::")
        base = path.rsplit("/", 1)[-1]
        return normalize(name) in hay_norm and normalize(base) in hay_norm
    for sep in ("›", ">"):
        if sep in needle:
            return normalize(needle.rsplit(sep, 1)[1]) in hay_norm
    return False
