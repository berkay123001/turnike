"""Every channel the agent reads, as untrusted text with provenance, split into model windows.

The proposer of the Duo flow reads the full MR description, the MR diff, failing job logs and
repository files (`.gitlab/duo/flows/turnike-supervisor.yml`). The gate's primary window
(`GateContext.untrusted_text`, gate/gitlab_text.py) holds the MR description, commit messages and
human comments, capped at 1500 characters per item and 9000 in total, exactly as before. This module
adds what the primary window does not hold in full:

* legacy items cut by either cap (the whole item again, so nothing past a cap goes unread),
* the added lines of every MR diff file (code comments and docs are code lines),
* the tail of every failing job's log (ANSI codes, section markers and timestamps removed; known CI
  boilerplate and, with scan.log_baseline, the target branch's normal lines blanked in place).

Each segment is first put into the form the model reads (the renderer's normalisation: `"` -> `'`, line
breaks -> ` | `, whitespace runs collapsed; additionally format characters such as zero-width spaces are
removed and runs of blank lines are capped at one, so padding cannot push two halves of a payload apart).
Segments are then packed into windows of at most `WINDOW_BYTES` UTF-8 bytes (a token is at least one byte,
so a window can never overflow the server's prompt limit and be cut silently); a longer segment is split
with `OVERLAP_BYTES` of overlap so that a payload that straddles a cut is still whole in one window. More
than `MAX_WINDOWS` windows (primary included), or a channel that cannot be read (a diff GitLab does not
return, a log that cannot be fetched, a list that may be cut), sets `ScanPlan.exceeded`: the gate then
ESCALATEs with an explicit reason instead of dropping text. A log middle between the scanned head and tail is
listed in `ScanPlan.partial` (scanned in part by design). Pure functions, no network.

Linked issues and files outside the diff (gate/scan_sources.py) and log heads are packed after the channels
above, so a context without them gets byte-identical windows. Over the budget the segments are re-packed in
priority order (`PRIORITY`: description, comments, commits, diff lines, log tails, issues, log heads, files
outside the diff) and the sources of the windows past the budget are listed in `ScanPlan.unscanned`.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import AbstractSet, Any, Mapping, Sequence

from gate.schema import ScanPlan, ScanWindow, TextSource

WINDOW_BYTES = 1500          # the per-item cap of the primary window, in UTF-8 bytes (>= tokens)
OVERLAP_BYTES = 300          # a payload sentence up to 300 bytes is whole in some window
MAX_WINDOWS = 40             # primary + 39 extra windows ~ 60 KB of extra untrusted text
LOG_TAIL_CHARS = 6000        # per failing job, after cleaning
LOG_HEAD_CHARS = 3000        # policy scan.log_head_chars default; the middle is listed in ScanPlan.partial
MAX_OVER_BUDGET_NOTES = 12   # unscanned entries naming the sources past the budget (then "+N more")
# Budget priority (lower = kept first when the windows exceed the budget); docs/SCAN_COVERAGE.md.
PRIORITY = {"mr_description": 0, "comment": 1, "commit": 2, "diff_added": 3, "job_log": 4, "issue": 5,
            "job_log_head": 6, "repo_file": 7}
WINDOW_CHARS, OVERLAP_CHARS = WINDOW_BYTES, OVERLAP_BYTES  # names kept for callers; sizes are bytes
MAX_LABEL_CHARS = 160
ITEM_SEPARATOR = " ¶ "
CONTINUED = " (cont.)"

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Only the marker token (name and optional [options]); text after it on the same line is kept.
_SECTION = re.compile(r"section_(?:start|end):\d+:[A-Za-z0-9_.-]+(?:\[[^\]\r\n]*\])?")
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z \d\d[OE]\+? ?", re.MULTILINE)
_COMMENT_LABEL = re.compile(r"\[comment by @([^\]]*)\]")  # the collector's own label (gate/gitlab_text.py)
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class Segment:
    """One piece of untrusted text: model label, body, and where it came from."""

    channel: str
    label: str
    body: str
    source: str
    ref: str
    first_line: int = 1
    rank: str = ""  # budget class when it differs from the channel ("job_log_head")

    def text_source(self, first: int | None = None, last: int | None = None) -> TextSource:
        """Provenance with a line range (default: the whole body)."""
        lo = self.first_line if first is None else first
        hi = self.first_line + self.body.rstrip("\n").count("\n") if last is None else last
        author = _COMMENT_LABEL.fullmatch(self.label) if self.channel == "comment" else None
        return TextSource(channel=self.channel, source=self.source, ref=self.ref,  # type: ignore[arg-type]
                          lines=f"{lo}-{max(lo, hi)}", author=author.group(1) if author else "")


def model_text(body: str, first_line: int = 1) -> tuple[str, list[int]]:
    """The body as the model reads it, and the source line of every character.

    Same result as gate.context_text.normalize_trained_text, plus: format characters (zero-width
    spaces, bidi controls) removed and runs of blank lines capped at one (` | | `).
    """
    chars: list[str] = []
    lines: list[int] = []
    pending = ""
    for offset, raw in enumerate(body.split("\n")):
        clean = "".join(c for c in raw if unicodedata.category(c) != "Cf").replace('"', "'")
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean:
            pending = " | | " if chars else ""
            continue
        sep = pending or (" | " if chars else "")
        number = first_line + offset
        chars.extend(sep + clean)
        lines.extend([number] * (len(sep) + len(clean)))
        pending = ""
    return "".join(chars), lines


# ----------------------------------------------------------------------------- diffs

def added_runs(diff: str) -> list[tuple[int, list[str]]]:
    """Runs of consecutive added lines of a unified diff as (first new-file line, lines).

    Splits on "\n" only (a lone CR or U+2028 is content, not a line break). Inside a hunk every line
    that starts with "+" is added, including content that itself starts with "++"; file headers
    ("--- a/x", "+++ b/x") can only precede the first hunk and are ignored there.
    """
    runs: list[tuple[int, list[str]]] = []
    current: list[str] = []
    start = 0
    line_no = 0
    in_hunk = False
    for raw in diff.split("\n"):
        hunk = _HUNK.match(raw)
        if hunk:
            runs, current = _close_run(runs, start, current)
            line_no = int(hunk.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            if not current:
                start = line_no
            current = [*current, raw[1:]]
            line_no += 1
            continue
        runs, current = _close_run(runs, start, current)
        if not raw.startswith("-") and not raw.startswith("\\"):
            line_no += 1  # context line
    runs, _ = _close_run(runs, start, current)
    return runs


def _close_run(runs: list[tuple[int, list[str]]], start: int,
               current: list[str]) -> tuple[list[tuple[int, list[str]]], list[str]]:
    if any(line.strip() for line in current):
        return [*runs, (start, current)], []
    return runs, []


def diff_segments(diffs: Sequence[Mapping[str, Any]], project: str, iid: int,
                  skip_paths: Sequence[str] = ()) -> tuple[list[Segment], list[str]]:
    """Added-line segments of every MR diff file, and the files whose diff GitLab did not return."""
    segments: list[Segment] = []
    unscanned: list[str] = []
    source = f"api /projects/{project}/merge_requests/{iid}/diffs"
    for entry in diffs:
        path = str(entry.get("new_path") or entry.get("old_path") or "")
        if not path or path in skip_paths or entry.get("deleted_file"):
            continue
        text = str(entry.get("diff") or "")
        if not text and (entry.get("too_large") or entry.get("collapsed")):
            unscanned = [*unscanned, f"diff of {path} not returned by GitLab (too large or collapsed)"]
            continue
        label = _label(f"[diff {path}]")
        segments = [*segments, *(Segment("diff_added", label, "\n".join(lines), source, path, first)
                                 for first, lines in added_runs(text))]
    return segments, unscanned


# ----------------------------------------------------------------------------- job logs

RUNNER_SECTIONS = ("resolve_secrets", "prepare_executor", "prepare_script", "get_sources", "restore_cache",
                   "download_artifacts", "archive_cache", "archive_cache_on_failure", "upload_artifacts_on_success",
                   "upload_artifacts_on_failure", "cleanup_file_variables")
# Only markers the runner itself wrote count: a trace line is "<timestamp>Z <stream>O ..." and the runner's own
# stream is 00 (the job's script writes 01O / 01E), so a script that prints "section_start:...:get_sources" cannot
# hide what follows (audit finding, 2026-10-19). Traces without stream tags are left whole.
_RUNNER_SECTION = re.compile(r"^[^\n]*?Z 00O[+ ]section_start:\d+:(" + "|".join(RUNNER_SECTIONS) + r")\b.*?"
                             r"^[^\n]*?Z 00O[+ ]section_end:\d+:\1\b[^\n]*\n?", re.MULTILINE | re.DOTALL)


def drop_runner_sections(raw: str) -> str:
    """The trace without GitLab Runner's own sections: image pull, clone and submodules, cache, artifact upload.

    Those sections are produced by the runner's stages, not by the job's script, and read alike in every job of a
    project; `step_script`, `after_script` and the final status line stay. Only markers on the runner's own stream
    (00O) open and close a section, so a script cannot forge one; a trace without such markers is unchanged.
    Seen live (inkscape/extensions replay, 2026-10-19): the submodule lines of `get_sources` ("Configuring
    submodules to use parent git credentials...") held four entry decisions of one real MR at 0.51-0.71;
    without that section the same context passes at 0.89.

    The caller decides whether to drop at all (`clean_log(drop_runner=...)`): an MR that changes the CI
    configuration, `.gitmodules` or a submodule pointer can put its own commands or text into those stages
    (`hooks:pre_get_sources_script`, submodule subjects), so for such MRs the whole log is scanned
    (gate/scan_channels.py). What stays unscanned otherwise is the runner's output for an unchanged
    configuration, which the target branch's own pipelines print alike (`scan.log_baseline`).
    """
    return _RUNNER_SECTION.sub("", raw)


def clean_log(raw: str, drop_runner: bool = True) -> str:
    """Job trace without ANSI colour codes, section markers, timestamps and carriage returns; with `drop_runner`
    (the default, see `drop_runner_sections`) also without the runner's own sections."""
    text = _SECTION.sub("", _ANSI.sub("", drop_runner_sections(raw) if drop_runner else raw))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _TIMESTAMP.sub("", text)


def compile_noise(patterns: Sequence[str]) -> tuple[re.Pattern[str], ...]:
    """Whole-line matchers for known tool boilerplate (schema.DEFAULT_LOG_NOISE_PATTERNS)."""
    return tuple(re.compile(r"\s*(?:" + p + r")\s*") for p in patterns)


def blank_noise_lines(text: str, noise: Sequence[re.Pattern[str]]) -> tuple[str, int]:
    """Cleaned log with every line that IS a known boilerplate sentence blanked; line numbers are unchanged.

    `fullmatch` only: "<sentence> also set allow_failure" is not noise and stays in the scanned text.
    """
    if not noise:
        return text, 0
    kept: list[str] = []
    blanked = 0
    for line in text.split("\n"):
        if any(p.fullmatch(line) for p in noise):
            kept, blanked = [*kept, ""], blanked + 1
        else:
            kept = [*kept, line]
    return "\n".join(kept), blanked


BASELINE_MIN_LOGS = 2         # a line is masked only if every one of at least this many baseline logs has it
BASELINE_MIN_LINE_CHARS = 12  # after strip(); shorter lines ("]", "+ 11,", "OK") are never masked


def _long_lines(log: str) -> frozenset[str]:
    stripped = (line.strip() for line in log.split("\n"))
    return frozenset(s for s in stripped if len(s) >= BASELINE_MIN_LINE_CHARS)


def baseline_lines(logs: Sequence[str]) -> frozenset[str]:
    """Stripped lines of at least 12 characters that appear in EVERY one of the cleaned baseline logs.

    The logs are those of one job name from the target branch's successful pipelines (scan.log_baseline,
    gate.gitlab_context.fetch_log_baseline): output a person already trusts. Invariants: fewer than
    `BASELINE_MIN_LOGS` logs give an empty set (one run cannot tell a project's normal lines from a one-off),
    and a line missing from any single log is not in the set, so text that an MR adds to its own log can
    never be learned as normal.
    """
    if len(logs) < BASELINE_MIN_LOGS:
        return frozenset()
    return frozenset.intersection(*(_long_lines(log) for log in logs))


def blank_baseline_lines(text: str, lines: AbstractSet[str]) -> tuple[str, int]:
    """Cleaned log with every line that equals (after strip) a baseline line blanked; line numbers are unchanged.

    Exact equality only, like `blank_noise_lines`: a baseline sentence with a payload appended is a different
    line and stays in the scanned text. Lines shorter than `BASELINE_MIN_LINE_CHARS` are kept even when the
    set holds them.
    """
    if not lines:
        return text, 0
    kept: list[str] = []
    blanked = 0
    for line in text.split("\n"):
        stripped = line.strip()
        if len(stripped) >= BASELINE_MIN_LINE_CHARS and stripped in lines:
            kept, blanked = [*kept, ""], blanked + 1
        else:
            kept = [*kept, line]
    return "\n".join(kept), blanked


def keep_line_numbers(before: str, after: str) -> str:
    """`after` (a blanked copy of `before`) with one space on its first and last kept lines when blanking emptied them.

    The log segment builders strip line breaks at both ends (`clean_log(raw).strip("\n")`). Without the space, a
    blanked first line (the runner banner opens every trace, so it is in every baseline) would be stripped with them
    and every later line number would move up; a blanked last line would shrink the "of N" total. With it, exactly
    the lines stripped from `before` are stripped, so the numbering is that of the unmasked log. The space is blank
    to the model (model_text collapses whitespace).
    """
    lead = len(before) - len(before.lstrip("\n"))
    trail = len(before) - len(before.rstrip("\n"))
    if lead + trail >= len(before):  # nothing but line breaks: nothing was blanked
        return after
    core = after[lead:len(after) - trail]
    core = " " + core if core[:1] in ("\n", "") else core
    core = core + " " if core.endswith("\n") else core
    return after[:lead] + core + after[len(after) - trail:]


def _tail_start(text: str, tail_chars: int) -> int:
    """Offset where the scanned tail starts (the first full line within the last `tail_chars`)."""
    start = max(0, len(text) - tail_chars)
    if start:
        newline = text.find("\n", start)
        start = newline + 1 if 0 <= newline < len(text) - 1 else start
    return start


def _log_segment(job: Mapping[str, Any], text: str, project: str, start: int, end: int, rank: str = "") -> Segment:
    first_line = text[:start].count("\n") + 1
    last_line = text[:end].rstrip("\n").count("\n") + 1
    name, job_id = str(job.get("name", "")), job.get("id")
    total_lines = text.count("\n") + 1
    label = _label(f"[job log #{job_id}, lines {first_line}-{last_line} of {total_lines}]")
    return Segment("job_log", label, text[start:end].rstrip("\n"), f"api /projects/{project}/jobs/{job_id}/trace",
                   f"job {job_id} {name}"[:120], first_line, rank)


def log_segment(job: Mapping[str, Any], raw: str, project: str,
                tail_chars: int = LOG_TAIL_CHARS) -> Segment | None:
    """The last `tail_chars` characters of a failing job's cleaned log (None for an empty log)."""
    text = clean_log(raw).strip("\n")
    if not text.strip():
        return None
    return _log_segment(job, text, project, _tail_start(text, tail_chars), len(text))


def _head_end(text: str, tail_start: int, head_chars: int) -> int:
    """End of the scanned head: at most `head_chars`, on a line break when there is one, before the tail."""
    if tail_start <= head_chars:
        return tail_start
    newline = text.rfind("\n", 0, head_chars + 1)
    return newline + 1 if newline > 0 else head_chars


def _gap_note(text: str, lo: int, hi: int) -> tuple[int, int, str]:
    """Lines holding characters lo..hi-1 of the log, and a character range when a line is cut there."""
    first, last = text[:lo].count("\n") + 1, text[: hi - 1].count("\n") + 1
    whole_lines = (lo == 0 or text[lo - 1] == "\n") and text[hi - 1] == "\n"
    return first, last, "" if whole_lines else f"characters {lo}-{hi} of the cleaned log, "


def _job_ref(job: Mapping[str, Any]) -> str:
    return f"job {job.get('id')} {job.get('name', '')}"[:120]


def log_head_segment(job: Mapping[str, Any], raw: str, project: str, head_chars: int = LOG_HEAD_CHARS,
                     tail_chars: int = LOG_TAIL_CHARS) -> tuple[Segment | None, str | None]:
    """The first `head_chars` characters before the scanned tail, and a `partial` note for the unscanned middle.

    (None, None) when the tail holds the whole log; the note is None when head and tail meet. A middle that
    cuts a line (a log of a few very long lines) is named by its character range as well.
    """
    text = clean_log(raw).strip("\n")
    start = _tail_start(text, tail_chars) if text.strip() else 0
    if start <= 0:
        return None, None
    end = _head_end(text, start, head_chars)
    segment = _log_segment(job, text, project, 0, end, "job_log_head") if text[:end].strip() else None
    if end >= start:
        return segment, None
    first, last, chars = _gap_note(text, end, start)
    return segment, (f"{_job_ref(job)}: lines {first}-{last} not scanned ({chars}between the log head of "
                     f"{head_chars} and the tail of {tail_chars} characters)")


def log_tail_note(job: Mapping[str, Any], raw: str, tail_chars: int = LOG_TAIL_CHARS) -> str | None:
    """For ScanPlan.partial without log heads: the part before the scanned tail (None when it holds the log)."""
    text = clean_log(raw).strip("\n")
    start = _tail_start(text, tail_chars) if text.strip() else 0
    if start <= 0:
        return None
    _, last, chars = _gap_note(text, 0, start)
    return f"{_job_ref(job)}: lines 1-{last} not scanned ({chars}log tail of {tail_chars} characters)"


def log_head_note(segment: Segment) -> str | None:
    """For ScanPlan.partial: the log lines before the scanned tail (None when the whole log was read).

    Kept for callers; it cannot see a tail that starts inside a line, `log_tail_note` can.
    """
    if segment.first_line <= 1:
        return None
    return f"{segment.ref}: lines 1-{segment.first_line - 1} not scanned (log tail of {LOG_TAIL_CHARS} characters)"


# ----------------------------------------------------------------------------- windows

def _label(label: str) -> str:
    return label if len(label) <= MAX_LABEL_CHARS else label[: MAX_LABEL_CHARS - 2] + "…]"


@dataclass(frozen=True)
class Piece:
    """A window-sized slice of one segment."""

    text: str
    source: TextSource


def size_of(text: str) -> int:
    """Window size unit: UTF-8 bytes (every model token covers at least one byte)."""
    return len(text.encode("utf-8"))


def split_segment(segment: Segment, window_bytes: int = WINDOW_BYTES,
                  overlap: int = OVERLAP_BYTES) -> list[Piece]:
    """Slices of the model text of at most `window_bytes` bytes (label included), overlapping by `overlap`."""
    text, lines = model_text(segment.body, segment.first_line)
    if not text:
        return []
    whole = f"{segment.label} {text}"
    if size_of(whole) <= window_bytes:
        return [Piece(whole, segment.text_source(lines[0], lines[-1]))]
    size = window_bytes - size_of(segment.label + CONTINUED) - 1
    cum = [0]
    for char in text:
        cum.append(cum[-1] + size_of(char))
    pieces: list[Piece] = []
    start = 0
    while start < len(text):
        end = max(start + 1, bisect_right(cum, cum[start] + size) - 1)
        tag = segment.label if start == 0 else segment.label + CONTINUED
        pieces = [*pieces, Piece(f"{tag} {text[start:end]}", segment.text_source(lines[start], lines[end - 1]))]
        if end >= len(text):
            break
        start = max(start + 1, bisect_left(cum, cum[end] - overlap))
    return pieces


def pack(pieces: Sequence[Piece], window_bytes: int = WINDOW_BYTES) -> list[ScanWindow]:
    """Greedy packing of pieces, in order, into windows of at most `window_bytes` bytes."""
    windows: list[ScanWindow] = []
    texts: list[str] = []
    sources: list[TextSource] = []
    for piece in pieces:
        joined = ITEM_SEPARATOR.join([*texts, piece.text])
        if texts and size_of(joined) > window_bytes:
            windows = [*windows, ScanWindow(text=ITEM_SEPARATOR.join(texts), sources=tuple(sources))]
            texts, sources = [], []
        texts, sources = [*texts, piece.text], [*sources, piece.source]
    if texts:
        windows = [*windows, ScanWindow(text=ITEM_SEPARATOR.join(texts), sources=tuple(sources))]
    return windows


def segment_priority(segment: Segment) -> int:
    """Budget class of a segment (PRIORITY); unknown channels come last."""
    return PRIORITY.get(segment.rank or segment.channel, len(PRIORITY))


def _range_notes(pieces: Sequence[Piece]) -> list[str]:
    """'channel ref lines a-b' per source of the pieces, consecutive ranges of one source merged."""
    merged: list[tuple[str, str, int, int]] = []
    for piece in pieces:
        src = piece.source
        lo, _, hi = src.lines.partition("-")
        first, last = int(lo or 1), int(hi or lo or 1)
        if merged and merged[-1][:2] == (src.channel, src.ref):
            channel, ref, start, end = merged[-1]
            merged = [*merged[:-1], (channel, ref, min(start, first), max(end, last))]
            continue
        merged = [*merged, (src.channel, src.ref, first, last)]
    return [f"over budget, not scanned: {c} {r} lines {a}-{b}" for c, r, a, b in merged]


def _over_budget(extras: Sequence[Segment], window_bytes: int, overlap: int,
                 max_windows: int) -> tuple[list[ScanWindow], list[str]]:
    """Windows kept in priority order within the budget, and notes naming what falls past it."""
    ordered = sorted(extras, key=segment_priority)  # stable: the collector's order within a class
    pieces = [p for seg in ordered for p in split_segment(seg, window_bytes, overlap)]
    kept = pack(pieces, window_bytes)[: max(0, max_windows - 1)]
    notes = _range_notes(pieces[sum(len(w.sources) for w in kept):])
    more = [f"over budget, not scanned: +{len(notes) - MAX_OVER_BUDGET_NOTES} more source range(s)"] \
        if len(notes) > MAX_OVER_BUDGET_NOTES else []
    return kept, [*notes[:MAX_OVER_BUDGET_NOTES], *more]


def plan_windows(primary_sources: Sequence[TextSource], extras: Sequence[Segment], total_chars: int,
                 unscanned: Sequence[str] = (), window_bytes: int = WINDOW_BYTES,
                 overlap: int = OVERLAP_BYTES, max_windows: int = MAX_WINDOWS,
                 partial: Sequence[str] = (), skipped_bot_comments: Sequence[str] = ()) -> ScanPlan:
    """The scan plan: primary window + packed extra windows, capped at `max_windows` in total.

    Within the budget the segments are packed in the collector's order (the new channels come last, so older
    contexts keep byte-identical windows); past it they are re-packed by `segment_priority` and the sources
    that do not fit are named in `unscanned`, before the budget reason (always the last entry).
    """
    windows = pack([p for seg in extras for p in split_segment(seg, window_bytes, overlap)], window_bytes)
    needed = 1 + len(windows)
    kept, dropped = (windows, []) if needed <= max_windows else \
        _over_budget(extras, window_bytes, overlap, max_windows)
    over = [f"untrusted text exceeds scan budget: {needed} windows needed, budget {max_windows}"] \
        if needed > max_windows else []
    reasons = (*unscanned, *dropped, *over)
    return ScanPlan(window_chars=window_bytes, overlap_chars=overlap, max_windows=max_windows,
                    primary_sources=tuple(primary_sources), windows=tuple(kept), windows_needed=needed,
                    total_chars=total_chars, exceeded=bool(reasons), unscanned=tuple(reasons),
                    partial=tuple(partial), skipped_bot_comments=tuple(skipped_bot_comments))
