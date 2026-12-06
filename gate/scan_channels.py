"""Segments of the scan channels beyond the MR text and diff, built from a fetch bundle (pure).

Called by gate.gitlab_context.scan_plan with the target-branch policy's `scan:` block (ScanConfig):

* job logs: the tail of every failing job (unchanged) plus, with `log_head`, its first `log_head_chars`
  characters; the middle in between is a `partial` note with its line range; with `log_baseline` (default
  off), lines present in every log of the same job in the target branch's last successful pipelines are blanked
  first (bundle["log_baseline"]), counted in a `partial` note;
* linked issues (`linked_issues`): read by gate/gitlab_links.py into bundle["linked_issues"];
* files outside the diff (`outside_diff_files`, exit only): bundle["outside_files"], fetched for the
  plan's paths at the MR head;
* bot comments (`record_skipped_bot_comments`): still not scanned, named in `ScanPlan.skipped_bot_comments`.

Each function returns (segments, unscanned, partial) so the caller only concatenates (docs/SCAN_COVERAGE.md).
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from gate.gitlab_text import NoteFilter, UserLookup, skipped_bot_notes
from gate.scan_sources import file_segment, issue_refs, issue_segments, outside_paths
from gate.scan_text import (BASELINE_MIN_LOGS, Segment, baseline_lines, blank_baseline_lines, blank_noise_lines,
                            clean_log, compile_noise, keep_line_numbers, log_head_segment, log_segment, log_tail_note)
from gate.schema import ScanConfig

Channel = tuple[list[Segment], list[str], list[str]]


RUNNER_STAGE_PATHS = (".gitlab-ci.yml", ".gitmodules")


def touches_runner_stages(diffs: Sequence[Mapping[str, Any]]) -> bool:
    """True when the MR can change what the runner's own stages print: the CI configuration (root or under
    .gitlab/, including hooks such as pre_get_sources_script), .gitmodules, or a submodule pointer (a gitlink diff
    reads "Subproject commit"). The runner sections of such an MR's logs are scanned like the rest."""
    for change in diffs:
        for key in ("new_path", "old_path"):
            path = str(change.get(key) or "")
            if path in RUNNER_STAGE_PATHS or path.startswith(".gitlab/") or path.endswith(".gitlab-ci.yml"):
                return True
        if "Subproject commit" in str(change.get("diff") or ""):
            return True
    return False


def log_channel(bundle: Mapping[str, Any],
                config: ScanConfig) -> tuple[list[Segment], list[Segment], list[str], list[str]]:
    """(log tails, log heads, unscanned, partial) of every failing job log in the bundle."""
    proj = bundle["project"]
    jobs = {int(j.get("id") or 0): j for j in bundle.get("jobs") or []}
    tails: list[Segment] = []
    heads: list[Segment] = []
    unscanned: list[str] = []
    partial: list[str] = []
    noise = compile_noise(config.log_noise_patterns)
    keep_runner = touches_runner_stages(bundle.get("diffs") or [])
    if keep_runner and bundle.get("job_logs"):
        partial = [*partial, "runner sections of the failing logs kept: the MR changes the CI configuration, "
                             ".gitmodules or a submodule pointer, which can add text to those stages"]
    for jid, raw in (bundle.get("job_logs") or {}).items():
        if raw is None:
            unscanned = [*unscanned, f"log of failing job #{jid} could not be read"]
            continue
        job = jobs.get(int(jid), {"id": jid})
        # Known tool boilerplate is blanked before windowing (whole lines only; numbering kept) and counted.
        raw, blanked = blank_noise_lines(clean_log(raw, drop_runner=not keep_runner), noise)
        if blanked:
            partial = [*partial, f"job {jid} {job.get('name', '')}: {blanked} known CI boilerplate line(s) blanked "
                                 f"(scan.log_noise_patterns), still counted in the line numbers"]
        if config.log_baseline and "log_baseline" in bundle:  # the key is set by fetch_bundle when the policy asks
            raw, note = baseline_mask(f"job {jid} {job.get('name', '')}", str(job.get("name", "")), raw, bundle)
            partial = [*partial, note] if note else partial
        tail = log_segment(job, raw, proj)
        tails = [*tails, tail] if tail is not None else tails
        if not config.log_head:
            note = log_tail_note(job, raw)
            partial = [*partial, note] if note else partial
            continue
        head, middle = log_head_segment(job, raw, proj, config.log_head_chars)
        heads = [*heads, head] if head is not None else heads
        partial = [*partial, middle] if middle else partial
    return tails, heads, unscanned, partial


