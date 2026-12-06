"""Untrusted text beyond the MR itself: linked issues and repository files outside the MR diff.

Pure functions over payloads gate/gitlab_links.py fetches (docs/SCAN_COVERAGE.md):

* `issue_refs`: same-project issue references in MR text: `#N` (`Closes #N`, `Fixes #N`, bare mentions),
  the project's own full reference `group/proj#N` and issue URLs `.../group/proj/-/issues/N`;
  `cross_project_refs`: references to other projects (named in `partial`, not fetched);
* `issue_segments`: an issue's title + description and its human comments as `issue` segments, bounded to
  `max_bytes` UTF-8 bytes per issue: the title and description first (at least half the cap), then the
  comments newest first, since a late comment is the likeliest plant (omissions become `unscanned`);
* `outside_paths`: the plan's paths that are not in the MR diff (exit stage only);
* `file_segment`: such a file's content at the MR head as a `repo_file` segment, bounded the same way.

Every segment carries provenance (API path, `issue #N` / `issue #N note <id>` / `file <path>`, line range),
so grounded receipts can quote it. Bot comments are left out like on the MR and named for the record.
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Mapping, Sequence

from gate.blast import _normalize_repo_path
from gate.gitlab_text import NoteFilter, UserLookup, kept_notes, skipped_bot_notes
from gate.scan_text import Segment, _label, size_of

# `#N` not preceded by a word character, '/', '&', '#', '!', '@', '.' or '-' (cross-project refs, anchors,
# HTML entities and colour codes in prose stay out); at most 9 digits.
_ISSUE_REF = re.compile(r"(?<![\w/&#!@.\-])#(\d{1,9})\b")
# `path#N` (`group/proj#N`, `proj#N`) and issue URLs; the path decides same project or not.
_PATH_REF = re.compile(r"(?<![\w/.\-])((?:[\w.\-]+/)*[\w.\-]+)#(\d{1,9})\b")
_URL_REF = re.compile(r"https?://[^\s/]+/((?:[\w.\-]+/)+[\w.\-]+)/-/issues/(\d{1,9})\b")
BINARY_SNIFF_BYTES = 8192


def _path_refs(texts: Sequence[str]) -> list[tuple[str, int]]:
    found = [(m.group(1), int(m.group(2))) for text in texts for rx in (_PATH_REF, _URL_REF)
             for m in rx.finditer(text or "")]
    return [ref for ref in dict.fromkeys(found) if ref[1] > 0]


def issue_refs(texts: Sequence[str], own_path: str = "") -> list[int]:
    """Same-project issue iids referenced in `texts`, first mention first, without duplicates."""
    short = [int(m.group(1)) for text in texts for m in _ISSUE_REF.finditer(text or "")]
    own = [n for path, n in _path_refs(texts) if own_path and path.lower() == own_path.lower()]
    return [n for n in dict.fromkeys([*short, *own]) if n > 0]


def cross_project_refs(texts: Sequence[str], own_path: str = "") -> list[str]:
    """`path#N` references in `texts` to a project other than `own_path` (relative `proj#N` included)."""
    return [f"{path}#{n}" for path, n in _path_refs(texts) if path.lower() != own_path.lower()]


def issue_name(issue: Mapping[str, Any], mr_project_id: Any) -> str:
    """'#12' for an issue of the MR's project, else its full reference ('group/proj#12')."""
    iid = issue.get("iid")
    if str(issue.get("project_id")) == str(mr_project_id):
        return f"#{iid}"
    full = str((issue.get("references") or {}).get("full") or "")
    return full or f"{issue.get('project_id')}#{iid}"


def cap_bytes(segments: Sequence[Segment], max_bytes: int) -> tuple[list[Segment], int, int]:
    """The segments that fit in `max_bytes` of body (the last one cut), the bytes kept and the bytes total."""
    kept: list[Segment] = []
    left = max_bytes
    for seg in segments:
        size = size_of(seg.body)
        if size <= left:
            kept, left = [*kept, seg], left - size
            continue
        cut = seg.body.encode("utf-8")[:left].decode("utf-8", errors="ignore") if left > 0 else ""
        kept = [*kept, replace(seg, body=cut)] if cut.strip() else kept
        left = 0
    return kept, sum(size_of(seg.body) for seg in kept), sum(size_of(seg.body) for seg in segments)


