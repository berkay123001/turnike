"""One entry point for the MR note ("Turnike Receipt").

Default: Grok's renderer (gate/render_note.py), unchanged. `--design`: Berkay's receipt
(gate/receipt_design.py) fed by gate/export_design.py, then the same safety post-processing:

1. every string in the design record is made single-line and its backticks become "ˋ", so
   dynamic text can neither open/close a fence nor start a line;
2. outside fenced blocks, any backtick that is not part of a template-owned span (the KaTeX
   badge or a plain `rule-id name` code span) is neutralised;
3. every line whose first non-blank character is "/" gets a zero-width-space prefix, so a
   bot token posting the note cannot run a GitLab quick action;
4. outside fenced blocks every @-mention gets a zero-width space, so the note notifies nobody.

Rule wording (rules, headline, todo) comes from the record's own `explanations` (gate/explain.py);
this module never looks rules up by name.

    python -m gate.note decisions/exit-42-...json [--design [--for-posting]] [--sci sci.json]
        [--provenance ctx.json] [--policy turnike-policy.yml] [--reviewer @name] [--out note.md]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from gate import receipt_design
from gate.export_design import export_design, export_sci, is_design_sci
from gate.plain_text import defuse_mentions
from gate.policy import load_policy
from gate.render_note import render_mr_note
from gate.schema import DecisionRecord, PolicyFile

ZWSP = "​"
TICK_SUBSTITUTE = "ˋ"
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_SAFE_SPAN = re.compile(
    r"\$`\\colorbox\{#[0-9A-Fa-f]{6}\}\{[^`$\n]*\}`\$"  # the KaTeX badge from receipt_design.BADGE
    r"|`[A-Za-z0-9_.:\- ]{1,80}`"  # template code spans such as `injection_block prompt-injection`
)


def _clean(value: Any) -> Any:
    """Recursively copy a JSON value; strings become single-line with backticks neutralised."""
    if isinstance(value, str):
        return re.sub(r"[\r\n  ]+", " ", value).replace("`", TICK_SUBSTITUTE)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _neutralize_line(line: str) -> str:
    parts: list[str] = []
    pos = 0
    for match in _SAFE_SPAN.finditer(line):
        parts.append(line[pos:match.start()].replace("`", TICK_SUBSTITUTE))
        parts.append(match.group(0))
        pos = match.end()
    parts.append(line[pos:].replace("`", TICK_SUBSTITUTE))
    return "".join(parts)


def guard_markdown(text: str) -> str:
    """Neutralise stray backticks outside fences and defuse quick-action lines everywhere."""
    out: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if _FENCE.match(line):
            in_fence = not in_fence
            out.append(line)
            continue
        safe = line if in_fence else defuse_mentions(_neutralize_line(line))
        out.append(ZWSP + safe if safe.lstrip().startswith("/") else safe)
    return "\n".join(out)


def render_design_note(record: DecisionRecord, sci: Mapping[str, Any] | None = None,
                       provenance: Mapping[str, Any] | None = None, mr_meta: Mapping[str, Any] | None = None,
                       policy: PolicyFile | None = None, for_posting: bool = False) -> str:
    """Design receipt for a gate record, with the safety post-processing applied.

    `for_posting=True` is the receipt CI posts on the MR: its "Why (evidence)" block has no
    probabilities and only the coarse counterfactual (security review M4)."""
    design = _clean(export_design(record, provenance, mr_meta, policy, for_posting=for_posting))
    design_sci = None
    if sci is not None:
        design_sci = dict(sci) if is_design_sci(sci) else export_sci(sci)
    return guard_markdown(receipt_design.render(design, design_sci))


def render_note(record: DecisionRecord, design: bool = False, **kwargs: Any) -> str:
    """Render the MR note: Grok's safe default, or the guarded design receipt."""
    if not design:
        return render_mr_note(record)
    return render_design_note(record, **kwargs)


def _read_json(path: str | None) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gate.note", description="Render the Turnike MR note")
    parser.add_argument("record", help="gate DecisionRecord JSON")
    parser.add_argument("--design", action="store_true", help="render the design receipt (guarded)")
    parser.add_argument("--sci", default=None, help="sci.json (report/sci.py output or design shape)")
    parser.add_argument("--provenance", default=None, help="GateContext JSON or provenance dict")
    parser.add_argument("--policy", default=None, help="turnike-policy.yml, used to resolve rule questions")
    parser.add_argument("--reviewer", default=None, help="reviewer handle shown while pending")
    parser.add_argument("--id", default=None, help="receipt number shown on the ticket")
    parser.add_argument("--for-posting", action="store_true",
                        help="design receipt as CI posts it: coarse evidence, no probabilities")
    parser.add_argument("--out", default=None, help="write the note here instead of stdout")
    args = parser.parse_args(list(argv) if argv is not None else None)
    record = DecisionRecord.model_validate(_read_json(args.record))
    kwargs: dict[str, Any] = {}
    if args.design:
        kwargs = {
            "sci": _read_json(args.sci),
            "provenance": _read_json(args.provenance),
            "mr_meta": {"id": args.id, "reviewer": args.reviewer, "source": Path(args.record).name},
            "policy": load_policy(args.policy) if args.policy else None,
            "for_posting": args.for_posting,
        }
    body = render_note(record, design=args.design, **kwargs)
    if args.out:
        Path(args.out).write_text(body if body.endswith("\n") else body + "\n", encoding="utf-8")
    else:
        sys.stdout.write(body if body.endswith("\n") else body + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
