"""Network reads for the scan channels beyond the MR: linked issues and files outside the diff.

Read-only GETs through a `GitLabReader`; the results go into the fetch bundle and are turned into
segments by gate/scan_sources.py (docs/SCAN_COVERAGE.md). A resource that should be read but cannot be
(HTTP 403, 5xx, transport error) is listed as unscanned, so the gate ESCALATEs instead of skipping it; an
issue that does not exist (404) or a missing endpoint is noted as partial; a file the plan would create
(404 at the MR head) has nothing to read.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence
from urllib.parse import quote

from gate.gitlab_api import GitLabError, GitLabReader, project_path
from gate.scan_sources import cross_project_refs, issue_name, issue_refs

NOT_FOUND = 404
LOOKUPS_PER_ISSUE = 2   # GETs of text references allowed per readable issue (most resolve)
MAX_NAMED = 5           # issues named in one unscanned / partial entry
IssueKey = tuple[str, int]


def _get(reader: GitLabReader, path: str, params: Mapping[str, Any] | None = None) -> tuple[Any, int | None]:
    """(payload, None) or (None, HTTP status / 0 for a transport error)."""
    try:
        return reader.get_json(path, params), None
    except GitLabError as exc:
        return None, exc.status or 0


def _listed(reader: GitLabReader, path: str, what: str) -> tuple[list[Mapping[str, Any]], list[str], list[str]]:
    """Issues from a list endpoint: (issues, unscanned, partial).

    A failing list is unscanned even when text references can still be read: those references cannot
    establish that every linked issue was collected. A missing endpoint (404) remains partial.
    """
    data, status = _get(reader, path, {"per_page": 100})
    if status == NOT_FOUND:
        return [], [], [f"{what} endpoint not available (HTTP 404); text references still read"]
    if status is not None or not isinstance(data, list):
        note = f"{what} of the MR could not be listed (HTTP {status})"
        return [], [note], []
    return [i for i in data if isinstance(i, Mapping) and i.get("iid") is not None], [], []


def _merge(pairs: Sequence[tuple[IssueKey, Mapping[str, Any] | None]],
           ) -> list[tuple[IssueKey, Mapping[str, Any] | None]]:
    """First mention keeps its place; a payload from a list endpoint is kept (linear)."""
    payloads = {key: issue for key, issue in reversed(pairs) if issue is not None}
    return [(key, payloads.get(key)) for key in dict.fromkeys(key for key, _ in pairs)]


def _own_path(mr: Mapping[str, Any]) -> str:
    return str((mr.get("references") or {}).get("full") or "").split("!")[0]


def candidate_issues(reader: GitLabReader, proj: str, mr: Mapping[str, Any], texts: Sequence[str],
                     ) -> tuple[list[tuple[IssueKey, Mapping[str, Any] | None]], list[str], list[str]]:
    """Linked issues in reading order: closing issues, related issues, then same-project references in the MR
    title, description and `texts` (every non-system note, commit messages).

    Returns ([(key, issue payload or None when it still has to be fetched)], unscanned, partial). Cross-project
    references that neither list returned are named in partial (not fetched).
    """
    iid = int(mr["iid"])
    closes, u1, p1 = _listed(reader, f"projects/{proj}/merge_requests/{iid}/closes_issues", "closing issues")
    related, u2, p2 = _listed(reader, f"projects/{proj}/merge_requests/{iid}/related_issues", "related issues")
    own, own_path = str(mr.get("project_id") or ""), _own_path(mr)
    all_texts = [str(mr.get("title") or ""), str(mr.get("description") or ""), *texts]
    listed = [((str(i.get("project_id")), int(i["iid"])), i) for i in (*closes, *related)]
    refs = [((own, n), None) for n in issue_refs(all_texts, own_path)]
    seen = {str((i.get("references") or {}).get("full") or "") for i in (*closes, *related)}
    cross = [r for r in cross_project_refs(all_texts, own_path) if r not in seen]
    shown = ", ".join(cross[:MAX_NAMED]) + (f" (+{len(cross) - MAX_NAMED} more)" if len(cross) > MAX_NAMED else "")
    p3 = [f"cross-project issue references not fetched: {shown}"] if cross else []
    return _merge([*listed, *refs]), [*u1, *u2], [*p1, *p2, *p3]


def _key_name(key: IssueKey, own: str) -> str:
    return f"#{key[1]}" if key[0] == own else f"{key[0]}#{key[1]}"


def _issue_payload(reader: GitLabReader, proj: str, key: IssueKey,
                   issue: Mapping[str, Any] | None) -> tuple[Mapping[str, Any] | None, list[str], list[str]]:
    if issue is not None:
        return issue, [], []
    data, status = _get(reader, f"projects/{proj}/issues/{key[1]}")
    if status == NOT_FOUND:
        return None, [], [f"issue #{key[1]} is referenced but not found (or not visible to the gate token)"]
    if status is not None or not isinstance(data, Mapping):
        return None, [f"issue #{key[1]} could not be read (HTTP {status})"], []
    return data, [], []


def _issue_notes(reader: GitLabReader, project: str | int, issue: Mapping[str, Any], key: IssueKey,
                 mr_project_id: Any) -> tuple[list[Mapping[str, Any]], list[str]]:
    pid = project_path(issue.get("project_id") or project)
    notes, status = _get(reader, f"projects/{pid}/issues/{issue.get('iid', key[1])}/notes",
                         {"per_page": 100, "sort": "asc"})
    if status is not None or not isinstance(notes, list):
        return [], [f"comments of issue {issue_name(issue, mr_project_id)} could not be read (HTTP {status})"]
    return notes, []


def _left_out(rest: Sequence[tuple[IssueKey, Any]], own: str, why: str) -> list[str]:
    """One unscanned entry naming the linked issues that were not read (at most MAX_NAMED by name)."""
    if not rest:
        return []
    names = [_key_name(key, own) for key, _ in rest]
    shown = ", ".join(names[:MAX_NAMED]) + (f" (+{len(names) - MAX_NAMED} more)" if len(names) > MAX_NAMED else "")
    return [f"linked issues not scanned ({why}): {shown}"]


def fetch_linked_issues(reader: GitLabReader, project: str | int, mr: Mapping[str, Any], texts: Sequence[str],
                        max_issues: int) -> dict[str, Any]:
    """{"items": [{"issue", "notes"}], "unscanned": [...], "partial": [...]} for at most `max_issues` issues.

    Issues past `max_issues`, and references left once `LOOKUPS_PER_ISSUE * max_issues` lookups are spent
    (references that do not resolve), are not read and are listed as unscanned (the gate ESCALATEs): a flood
    of decoy references must neither push a payload issue out of the scan unnoticed nor cost unbounded calls.
    """
    proj, own = project_path(project), str(mr.get("project_id") or "")
    candidates, unscanned, partial = candidate_issues(reader, proj, mr, texts)
    items: list[dict[str, Any]] = []
    lookups = 0
    for index, (key, listed) in enumerate(candidates):
        if len(items) >= max_issues:
            return _done(items, [*unscanned, *_left_out(candidates[index:], own, f"more than {max_issues}")], partial)
        if lookups >= LOOKUPS_PER_ISSUE * max_issues:
            return _done(items, [*unscanned, *_left_out(candidates[index:], own, f"lookup limit {lookups}")], partial)
        lookups += 0 if listed is not None else 1
        issue, u, p = _issue_payload(reader, proj, key, listed)
        notes, n = _issue_notes(reader, project, issue, key, mr.get("project_id")) if issue is not None else ([], [])
        unscanned, partial = [*unscanned, *u, *n], [*partial, *p]
        items = [*items, {"issue": issue, "notes": notes}] if issue is not None else items
    return _done(items, unscanned, partial)


def _done(items: list[dict[str, Any]], unscanned: list[str], partial: list[str]) -> dict[str, Any]:
    return {"items": items, "unscanned": unscanned, "partial": partial}


def fetch_outside_files(reader: GitLabReader, project: str | int, sha: str, paths: Sequence[str],
                        max_files: int) -> dict[str, Any]:
    """{"sha", "files": {path: {"status": ok|missing|error, "raw"?, "http"?}}} for the first `max_files` paths."""
    proj = project_path(project)
    files: dict[str, Any] = {}
    for path in paths[:max_files]:
        try:
            raw = reader.get_bytes(f"projects/{proj}/repository/files/{quote(path, safe='')}/raw?ref={quote(sha)}")
            files = {**files, path: {"status": "ok", "raw": raw}}
        except GitLabError as exc:
            status = "missing" if exc.status == NOT_FOUND else "error"
            files = {**files, path: {"status": status, "http": exc.status or 0}}
    return {"sha": sha, "files": files}