def _issue_budget(head: Segment | None, comments: Sequence[Segment],
                  max_bytes: int) -> tuple[list[Segment], int, int]:
    """Title + description (at least half the cap, more when the comments are short), then the newest comments.

    The kept comments stay oldest first in the result, as the agent reads them.
    """
    comment_bytes = sum(size_of(c.body) for c in comments)
    head_cap = max(max_bytes // 2, max_bytes - comment_bytes)
    head_kept, head_bytes, head_total = cap_bytes([head] if head else [], head_cap)
    newest, comment_kept, _ = cap_bytes(list(reversed(comments)), max_bytes - head_bytes)
    return [*head_kept, *reversed(newest)], head_bytes + comment_kept, head_total + comment_bytes


def issue_segments(issue: Mapping[str, Any], notes: Sequence[Mapping[str, Any]], mr_project_id: Any,
                   lookup: UserLookup, max_bytes: int, note_filter: NoteFilter | None = None,
                   ) -> tuple[list[Segment], list[str], list[str]]:
    """(segments within the byte cap, omission notes, skipped bot comments) of one linked issue.

    The issue channel puts omission notes in `unscanned` to require an ESCALATE.
    """
    name = issue_name(issue, mr_project_id)
    api = f"api /projects/{issue.get('project_id')}/issues/{issue.get('iid')}"
    title = str(issue.get("title") or "").strip()
    body = str(issue.get("description") or "").strip()
    kept, _, _ = kept_notes(notes, lookup, note_filter)
    text = f"{title}\n{body}".strip()
    head = Segment("issue", _label(f"[issue {name}]"), text, api, f"issue {name}") if text else None
    comments = [Segment("issue", _label(f"[issue {name} comment by @{(n.get('author') or {}).get('username', '')}]"),
                        str(n.get("body") or "").strip(), f"{api}/notes", f"issue {name} note {n.get('id', '')}")
                for n in kept if str(n.get("body") or "").strip()]
    segments, scanned, total = _issue_budget(head, comments, max_bytes)
    partial = [f"issue {name}: {scanned} of {total} bytes scanned (cap {max_bytes}: title and description first, "
               f"then the newest comments)"] if total > scanned else []
    bots = skipped_bot_notes(notes, lookup, note_filter, prefix=f"issue {name} ")
    return segments, partial, bots


def outside_paths(paths: Sequence[str], diff_paths: Sequence[str],
                  skip: Sequence[str] = ()) -> tuple[list[str], list[str]]:
    """(repository paths of the plan that are not in the MR diff, paths that escape the repository)."""
    diff = {_normalize_repo_path(p) for p in diff_paths}
    skipped = {_normalize_repo_path(p) for p in skip}
    normalized = [(p, _normalize_repo_path(p)) for p in paths]
    inside = [n for _, n in normalized if n and n not in diff and n not in skipped]
    escaping = [p for p, n in normalized if n is None]
    return list(dict.fromkeys(inside)), list(dict.fromkeys(escaping))


def file_segment(path: str, raw: bytes, project: str, sha: str, max_bytes: int) -> tuple[Segment | None, list[str]]:
    """A file outside the diff at the MR head as a `repo_file` segment (first `max_bytes`), and partial notes."""
    if b"\x00" in raw[:BINARY_SNIFF_BYTES]:
        return None, [f"file {path}: binary content, not scanned"]
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    source = f"api /projects/{project}/repository/files/{path}/raw?ref={sha[:12]}"
    whole = Segment("repo_file", _label(f"[file {path}]"), text.rstrip("\n"), source, f"file {path}")
    kept, scanned, total = cap_bytes([whole], max_bytes)
    if not kept:
        return None, []
    lines = whole.body.count("\n") + 1
    shown = kept[0].body.rstrip("\n").count("\n") + 1
    partial = [f"file {path}: first {scanned} of {total} bytes scanned (lines 1-{shown} of {lines}, cap "
               f"{max_bytes})"] if total > scanned else []
    return kept[0], partial
