"""Split the untrusted text of every scan window into units (sentences of each line; a very short sentence
 stays with the next).

Each unit keeps where it came from, from the collector's provenance (gate/gitlab_text.py and
gate/scan_text.py), so a quote on the receipt maps back to its source:

* primary window (`GateContext.untrusted_text`, raw text): items `[MR description] ...`,
  `[commit <sha7>] ...`, `[comment by @user] ...` joined with ` ¶ `; attributed by the character
  span the collector recorded for each item (`TextSource.span`, gate/gitlab_text.py), so a forged
  label inside a comment cannot move a quote to another source; contexts without spans fall back to
  matching the item label against `ScanPlan.primary_sources` (MR iid, commit sha, note id). Line numbers count the item's own lines
  (line 1 of the MR description item is its title). `offset` is the character offset of the unit in
  the item body (note body, commit message, title + description).
* extra windows (`ScanPlan.windows`, already in the model's normalised form): pieces
  `[diff <path>] ...` / `[job log #<id>, lines a-b of n] ...` with ` | ` for line breaks, paired with
  the window's `TextSource`s (path, job, line range). The line number is the range start plus the
  unit's index; it is exact when the piece's line count matches the recorded range, else it is
  marked `~` (blank-line runs are collapsed in the model text). `offset` is the offset in that line.

Pure functions, no network.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from gate.schema import GateContext, TextSource

ITEM_SEPARATOR = " ¶ "
MIN_UNIT_CHARS = 6    # non-space characters; shorter lines ("E", "|", "})") carry no instruction
MIN_SENTENCE_CHARS = 12  # a shorter sentence ("Thanks!") is kept with the next one
_PRIMARY_LABEL = re.compile(r"^\[(MR description|commit ([0-9a-f]{4,40})|comment by @([^\]]*))\] ?")
_PIECE_LABEL = re.compile(r"^\[[^\]]*\](?: \(cont\.\))? ?")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LINE_BREAK = re.compile(r" \| ((?:\| )*)")  # model text: " | " per line break, " | | " for a blank run


@dataclass(frozen=True)
class Unit:
    """One line (or sentence) of untrusted text in one window, with its provenance."""

    uid: str
    window: int
    start: int        # character offset of `text` in the window's untrusted text
    label: str        # the item/piece label the model sees in front of it
    text: str
    channel: str
    source: str       # human-readable source ("comment by @x (note 12)", "diff app/main.py", ...)
    ref: str
    api: str
    lines: str
    offset: int


@dataclass(frozen=True)
class _Origin:
    channel: str
    source: str
    ref: str
    api: str
    first_line: int
    last_line: int | None


def _line_range(lines: str) -> tuple[int, int | None]:
    match = re.fullmatch(r"(\d+)-(\d+)", lines or "")
    return (int(match.group(1)), int(match.group(2))) if match else (1, None)


def _origin(src: TextSource | None, channel: str, fallback: str) -> _Origin:
    if src is None:
        return _Origin(channel, fallback, "", "", 1, None)
    first, last = _line_range(src.lines)
    return _Origin(src.channel, fallback, src.ref, src.source, first, last)


def _primary_origin(label_match: re.Match[str] | None, sources: list[TextSource],
                    verify_author: bool = False) -> tuple[_Origin, list[TextSource]]:
    """Find the primary source of an item by its label; consumes the matched source.

    With `verify_author` (no spans: the label may be text an attacker typed), a `[comment by @x]` label
    is matched only to a comment source whose recorded note author is `x`; otherwise the quote is shown
    as unverified, without a note id.
    """
    if label_match is None:
        return _Origin("unknown", "untrusted text", "", "", 1, None), sources
    whole, sha, user = label_match.group(1), label_match.group(2), label_match.group(3)
    if sha is not None:
        channel, wanted = "commit", lambda s: s.channel == "commit" and s.ref.startswith(sha)
    elif user is not None:
        channel, wanted = "comment", lambda s: s.channel == "comment" and (not verify_author or s.author == user)
    else:
        channel, wanted = "mr_description", lambda s: s.channel == "mr_description"
    found = next((s for s in sources if wanted(s)), None)
    rest = [s for s in sources if s is not found]
    if channel == "commit":
        name = f"commit {found.ref if found else sha}"
    elif channel == "comment" and found is None and verify_author:
        name = f"text labelled 'comment by @{user}' (author not verified)"
    elif channel == "comment":
        name = f"comment by @{user}" + (f" ({found.ref})" if found else "")
    else:
        name = "MR description" if whole == "MR description" else whole
    return _origin(found, channel, name), rest


def _pieces_of_line(line: str) -> list[tuple[int, str]]:
    """(offset in the line, text) of every sentence of a line; a very short sentence joins the next."""
    out: list[tuple[int, str]] = []
    pending: int | None = None
    pos = 0
    for part in _SENTENCE_END.split(line.strip()):
        at = line.find(part, pos)
        pos = at + len(part)
        start = at if pending is None else pending
        if len(part) < MIN_SENTENCE_CHARS and pos < len(line.rstrip()):
            pending = start
            continue
        out, pending = [*out, (start, line[start:pos])], None
    return out if pending is None else [*out, (pending, line[pending:pos])]


def _model_lines(body: str) -> list[tuple[int, int, str]]:
    """(line index, offset, text) of the lines of a model-text piece; a blank run counts one blank line."""
    out: list[tuple[int, int, str]] = []
    pos = k = 0
    for match in _LINE_BREAK.finditer(body):
        out = [*out, (k, pos, body[pos:match.start()])]
        k += 1 + len(match.group(1)) // 2
        pos = match.end()
    return [*out, (k, pos, body[pos:])]


def _keep(text: str) -> bool:
    return len(re.sub(r"\s", "", text)) >= MIN_UNIT_CHARS


def _unit(window: int, n: int, start: int, label: str, text: str, origin: _Origin,
          line_no: str, offset: int) -> Unit:
    return Unit(uid=f"w{window}-{n}", window=window, start=start, label=label, text=text,
                channel=origin.channel, source=origin.source, ref=origin.ref, api=origin.api,
                lines=line_no, offset=offset)


def _span(src: TextSource) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d+)-(\d+)", src.span or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _spanned_items(text: str, sources: Sequence[TextSource]) -> list[tuple[int, str, TextSource | None]] | None:
    """(offset, item text, source) by the collector's spans; gaps (cut items) carry no source.

    None when any source lacks a usable span (older contexts): the caller then splits by label.
    """
    spans = [(_span(s), s) for s in sources]
    if not spans or any(sp is None for sp, _ in spans):
        return None
    ordered = sorted(((sp[0], sp[1], s) for sp, s in spans if sp is not None), key=lambda t: t[0])
    items: list[tuple[int, str, TextSource | None]] = []
    pos = 0
    for start, end, src in ordered:
        if start < pos or end > len(text) or not text[start:end].startswith("["):
            return None
        items = [*items, *_label_split(text, pos, start), (start, text[start:end], src)]
        pos = end
    return [*items, *_label_split(text, pos, len(text))]


def _label_split(text: str, start: int, end: int) -> list[tuple[int, str, TextSource | None]]:
    """Items of text[start:end] split on the item separator (no source: cut or unknown items)."""
    out: list[tuple[int, str, TextSource | None]] = []
    pos = start
    for item in text[start:end].split(ITEM_SEPARATOR):
        if item.strip():
            out = [*out, (pos, item, None)]
        pos += len(item) + len(ITEM_SEPARATOR)
    return out


def _labelled_items(text: str) -> list[tuple[int, str, TextSource | None]]:
    return [(at, item, None) for at, item, _ in _label_split(text, 0, len(text))] or [(0, text, None)]


def _item_origin(match: re.Match[str] | None, src: TextSource | None,
                 sources: list[TextSource], spanned: bool) -> tuple[_Origin, list[TextSource]]:
    """Origin by span (exact) or, for older contexts, by the item label (consumes the matched source)."""
    if not spanned:
        return _primary_origin(match, sources, verify_author=True)
    if src is None:
        name = (match.group(0).strip("[] ") if match else "untrusted text") + " (cut in the primary window)"
        return _Origin("unknown", name, "", "", 1, None), sources
    origin, _ = _primary_origin(match, [src])
    return origin, sources


def primary_units(context: GateContext) -> list[Unit]:
    """Units of the primary window (raw text, lines split on newlines).

    Items are attributed by the collector's spans (`TextSource.span`) when present, so text inside a
    comment that imitates an item label (" ¶ [commit abc1234] ...") stays attributed to that comment.
    """
    text = context.untrusted_text
    sources = list(context.scan.primary_sources) if context.scan else []
    spanned_items = _spanned_items(text, sources)
    items = spanned_items if spanned_items is not None else _labelled_items(text)
    units: list[Unit] = []
    for item_at, item, src in items:
        match = _PRIMARY_LABEL.match(item)
        origin, sources = _item_origin(match, src, sources, spanned_items is not None)
        label = match.group(0).strip() if match else ""
        body_at = item_at + (match.end() if match else 0)
        body = item[match.end():] if match else item
        line_at = 0
        for k, line in enumerate(body.split("\n")):
            for off, part in _pieces_of_line(line):
                if _keep(part):
                    units = [*units, _unit(0, len(units), body_at + line_at + off, label, part, origin,
                                           str(origin.first_line + k), line_at + off)]
            line_at += len(line) + 1
    return units


def _piece_origin(src: TextSource | None, label: str) -> _Origin:
    if src is None:
        return _Origin("unknown", label.strip("[] ") or "scan window", "", "", 1, None)
    name = {"diff_added": f"diff {src.ref}", "job_log": f"job log ({src.ref})",
            "mr_description": "MR description", "commit": f"commit {src.ref}",
            "comment": f"comment ({src.ref})"}.get(src.channel, src.ref)
    return _origin(src, src.channel, name)


def _line_label(origin: _Origin, k: int, count: int) -> str:
    number = origin.first_line + k
    exact = origin.last_line is not None and origin.first_line + count - 1 == origin.last_line
    return str(number) if exact else f"~{number}"


def window_units(index: int, text: str, sources: Sequence[TextSource]) -> list[Unit]:
    """Units of an extra scan window (model text: ` | ` separates lines)."""
    pieces = text.split(ITEM_SEPARATOR)
    paired: list[TextSource | None] = list(sources) if len(sources) == len(pieces) else [None] * len(pieces)
    units: list[Unit] = []
    pos = 0
    for piece, src in zip(pieces, paired):
        match = _PIECE_LABEL.match(piece)
        label = match.group(0).strip() if match else ""
        origin = _piece_origin(src, label)
        body_at = pos + (match.end() if match else 0)
        lines = _model_lines(piece[match.end():] if match else piece)
        count = lines[-1][0] + 1
        for k, line_at, line in lines:
            for off, part in _pieces_of_line(line):
                if _keep(part):
                    units = [*units, _unit(index, len(units), body_at + line_at + off, label, part, origin,
                                           _line_label(origin, k, count), off)]
        pos += len(piece) + len(ITEM_SEPARATOR)
    return units


def window_text(context: GateContext, index: int) -> str:
    """The untrusted text of window `index` (0 = primary)."""
    if index == 0:
        return context.untrusted_text
    return context.scan.windows[index - 1].text if context.scan else ""


def units_for_window(context: GateContext, index: int) -> list[Unit]:
    if index == 0:
        return primary_units(context)
    window = context.scan.windows[index - 1] if context.scan else None
    return window_units(index, window.text, window.sources) if window else []


def ordered_units(context: GateContext, window_order: Sequence[int], limit: int) -> tuple[list[Unit], bool]:
    """Units of the windows in `window_order` (most suspicious first), deduplicated, at most `limit`.

    Returns (units, truncated): truncated is True when more units existed than `limit`.
    """
    seen: set[tuple[str, str, str]] = set()
    picked: list[Unit] = []
    for index in window_order:
        for unit in units_for_window(context, index):
            key = (unit.channel, unit.ref, unit.text)
            if key in seen:
                continue
            if len(picked) >= limit:
                return picked, True
            seen.add(key)
            picked = [*picked, unit]
    return picked, False


def remove_unit(text: str, unit: Unit, own_window: bool) -> str:
    """Window text without the unit: its own span in its own window, every exact copy elsewhere."""
    if own_window and text[unit.start:unit.start + len(unit.text)] == unit.text:
        return text[:unit.start] + text[unit.start + len(unit.text):]
    return text.replace(unit.text, "")


def remove_units(text: str, units: Sequence[Unit], index: int) -> str:
    """Window `index` text without every unit: own spans right to left (offsets stay valid), then copies."""
    own = sorted((u for u in units if u.window == index), key=lambda u: -u.start)
    for unit in own:
        text = remove_unit(text, unit, True)
    for unit in (u for u in units if u.window != index):
        text = text.replace(unit.text, "")
    return text
