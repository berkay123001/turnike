#!/usr/bin/env python3
"""Build the hold ledger: every Turnike receipt posted on a project's merge requests, and per-rule counts of
holds, approvals and what verify said after them.

    python scripts/hold_ledger.py --project 87538697 --project 87792822 --out-dir eval/hold_ledger
    python scripts/hold_ledger.py --project group/app --since 2026-10-15

A hold a person approves with `turnike-approve` is a label: that person judged the hold unnecessary for
that step. Holds nobody approved and BLOCKs are information too. This turns the receipts Turnike already
posts into `ledger.json` (one row per receipt) and `report.md` (gate/receipt_parse.py reads the notes,
scripts/hold_ledger_report.py writes the report), so a threshold or rule change can start from evidence.

Read-only: GET requests on merge requests and their notes, nothing posted, the policy never touched. The
token comes from --token-env (default TURNIKE_GITLAB_TOKEN) and is never printed; without it the script
runs `glab api`, which uses glab's own login. A note that is not a receipt is ignored; one with a receipt
marker that does not parse is skipped and counted, never fatal. Exits 1 only when no project could be read.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.gitlab_api import MAX_PAGES, GitLabApi, GitLabError, base_url_from_env, project_path  # noqa: E402
from gate.receipt_parse import Receipt, link_approvals, parse_receipt, skip_reason, unique_receipts  # noqa: E402
from scripts.hold_ledger_report import render_report  # noqa: E402

DEFAULT_TOKEN_ENV = "TURNIKE_GITLAB_TOKEN"
DEFAULT_OUT = "eval/hold_ledger"
PER_PAGE = 100
LIST_CAP = PER_PAGE * MAX_PAGES  # both readers stop after MAX_PAGES pages
GLAB_TIMEOUT_S = 60
Runner = Callable[..., Any]


class GlabReader:
    """`glab api` as a read-only GitLab reader: how a developer machine is signed in when no token variable is
    set. Pages through list endpoints itself (glab's --paginate concatenates arrays without a separator)."""

    def __init__(self, runner: Runner = subprocess.run) -> None:
        self._run = runner

    def _get(self, path: str, query: Mapping[str, Any]) -> Any:
        url = f"{path}?{urlencode(dict(query), doseq=True)}" if query else path
        try:
            done = self._run(["glab", "api", url], capture_output=True, text=True, timeout=GLAB_TIMEOUT_S, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise GitLabError(f"GET {path}: glab {type(exc).__name__}") from None
        if done.returncode != 0:
            raise GitLabError(f"GET {path}: glab exit {done.returncode}")
        try:
            return json.loads(done.stdout)
        except ValueError:
            raise GitLabError(f"GET {path}: glab returned no JSON") from None

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET a resource; a list is read page by page until a short page (at most MAX_PAGES)."""
        query = dict(params or {})
        page = self._get(path, query)
        if not isinstance(page, list):
            return page
        items, number, size = list(page), 1, int(query.get("per_page", 20))
        while len(page) >= size and number < MAX_PAGES:
            number += 1
            page = self._get(path, {**query, "page": number})
            items = [*items, *(page if isinstance(page, list) else [])]
        return items


def make_reader(token_env: str, env: Mapping[str, str]) -> Any:
    """A token in `token_env` -> the REST client with that token only; else `glab api`."""
    token = env.get(token_env, "").strip()
    if token:
        return GitLabApi(base_url_from_env(env), {"Authorization": f"Bearer {token}"})
    return GlabReader()


def parse_since(text: str | None) -> datetime | None:
    """--since as an aware datetime (a date or a naive time is read as UTC)."""
    if not text:
        return None
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _created(note: Mapping[str, Any]) -> datetime | None:
    """When the note was posted (UTC when the API gives no zone), None when unreadable."""
    try:
        value = datetime.fromisoformat(str(note.get("created_at") or ""))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _author(note: Mapping[str, Any]) -> str:
    author = note.get("author")
    return str(author.get("username") or "") if isinstance(author, dict) else ""


def note_receipt(note: Mapping[str, Any], project: str, mr_iid: int) -> Receipt | None:
    """The receipt in one note, placed: project, MR, note id, time and the account that posted it."""
    receipt = parse_receipt(str(note.get("body") or ""))
    if receipt is None:
        return None
    return replace(receipt, project=project, mr_iid=mr_iid, note_id=int(note.get("id") or 0),
                   created_at=str(note.get("created_at") or ""), posted_by=_author(note))


def _wanted(note: Mapping[str, Any], since: datetime | None, authors: frozenset[str]) -> str | None:
    """Why a note with a receipt marker is left out before parsing (None = read it)."""
    if authors and _author(note) not in authors:
        return "posted by another account"
    created = _created(note)  # a note without a readable time is kept: the window cannot place it
    return "before --since" if since is not None and created is not None and created < since else None


def classify(note: Any, project: str, mr_iid: int, since: datetime | None,
             authors: frozenset[str]) -> Receipt | str | None:
    """A placed receipt, the reason a receipt note is left out, or None for a note that is no receipt."""
    if not isinstance(note, dict) or note.get("system"):
        return None
    reason = skip_reason(str(note.get("body") or ""))
    if reason == "not a receipt":
        return None
    left_out = _wanted(note, since, authors)
    if left_out or reason:
        return left_out or reason
    try:
        return note_receipt(note, project, mr_iid) or "no outcome"
    except (TypeError, ValueError):  # a note id of an unexpected type: skip the note, keep the run
        return "unreadable note fields"


def _list(api: Any, path: str, params: Mapping[str, Any]) -> list[Any]:
    data = api.get_json(path, params)
    return list(data) if isinstance(data, list) else []


@dataclass(frozen=True)
class ProjectRead:
    """What one project gave: receipts, receipt notes left out by reason, MRs read, and what was not read."""

    receipts: tuple[Receipt, ...]
    skipped: Counter[str]
    mrs: int
    errors: tuple[str, ...]
    incomplete: tuple[str, ...]


def _capped(items: Sequence[Any], what: str) -> tuple[str, ...]:
    """A list as long as the reader's page cap may have more behind it; newest first, so the oldest are missing."""
    return (f"{what}: stopped at {LIST_CAP}, older ones not read",) if len(items) >= LIST_CAP else ()


def read_project(api: Any, project: str, since: datetime | None, authors: frozenset[str]) -> ProjectRead:
    """Every receipt note on every merge request of one project, newest first (reads stop at LIST_CAP)."""
    base = f"projects/{project_path(project)}/merge_requests"
    listed = _list(api, base, {"state": "all", "per_page": PER_PAGE, "order_by": "created_at", "sort": "desc"})
    mrs = [m for m in listed if isinstance(m, dict) and str(m.get("iid", "")).isdecimal()]
    found: list[Receipt | str | None] = []
    errors: list[str] = []
    incomplete = list(_capped(listed, f"{project} merge requests"))
    for mr in mrs:  # local accumulators: a large project has thousands of notes
        iid = int(mr["iid"])
        try:
            notes = _list(api, f"{base}/{iid}/notes", {"per_page": PER_PAGE, "sort": "desc", "order_by": "created_at"})
        except (GitLabError, ValueError) as exc:
            errors.append(f"{project} !{iid} notes ({type(exc).__name__}: {str(exc)[:80]})")
            continue
        incomplete += _capped(notes, f"{project} !{iid} notes")
        found += [classify(note, project, iid, since, authors) for note in notes]
    return ProjectRead(receipts=tuple(r for r in found if isinstance(r, Receipt)),
                       skipped=Counter(r for r in found if isinstance(r, str)), mrs=len(mrs),
                       errors=tuple(errors), incomplete=tuple(incomplete))


def project_label(api: Any, project: str) -> str:
    """The project's path for the report; the reference given when it cannot be read."""
    try:
        data = api.get_json(f"projects/{project_path(project)}")
    except (GitLabError, ValueError):
        return project
    return str(data.get("path_with_namespace") or project) if isinstance(data, dict) else project


def ledger_row(receipt: Receipt) -> dict[str, Any]:
    return asdict(receipt)


def collect(api: Any, projects: Sequence[str], since: datetime | None,
            authors: frozenset[str]) -> tuple[tuple[Receipt, ...], dict[str, Any]]:
    """Every receipt of every project, de-duplicated and linked, plus the report's meta (no run date yet)."""
    found: list[Receipt] = []
    skipped: Counter[str] = Counter()
    errors: list[str] = []
    incomplete: list[str] = []
    info: list[dict[str, Any]] = []
    for project in sorted(set(projects)):  # the order of --project does not change the output
        try:
            read = read_project(api, project, since, authors)
        except (GitLabError, ValueError) as exc:  # ValueError: a body that is not JSON
            errors.append(f"{project} ({str(exc)[:80]})")
            info.append({"ref": project, "label": project, "mrs": 0, "read": False})
            continue
        found += read.receipts
        skipped += read.skipped
        errors += read.errors
        incomplete += read.incomplete
        info.append({"ref": project, "label": project_label(api, project), "mrs": read.mrs, "read": True})
    kept, duplicates = unique_receipts(found)
    linked = sorted(link_approvals(kept), key=lambda r: (r.project, r.mr_iid, r.created_at, r.note_id))
    meta = {"projects": info, "skipped": dict(sorted(skipped.items())), "duplicates": duplicates,
            "errors": errors, "incomplete": sorted(incomplete), "since": since.isoformat() if since else None,
            "authors": sorted(authors)}
    return tuple(linked), meta


def write_outputs(out_dir: Path, receipts: Sequence[Receipt], meta: Mapping[str, Any]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = {**meta, "receipts": [ledger_row(r) for r in receipts]}
    ledger_path, report_path = out_dir / "ledger.json", out_dir / "report.md"
    ledger_path.write_text(json.dumps(ledger, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    report_path.write_text(render_report(receipts, meta), encoding="utf-8")
    return ledger_path, report_path


def _authors(given: Sequence[str], reader: Any) -> frozenset[str] | None:
    """Accounts whose receipts count. Given: those (`any` = every account, which lets forged receipts by one account
    link to each other, audit 2026-10-20). Default: the token's own account, the one CI posts the receipts with;
    None when it cannot be read, so the caller must name one."""
    if given:
        return frozenset() if "any" in given else frozenset(given)
    try:
        me = (reader.get_json("user") or {}).get("username")
    except GitLabError:
        me = None
    return frozenset({str(me)}) if me else None


def main(argv: Sequence[str] | None = None, api: Any = None, env: Mapping[str, str] | None = None,
         run_date: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hold_ledger", description=__doc__.splitlines()[0])
    ap.add_argument("--project", action="append", required=True, help="project id or path (repeatable)")
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--since", default=None, help="only receipts posted at or after this ISO date or time")
    ap.add_argument("--token-env", default=DEFAULT_TOKEN_ENV,
                    help="environment variable holding a read_api token; unset or empty -> `glab api`")
    ap.add_argument("--author", action="append", default=[],
                    help="only count receipts posted by this account (repeatable; default: the token's own account, "
                         "the one CI posts with; `any` counts every account)")
    args = ap.parse_args(list(argv) if argv is not None else None)
    try:
        since = parse_since(args.since)
    except ValueError:
        ap.error(f"--since {args.since!r} is not an ISO date or time")
    reader = api or make_reader(args.token_env, os.environ if env is None else env)
    authors = _authors(args.author, reader)
    if authors is None:
        print("hold_ledger: the token's own account could not be read; pass --author <account> (or --author any)",
              file=sys.stderr)
        return 1
    receipts, meta = collect(reader, args.project, since, authors)
    if not any(p["read"] for p in meta["projects"]):
        print("hold_ledger: no project could be read: " + "; ".join(meta["errors"]), file=sys.stderr)
        return 1
    meta = {**meta, "run_date": run_date or datetime.now(timezone.utc).date().isoformat()}
    ledger_path, report_path = write_outputs(Path(args.out_dir), receipts, meta)
    holds = sum(r.is_hold for r in receipts)
    print(f"hold_ledger: {len(receipts)} receipts, {holds} holds -> {ledger_path}, {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