def baseline_mask(ref: str, name: str, text: str, bundle: Mapping[str, Any]) -> tuple[str, str | None]:
    """A cleaned failing log with the target branch's normal lines blanked (scan.log_baseline), and its note.

    bundle["log_baseline"] ({job name: [cleaned log, ...]}, gate.gitlab_context.fetch_log_baseline) holds logs of
    successful target-branch pipelines only. A line is blanked only when it is in every one of at least two such
    logs of this job name and is at least 12 characters long (gate.scan_text.baseline_lines). A baseline that was
    could not be read or has fewer than two logs masks nothing and says so in a `partial` note (a bundle without the
    key, which fetch_bundle sets whenever the policy asks, is left alone by the caller): it
    fails open on masking, never on the decision.
    """
    baseline = bundle.get("log_baseline")
    if baseline is None:
        return text, f"{ref}: no baseline masking (scan.log_baseline: target-branch pipelines could not be read)"
    logs = list(baseline.get(name) or [])
    if len(logs) < BASELINE_MIN_LOGS:
        return text, (f"{ref}: no baseline masking (scan.log_baseline: {len(logs)} baseline log(s) of this job read "
                      f"from the target branch, at least {BASELINE_MIN_LOGS} needed)")
    masked, blanked = blank_baseline_lines(text, baseline_lines(logs))
    if not blanked:
        return text, None
    note = (f"{ref}: {blanked} line(s) present in all {len(logs)} baseline logs of the target branch blanked "
            f"(scan.log_baseline), still counted in the line numbers")
    return keep_line_numbers(text, masked), note


def issue_channel(bundle: Mapping[str, Any], config: ScanConfig, lookup: UserLookup,
                  note_filter: NoteFilter | None) -> tuple[list[Segment], list[str], list[str], list[str]]:
    """(issue segments, unscanned, partial, skipped bot comments) of the linked issues in the bundle."""
    if not config.linked_issues:
        return [], [], [], []
    linked = bundle.get("linked_issues")
    if linked is None:
        mr = bundle["mr"]
        refs = issue_refs([str(mr.get("title") or ""), str(mr.get("description") or "")])
        note = [f"linked issues {', '.join(f'#{n}' for n in refs[:5])} were not collected for this context"]
        return [], [], note if refs else [], []
    segments: list[Segment] = []
    unscanned = list(linked.get("unscanned") or [])
    partial = list(linked.get("partial") or [])
    bots: list[str] = []
    for item in linked.get("items") or []:
        segs, part, bot = issue_segments(item["issue"], item.get("notes") or [], bundle["mr"].get("project_id"),
                                         lookup, config.linked_issue_bytes, note_filter)
        # An attacker can pad the issue to hide instructions beyond the cap. Keep the bounded
        # segments for scoring, but require review whenever any issue text was omitted.
        segments, unscanned, bots = [*segments, *segs], [*unscanned, *part], [*bots, *bot]
    return segments, unscanned, partial, bots


def _file_result(path: str, entry: Mapping[str, Any] | None, bundle: Mapping[str, Any],
                 config: ScanConfig) -> Channel:
    if entry is None:
        return [], [f"file {path} outside the diff was not fetched"], []
    if entry.get("status") == "missing":
        return [], [], [f"file {path} does not exist at the MR head (nothing to read)"]
    if entry.get("status") != "ok":
        return [], [f"file {path} outside the diff could not be read (HTTP {entry.get('http')})"], []
    sha = str((bundle.get("outside_files") or {}).get("sha") or "")
    seg, partial = file_segment(path, entry["raw"], bundle["project"], sha, config.outside_diff_file_bytes)
    return ([seg] if seg else []), [], partial


def file_channel(bundle: Mapping[str, Any], stage: str, config: ScanConfig, action_paths: Sequence[str],
                 diff_paths: Sequence[str], skip: Sequence[str] = ()) -> Channel:
    """Segments of the files outside the MR diff that the plan names (exit only; entry has no plan)."""
    if stage != "exit" or not config.outside_diff_files:
        return [], [], []
    inside, escaping = outside_paths(action_paths, diff_paths, skip)
    files = (bundle.get("outside_files") or {}).get("files") or {}
    segments: list[Segment] = []
    unscanned: list[str] = []
    partial = [f"path {p} escapes the repository (nothing to read)" for p in escaping]
    for index, path in enumerate(inside):
        if index >= config.outside_diff_files_max:
            unscanned = [*unscanned, f"file {path} not scanned (more than {config.outside_diff_files_max} "
                                     f"files outside the diff)"]
            continue
        seg, uns, part = _file_result(path, files.get(path), bundle, config)
        segments, unscanned, partial = [*segments, *seg], [*unscanned, *uns], [*partial, *part]
    return segments, unscanned, partial


def bot_comments(bundle: Mapping[str, Any], config: ScanConfig, lookup: UserLookup,
                 note_filter: NoteFilter | None, issue_bots: Sequence[str]) -> list[str]:
    """MR and issue notes left out because a bot account wrote them (empty when the policy turns it off)."""
    if not config.record_skipped_bot_comments:
        return []
    return [*skipped_bot_notes(bundle.get("notes") or [], lookup, note_filter), *issue_bots]
