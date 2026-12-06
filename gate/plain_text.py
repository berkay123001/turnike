"""Plain-text rules for policy-authored explanation text (titles, reasons, advice, headlines).

Two layers, defence in depth:

* `check_plain` / `check_title` define plain text: one line, no control characters, no backticks,
  no HTML tags or entities (a plain '<' or '>' is fine), no Markdown links or URLs, no @-mentions and no leading "/" (a GitLab
  quick action). `clean_explanation_fields` applies them when turnike-policy.yml loads: a field that
  breaks them is dropped (the receipt falls back to built-in or generic text) and the problem is
  recorded, so bad receipt text can never stop the policy from loading or change a decision.
  `python -m gate policy-lint` reports those problems and exits 1.
* `defuse_mentions` is applied again by the MR-note renderers, so text that reaches a note from an
  older record or a hand-made JSON file cannot ping users either.
"""
from __future__ import annotations

import re
from typing import Any, Callable

TITLE_MAX = 60
REASON_MAX = 200
HEADLINE_MAX = 120
ADVICE_ITEM_MAX = 160
ADVICE_MAX_ITEMS = 3
ZWSP = "\u200b"

# C0/C1 controls (incl. newline and tab), zero-width and bidi-override characters.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]")
_MD_LINK = re.compile(r"\]\s*[(\[]")
_HTML_TAG = re.compile(r"<\s*[A-Za-z/!?]")
# Any "@" followed by a name character counts: GitLab also links "-@all", ".@all" or "é@all".
_MENTION = re.compile(r"@(?=[\w.-])")
_ENTITY = re.compile(r"&(#\w+|[A-Za-z]\w*);")
# Titles are shown inside the receipt's `rule-id title` code span (gate/note.py _SAFE_SPAN charset).
_TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.:\-]*")


def check_plain(value: str, field: str, limit: int) -> str:
    """Return `value` stripped, or raise ValueError when it is not one line of plain text."""
    text = str(value).strip()
    problems = []
    if not text:
        problems.append("is empty")
    if len(text) > limit:
        problems.append(f"is longer than {limit} characters")
    if _CONTROL.search(text):
        problems.append("contains a line break or control character")
    if "`" in text:
        problems.append("contains a backtick")
    if _HTML_TAG.search(text):
        problems.append("contains HTML")
    if _ENTITY.search(text):
        problems.append("contains an HTML entity")
    if _MD_LINK.search(text) or "://" in text:
        problems.append("contains a link")
    if _MENTION.search(text):
        problems.append("contains an @-mention")
    if text.startswith("/"):
        problems.append("starts with '/' (a GitLab quick action)")
    if problems:
        raise ValueError(f"{field} {', '.join(problems)}")
    return text


def check_title(value: str, field: str) -> str:
    """A title is plain text from a small charset, so it fits the receipt's rule code span."""
    text = check_plain(value, field, TITLE_MAX)
    if not _TITLE.fullmatch(text):
        raise ValueError(f"{field} may only use letters, digits, spaces and _ . : -")
    return text


def check_advice(items: Any, field: str) -> tuple[str, ...]:
    """1-3 checklist items, each one plain line."""
    if not isinstance(items, (list, tuple)) or not all(isinstance(item, str) for item in items):
        raise ValueError(f"{field} must be a list of strings")
    if not 1 <= len(items) <= ADVICE_MAX_ITEMS:
        raise ValueError(f"{field} must list 1 to {ADVICE_MAX_ITEMS} items")
    return tuple(check_plain(item, f"{field}[{i}]", ADVICE_ITEM_MAX) for i, item in enumerate(items))


def strip_controls(value: object) -> str:
    """One line: control characters become spaces, runs of whitespace collapse."""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", str("" if value is None else value))).strip()


def defuse_mentions(text: str) -> str:
    """Put a zero-width space after every mention-like '@' so GitLab does not notify anyone."""
    return _MENTION.sub("@" + ZWSP, text)


def _check_str(check: Callable[[str, str], str]) -> Callable[[Any, str], str]:
    def run(value: Any, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")
        return check(value, field)
    return run


FIELD_CHECKS: dict[str, Callable[[Any, str], Any]] = {
    "title": _check_str(check_title),
    "reason": _check_str(lambda v, f: check_plain(v, f, REASON_MAX)),
    "advice": check_advice,
    "advice_entry": check_advice,
    "headline": _check_str(lambda v, f: check_plain(v, f, HEADLINE_MAX)),
}


def clean_explanation_fields(data: dict[str, Any], label: str) -> dict[str, Any]:
    """Validated title/reason/advice/headline (invalid ones set to None) plus `text_errors`."""
    out: dict[str, Any] = {}
    errors: list[str] = []
    for field, check in FIELD_CHECKS.items():
        value = data.get(field)
        if value is None:
            out[field] = None
            continue
        try:
            out[field] = check(value, field)
        except ValueError as exc:
            out[field] = None
            errors.append(f"{label}: {exc}")
    out["text_errors"] = tuple(errors)
    return out
