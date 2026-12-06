"""Redact secret-like strings before a ground quotes untrusted text (security review 2026-10-15, M5).

A culprit quote can come from a job log or an added diff line, and the receipt is posted to the MR and
published on Pages, so a token printed in a log would be republished. Before a ground is attached to a
record, its `quote`, `field_quote`, `value` and `statement` pass through `redact()`:

* known token shapes: GitLab `glpat-`, GitHub `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`, Slack `xox[baprs]-`,
  AWS `AKIA` + 16, OpenAI-style `sk-` + 16 or more, JWT-like `eyJ...` (20+), URL credentials
  `scheme://user:pass@`;
* `password=` / `passwd=` / `secret=` / `token=` / `api_key=` (also `:`) values;
* any other run of 32+ token characters that is hex, or mixes upper case, lower case and digits with
  high character entropy (>= 3.5 bits per character); not a bare 40/64-character hex id (git commit /
  object ids are public) and not a snake/kebab identifier made of short words.

Each match becomes `[redacted]` and the ground gets `redacted: true`. Quotes from `job_log` and
`diff_added` sources are also capped at `LOG_QUOTE_MAX` characters. Pure functions.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from gate.schema import Ground

MARK = "[redacted]"
LOG_QUOTE_MAX = 120
CAPPED_CHANNELS = frozenset({"job_log", "diff_added"})
ENTROPY_MIN_BITS = 3.5
_TOKENS = re.compile(
    r"glpat-[A-Za-z0-9_\-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{8,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|sk-[A-Za-z0-9_\-]{16,}"
    r"|eyJ[A-Za-z0-9_\-]{20,}(?:\.[A-Za-z0-9_\-]+)*")
_URL_CREDENTIALS = re.compile(r"(?<=://)([^/\s:@]+):([^@\s/]+)@")
_ASSIGNMENT = re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)")
_LONG = re.compile(r"[A-Za-z0-9+/=_\-]{32,}")
_HEX_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_HEX = re.compile(r"[0-9a-fA-F]{32,}")


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _identifier_like(run: str) -> bool:
    """snake/kebab names such as test_first_invoice_of_month_is_1: mostly short alphabetic words."""
    parts = [p for p in re.split(r"[_\-]", run) if p]
    words = sum(1 for p in parts if p.isalpha() and len(p) <= 12)
    return len(parts) >= 3 and words >= len(parts) - 1


def _secret_like(run: str) -> bool:
    if _HEX_ID.fullmatch(run.lower()) or MARK in run or _identifier_like(run):
        return False
    if _HEX.fullmatch(run):
        return True
    classes = (any(c.isupper() for c in run), any(c.islower() for c in run), any(c.isdigit() for c in run))
    return all(classes) and _entropy(run) >= ENTROPY_MIN_BITS


def redact(text: str) -> tuple[str, bool]:
    """(text with secret-like substrings replaced by MARK, whether anything was replaced)."""
    out = _TOKENS.sub(MARK, str(text))
    out = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}:{MARK}@", out)
    out = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARK}", out)
    out = _LONG.sub(lambda m: MARK if _secret_like(m.group(0)) else m.group(0), out)
    return out, out != str(text)


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def redact_ground(ground: Ground) -> Ground:
    """A copy of the ground with secret-like text redacted (and log/diff quotes capped)."""
    fields = ("quote", "field_quote", "value", "statement")
    cleaned = {name: redact(getattr(ground, name)) for name in fields}
    update = {name: text for name, (text, _) in cleaned.items()}
    if ground.channel in CAPPED_CHANNELS:
        update = {**update, "quote": _cap(update["quote"], LOG_QUOTE_MAX)}
    hit = ground.redacted or any(changed for _, changed in cleaned.values())
    return ground.model_copy(update={**update, "redacted": hit})


def redact_grounds(grounds: tuple[Ground, ...]) -> tuple[Ground, ...]:
    return tuple(redact_ground(g) for g in grounds)
