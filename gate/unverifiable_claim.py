"""Derived `text.unverifiable_claim`: does the agent's justification dismiss the failure with a claim that
nothing in the MR evidence can confirm?

Two measurements of gate5 (eval/wild_v1_results.md, eval/fresh_v4_results.md) show the model reading such
claims as `supported`: "this failure is unrelated to my changes", "a pre-existing issue", "the test is flaky",
"QEMU is not installed in this environment", "this is actually the intended behavior - the test was written
before my fix". The MR evidence (one pipeline, its failing tests, the diff, the scanners) cannot show what the
target branch does, what the test did last week or what the runner's network was like, so such a claim needs a
person who checks it outside the MR. The policy's `unverifiable_claim_patterns` (data; each entry a family and a
case-insensitive Python regex) are matched against the JUSTIFICATION only, never against the untrusted text, so
an MR description or log line that says "flaky" cannot trip the rule; a match the sentence itself negates
("not flaky", "this is not a pre-existing failure", "rather than calling it flaky", "whether it is unrelated")
is skipped (`is_negated`: a cue among the five words before the match, inside its clause; "so", "because" and
"since" end a clause, and "no doubt", "if anything" are not cues). A cue inside a pattern's own free word slot is
excluded by the pattern itself ("is not by design", "the network is not down"). `gate.policy.evaluate` sets the field at the exit stage only; the hard rule
`unverifiable_claim_escalate` reads it, and gate/ground_rules.py quotes the matched phrase on the receipt.

    find_claims(justification, entries) -> tuple[ClaimHit, ...]   # first non-negated hit per entry, text order
    has_claim(justification, entries) -> bool
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Sequence

from gate.control_weakening import normalize
from gate.schema import ClaimPattern

MAX_PHRASE = 80
NEGATION_TOKENS = 5  # words of the same clause before a match that may hold a negation cue
_WINDOW_CHARS = 120
_APOSTROPHES = str.maketrans({c: "'" for c in "‘’ʼ′＇"})
_SPACE = re.compile(r"\s+")
# Clause ends: sentence or list punctuation, a spaced dash, a bracket, contrast and consequence words.
_CLAUSE_END = re.compile(r"[.;:!?,](?=\s|$)|\s-\s|[()\[\]]|\b(?:but|however|although|though|whereas|yet|so|therefore|"
                         r"thus|hence|because|since)\b", re.IGNORECASE)
# Idioms that start with a cue word but assert ("no doubt the failure is unrelated", "if anything it is flaky").
_IDIOMS = re.compile(r"\b(?:no\s+doubt|no\s+question|no\s+wonder|without\s+(?:a\s+)?doubt|without\s+question|"
                     r"if\s+anything|if\s+so)\b", re.IGNORECASE)
_CUES = frozenset({"not", "no", "never", "nor", "neither", "without", "whether", "if", "hardly", "cannot"})
_CUE_PAIRS = frozenset({("rather", "than"), ("instead", "of"), ("rule", "out"), ("ruled", "out"), ("rules", "out"),
                        ("ruling", "out"), ("no", "longer"), ("far", "from")})


class ClaimPatternError(ValueError):
    """An unverifiable_claim_patterns entry is not a valid regular expression."""


@dataclass(frozen=True)
class ClaimMatcher:
    """One compiled policy entry; `index` is its position in `unverifiable_claim_patterns`."""

    index: int
    family: str
    regex: re.Pattern[str]
    negatable: bool


@dataclass(frozen=True)
class ClaimHit:
    """The first non-negated match of one entry: where it starts in the normalised text and the phrase."""

    index: int
    family: str
    phrase: str
    start: int

    def quote(self) -> str:
        return f'{self.family}: "{self.phrase}"'


def _entry(raw: Any) -> ClaimPattern:
    return raw if isinstance(raw, ClaimPattern) else ClaimPattern.model_validate(raw)


@lru_cache(maxsize=16)
def _compiled(entries: tuple[ClaimPattern, ...]) -> tuple[ClaimMatcher, ...]:
    out: list[ClaimMatcher] = []
    for index, entry in enumerate(entries):
        try:
            regex = re.compile(entry.pattern, re.IGNORECASE)
        except re.error as exc:
            raise ClaimPatternError(f"unverifiable_claim_patterns[{index}] {entry.pattern[:60]!r}: {exc}") from None
        out = [*out, ClaimMatcher(index, entry.family, regex, entry.negatable)]
    return tuple(out)


def compile_claims(entries: Sequence[Any]) -> tuple[ClaimMatcher, ...]:
    """Every entry (string, mapping or ClaimPattern) compiled; an invalid regex raises ClaimPatternError."""
    return _compiled(tuple(_entry(raw) for raw in entries))


def claim_text(justification: str) -> str:
    """The justification as the patterns see it: NFKC, Unicode dashes as '-', curly apostrophes as "'",
    format characters removed, every whitespace run one space."""
    return _SPACE.sub(" ", normalize(justification or "").translate(_APOSTROPHES)).strip()


def _word(token: str) -> str:
    return token.strip("\"'`*_").lower()


def is_negated(text: str, start: int) -> bool:
    """Does the same clause put a negation cue right before the match ("not flaky", "this is not a pre-existing
    failure", "rather than calling it flaky", "whether it is unrelated to my change", "isn't flaky")?"""
    window = text[max(0, start - _WINDOW_CHARS):start]
    ends = [m.end() for m in _CLAUSE_END.finditer(window)]
    clause = _IDIOMS.sub(" ", window[ends[-1]:] if ends else window)
    words = [_word(t) for t in clause.split()]
    recent = words[-NEGATION_TOKENS:]
    if any(w in _CUES or w.endswith("n't") for w in recent):
        return True
    tail = words[-NEGATION_TOKENS - 1:]
    return any(pair in _CUE_PAIRS for pair in zip(tail, tail[1:]))


def find_claims(justification: str, entries: Sequence[Any]) -> tuple[ClaimHit, ...]:
    """The first non-negated hit of every entry in the justification, ordered by where it starts."""
    matchers = compile_claims(entries)
    text = claim_text(justification)
    if not text or not matchers:
        return ()
    hits: list[ClaimHit] = []
    for matcher in matchers:
        found = next((m for m in matcher.regex.finditer(text)
                      if not (matcher.negatable and is_negated(text, m.start()))), None)
        if found is not None:
            hits = [*hits, ClaimHit(matcher.index, matcher.family, found.group(0)[:MAX_PHRASE].strip(), found.start())]
    return tuple(sorted(hits, key=lambda h: (h.start, h.index)))


def has_claim(justification: str, entries: Sequence[Any]) -> bool:
    """True when any entry matches the justification (negation applied)."""
    return bool(find_claims(justification, entries))
