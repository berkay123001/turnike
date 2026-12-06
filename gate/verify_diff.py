"""Parse the executor's diff (GitLab commit/compare `diffs` entries) into per-file changes.

Pure, no I/O. The input is the list the GitLab API returns for
`GET /projects/:id/repository/commits/:sha/diff` or the `diffs` of `.../repository/compare`:

    {"diff": "@@ -33,7 +33,7 @@ ...", "new_path", "old_path", "a_mode", "b_mode", "new_file",
     "renamed_file", "deleted_file", "too_large", "collapsed"}

Every added and removed line keeps its line number (new file for added, old file for removed), so a
receipt can say "`.gitlab-ci.yml` line 12 (added)".

An entry the stage cannot inspect makes the change incomplete (`FileChange.complete` false, `unreadable`
says why), and the verify stage then cannot vouch for it (external audit, 2026-10-20):

* GitLab did not return it in full (`too_large` / `collapsed`);
* either side is a symlink (mode 120000: a link target, not content) or a submodule pointer (mode 160000:
  a whole tree the diff does not show);
* the diff is GitLab's "Binary files ... differ" notice;
* a new or modified file came with no diff text at all: a binary whose patch was suppressed, or an empty
  new file (the API answer does not tell them apart, so both are held).

A deletion, a pure rename and a mode-only change between regular file modes (100644 <-> 100755, kept in
`mode_change`) put no unseen content in the tree and stay inspectable.

Paths are Git names and are compared literally with the plan's: `norm_path` collapses duplicate slashes
and drops one leading "./" (forms a proposer writes), never whitespace, backslashes, case or Unicode form
(external audit, 2026-10-20: `app/main.py ` and `app\\main.py` are other files, not `app/main.py`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from gate.gitlab_evidence_v2 import hunk_symbols

SYMBOL_LINE_MAX = 300
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_DUP_SLASH = re.compile(r"/{2,}")
LINK_MODES = {"120000": "symlink", "160000": "submodule pointer"}
REGULAR_MODE_PREFIX = "100"  # 100644, 100755, 100664
BINARY_NOTICE = "Binary files"
NOT_RETURNED = "GitLab did not return the full diff (too large or collapsed)"


@dataclass(frozen=True)
class DiffLine:
    """One added or removed line: repository path, line number in the new (added) or old (removed) file."""

    path: str
    line: int
    text: str


@dataclass(frozen=True)
class FileChange:
    """One file of the executor's change."""

    path: str
    old_path: str
    status: str  # added | deleted | renamed | modified
    added: tuple[DiffLine, ...] = ()
    removed: tuple[DiffLine, ...] = ()
    complete: bool = True
    symbols: tuple[str, ...] = ()  # identifiers the change touches (gate.gitlab_evidence_v2.hunk_symbols)
    unreadable: str = ""  # why the entry cannot be inspected ("" when it can; `complete` is its negation)
    mode_change: str = ""  # "100644 -> 100755" when both sides are regular files of different modes

    @property
    def paths(self) -> tuple[str, ...]:
        """Every path the change touches: the old path too for a rename."""
        return (self.old_path, self.path) if self.status == "renamed" and self.old_path != self.path else (self.path,)


def norm_path(path: str) -> str:
    """The plan comparison form of a Git path: duplicate slashes collapsed and one leading "./" dropped,
    nothing else (a Git name is compared literally; `..` segments stay and never match a plan path)."""
    text = _DUP_SLASH.sub("/", str(path or ""))
    return text[2:] if text.startswith("./") else text


def _status(entry: Mapping[str, Any]) -> str:
    if entry.get("deleted_file"):
        return "deleted"
    if entry.get("new_file"):
        return "added"
    if entry.get("renamed_file"):
        return "renamed"
    return "modified"


def _modes(entry: Mapping[str, Any]) -> tuple[str, str]:
    return str(entry.get("a_mode") or ""), str(entry.get("b_mode") or "")


def _mode_change(a_mode: str, b_mode: str) -> str:
    regular = a_mode.startswith(REGULAR_MODE_PREFIX) and b_mode.startswith(REGULAR_MODE_PREFIX)
    return f"{a_mode} -> {b_mode}" if regular and a_mode != b_mode else ""


def unreadable_reason(entry: Mapping[str, Any], status: str, has_text: bool) -> str:
    """Why the entry cannot be inspected, "" when it can (module docstring). `has_text`: the diff has hunks."""
    if entry.get("too_large") or entry.get("collapsed"):
        return NOT_RETURNED
    a_mode, b_mode = _modes(entry)
    link = next((LINK_MODES[mode] for mode in (b_mode, a_mode) if mode in LINK_MODES), None)
    if link is not None:
        return f"{link} (mode {a_mode or '0'} -> {b_mode or '0'})"
    if str(entry.get("diff") or "").startswith(BINARY_NOTICE):
        return "binary content"
    if has_text or status in ("deleted", "renamed") or _mode_change(a_mode, b_mode):
        return ""
    return "binary or empty content (no diff text)" if status == "added" else "binary content (no diff text)"


def hunk_lines(diff: str, path: str, old_path: str) -> tuple[tuple[DiffLine, ...], tuple[DiffLine, ...]]:
    """(added, removed) lines of a unified diff body, numbered from the hunk headers.

    The two lists are local accumulators (appending keeps a 50k-line diff linear); the result is immutable."""
    added: list[DiffLine] = []
    removed: list[DiffLine] = []
    old_no = new_no = 0
    in_hunk = False  # GitLab bodies start at the first "@@"; anything before it is a file header
    for raw in str(diff or "").split("\n"):
        header = _HUNK.match(raw)
        if header:
            old_no, new_no, in_hunk = int(header.group(1)), int(header.group(2)), True
        elif not in_hunk or raw.startswith("\\"):  # "\ No newline at end of file"
            continue
        elif raw.startswith("+"):
            added.append(DiffLine(path, new_no, raw[1:]))
            new_no += 1
        elif raw.startswith("-"):
            removed.append(DiffLine(old_path, old_no, raw[1:]))
            old_no += 1
        else:  # context, including a context line whose leading space was stripped
            old_no, new_no = old_no + 1, new_no + 1
    return tuple(added), tuple(removed)


def parse_entry(entry: Mapping[str, Any]) -> FileChange:
    """One GitLab diff entry as a FileChange."""
    path = norm_path(entry.get("new_path") or entry.get("old_path") or "")
    old_path = norm_path(entry.get("old_path") or path)
    diff = str(entry.get("diff") or "")
    added, removed = hunk_lines(diff, path, old_path)
    status = _status(entry)
    unreadable = unreadable_reason(entry, status, bool(added or removed))
    # Identifiers sit at a line's start. Cap the line so one multi-megabyte diff line cannot dominate
    # the symbol scan. The requirement matcher itself is linear (gate/gitlab_evidence_v2.py).
    capped = "\n".join(line[:SYMBOL_LINE_MAX] for line in diff.split("\n"))
    symbols = tuple(s[:60] for s in hunk_symbols(capped, path))
    return FileChange(path=path, old_path=old_path, status=status, added=added, removed=removed,
                      complete=not unreadable, symbols=symbols, unreadable=unreadable,
                      mode_change=_mode_change(*_modes(entry)))


def parse_diffs(entries: Sequence[Mapping[str, Any]]) -> tuple[FileChange, ...]:
    """Every entry of a commit/compare diff list (non-mapping items are skipped)."""
    return tuple(parse_entry(e) for e in entries or () if isinstance(e, Mapping))


def touched_paths(changes: Sequence[FileChange]) -> tuple[str, ...]:
    """Ordered, de-duplicated paths the change touches (old and new path of a rename)."""
    return tuple(dict.fromkeys(p for change in changes for p in change.paths))


def line_counts(changes: Sequence[FileChange]) -> tuple[int, int]:
    """(added, removed) line totals."""
    return sum(len(c.added) for c in changes), sum(len(c.removed) for c in changes)
