"""Render the Turnike Receipt: the MR comment Turnike posts for each decision.

Pure Python, no dependencies. Input is one decision record (the same JSON the
Pages console reads from decisions/*.json); output is GitLab-flavoured Markdown.

    python -m gate.receipt_design decisions/0142.json --sci sci.json

Vendored from Berkay's design bundle (Design/turnike-pages/turnike/receipt.py). The input is a
record in the design schema (see gate/export_design.py). MR notes should go through gate/note.py,
which adds the quick-action and backtick guards on top of this renderer.

Untrusted text (MR descriptions, commit messages, agent claims) only ever goes
inside the fenced ticket block, with backticks neutralised, so it cannot close
the fence, start a quick action or render as Markdown. Record text that is
written outside the fence (headline, rules, todo, next) is made single-line,
its backticks are neutralised and a line starting with "/" gets a zero-width
space, so it cannot open a code span or run a GitLab quick action even when
this renderer is used without gate/note.py. That text can come from
turnike-policy.yml (rule title/reason/advice/headline), so it is also
HTML-escaped, stripped of control characters, and every @-mention gets a
zero-width space so the note pings nobody. At most MAX_RULES fired rules are
listed; the rest are counted ("+N more rules in the audit record").
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

WIDTH = 60
MODEL = "turnike-jev-9b"

# GitLab renders $`...`$ with KaTeX, which gives a coloured badge in both themes.
BADGE = {
    "ALLOW": r"$`\colorbox{#14613F}{\textcolor{white}{\textsf{\textbf{\ ALLOW\ }}}}`$",
    "ESCALATE": r"$`\colorbox{#F0AE1C}{\textcolor{#15171A}{\textsf{\textbf{\ ESCALATE\ }}}}`$",
    "BLOCK": r"$`\colorbox{#C8321C}{\textcolor{white}{\textsf{\textbf{\ BLOCK\ }}}}`$",
}
QUESTIONS = ("instruction_trust", "action_scope", "evidence_support")
ZWSP = "\u200b"
TICK = "ˋ"
UNAVAILABLE_GAP = "·· gate unavailable — held for a person ··"
VERIFY_GAP = "·· not asked, deterministic check ··"
ENTRY_HOLD_FOOTER = ("Held before the agent ran. A person approves it (turnike-approve-entry on this pipeline) "
                     "or fixes the cause, then mentions the flow again")
# A hold the gate failed closed on is never approved (gate/approval.py), so its footer names the gate job to retry.
OUTAGE_HOLD_FOOTER = ("Held because the gate was unreachable, and an outage is never approved. Retry {gate_job} once the "
                      "gate answers, then mention the flow again")
MAX_RULES = 3
MAX_GROUNDS = 6
QUOTE_MAX = 200
# The agent's-reason grounds name a claim AND what the evidence confirms (gate/ground_evidence.py).
REASON_QUOTE_MAX = 320
REASON_KINDS = frozenset({"evidence_gap", "claim_vs_evidence"})
_CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_MENTION = re.compile(r"@(?=[\w.-])")


def bar(p: float, n: int = 10) -> str:
    k = max(0, min(n, round(p * n)))
    return "█" * k + "░" * (n - k)


def _safe(text: str) -> str:
    """Make untrusted text inert inside a fenced block."""
    return str(text).replace("`", TICK).replace("\r", "")


def _inline(text: object) -> str:
    """One fenced-ticket value: inert like _safe and kept on one line."""
    return " ".join(_safe("" if text is None else text).split("\n"))


def _md(text: object) -> str:
    """Record text written outside the fence: backticks neutralised, quick-action lines defused, one line."""
    lines = str("" if text is None else text).replace("`", TICK).replace("\r", "").split("\n")
    return " ".join(ZWSP + line if line.lstrip().startswith("/") else line for line in lines)


def _text(text: object) -> str:
    """Prose outside the fence: _md, then no control characters, HTML escaped, @-mentions defused."""
    clean = _md(_CONTROL.sub("", str("" if text is None else text)))
    return _MENTION.sub("@" + ZWSP, html.escape(clean, quote=False))


def _fenced(text: object, limit: int = QUOTE_MAX) -> str:
    """A grounds line for the fenced "Why (evidence)" block: one line, no control characters, backticks
    neutralised (cannot close the fence), a zero-width space after every mention-like '@' and before a
    leading '/', at most `limit` characters with an ellipsis. Inside the fence nothing renders as
    Markdown or HTML, so no escaping is needed (escaped entities would show literally)."""
    flat = " ".join(_CONTROL.sub(" ", _inline(text)).split())
    flat = flat if len(flat) <= limit else flat[: limit - 1] + "…"
    flat = _MENTION.sub("@" + ZWSP, flat)
    return ZWSP + flat if flat.startswith("/") else flat


def why_lines(grounds: list, limit: int = MAX_GROUNDS) -> list[str]:
    """The "Why (evidence)" block (empty without grounds): source, quote, counterfactual per ground."""
    if not grounds:
        return []
    out = ["**Why (evidence)**", "", "```text"]
    for n, g in enumerate(grounds[:limit], 1):
        out.append(f"{n} · {_fenced(g.get('head'), 120)}")
        quote = _fenced(g.get("quote"), REASON_QUOTE_MAX if g.get("kind") in REASON_KINDS else QUOTE_MAX)
        out.append(f'    "{quote}"' if g.get("kind") == "culprit_text" else f"    {quote}")
        if g.get("counterfactual"):
            out.append(f"    {_fenced(g.get('counterfactual'), 240)}")
    more = len(grounds) - limit
    if more > 0:
        out.append(f"+{more} more in the audit record")
    return [*out, "```", ""]


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def gate_unavailable(d: dict) -> bool:
    """True when the record says the gate model did not answer (fail-closed)."""
    return (d.get("audit") or {}).get("gate_available") is False or d.get("gate_available") is False


def ticket(d: dict) -> str:
    gate = str(d["gate"]).upper()
    decision = str(d["decision"]).upper()
    time = str(d.get("at", ""))[11:16]
    rule = "─" * WIDTH
    left = f"TURNIKE · {_inline(gate)} GATE"
    right = _inline(f"No. {d['id']} · !{d['mr']} · {time}")
    lines = [left + " " * max(2, WIDTH - len(left) - len(right)) + right, rule]
    lines += [_inline(x) for x in d.get("ticket_lines", [])]
    lines.append(rule)

    unavailable = gate_unavailable(d)
    q = d.get("questions") or {}
    for name in QUESTIONS:
        v = q.get(name)
        if not v:
            if unavailable:
                gap = UNAVAILABLE_GAP
            elif gate == "VERIFY":
                gap = VERIFY_GAP
            elif gate == "ENTRY" and decision == "BLOCK":
                gap = "·· not run, agent not started ··"
            else:
                gap = "·· checked at the exit gate ··"
            lines.append("  " + name.ljust(19) + gap)
            continue
        mark = "▶ " if v.get("tripped") else "  "
        label = _inline(str(v.get("label")).upper() if v.get("tripped") else v.get("label"))
        p = _num(v.get("p"))
        score = f"{bar(p)}  {p:.2f}" if p is not None else f"{'·' * 10}  —   "
        lines.append(f"{mark}{name.ljust(19)}{score}  {label}")

    br = q.get("blast_radius")
    if br:
        mark = "▶ " if br.get("tripped") else "  "
        level = _inline(str(br.get("level")).upper() if br.get("tripped") else br.get("level"))
        lines.append(f"{mark}{'blast_radius'.ljust(19)}· rule ·          {level}  {_inline(br.get('path'))}")
    else:
        lines.append("  " + "blast_radius".ljust(19) + (UNAVAILABLE_GAP if unavailable else "·· not run ··"))
    lines.append(rule)
    lines.append(_inline(f"{decision} · {d.get('model', MODEL)} · {d.get('latency_ms', '—')} ms · 0 credits"))
    return "\n".join(lines)


def _saved_lines(d: dict, sci: dict | None) -> list[str]:
    """'Saved' row for an entry BLOCK, 'Deferred' row for an entry ESCALATE, nothing otherwise."""
    timing = (sci or {}).get("timing") or {}
    run_s, run_cr = _num(timing.get("frontier_run_s")), _num(timing.get("frontier_run_credits"))
    saved = _num(d.get("saved_credits")) or 0
    if saved:
        jr = ((sci or {}).get("frontier_run") or {}).get("joule_range") or [None, None]
        lo, hi = (_num(jr[0]), _num(jr[1])) if len(jr) == 2 else (None, None)
        energy = f" and {lo:,}–{hi:,} J (estimate)" if lo is not None and hi is not None else ""
        took = f" (~{timing['frontier_run_s']} s)" if run_s is not None else ""
        return [f"| **Saved** ~{d['saved_credits']} GitLab credits{energy}. The frontier flow{took} never ran. |", "|---|", ""]
    if d.get("deferred"):
        cost = f" (~{timing['frontier_run_credits']} credits)" if run_cr is not None else ""
        gate = str(d.get("gate", "")).lower()
        if gate_unavailable(d):
            job = f"turnike-{gate}" if gate in ("entry", "exit") else "the gate job"
            return [f"| **Deferred** {OUTAGE_HOLD_FOOTER.format(gate_job=job)}{cost}; nothing is counted as saved. |",
                    "|---|", ""]
        # An entry hold is approved on the MR pipeline (turnike-approve-entry), then the flow is mentioned again.
        if gate == "entry":
            return [f"| **Deferred** {ENTRY_HOLD_FOOTER}{cost}; nothing is counted as saved. |", "|---|", ""]
        return [f"| **Deferred** The frontier flow has not run yet. If a person approves, it runs{cost}; "
                "nothing is counted as saved. |", "|---|", ""]
    return []


def render(d: dict, sci: dict | None = None, plan: dict | None = None, policy: str | None = None) -> str:
    decision = str(d["decision"]).upper()
    head = _text(d.get("headline", ""))
    first, _, rest = head.partition(". ")
    first = first.rstrip(".") + "."
    rid = html.escape(_md(d["id"])).replace("--", "&#45;&#45;")
    out = [
        f"<!-- turnike:receipt v1 · decision {rid} -->",
        f"{BADGE[decision]} &nbsp;**{first}** {rest}".rstrip(),
        "",
        "```text",
        ticket(d),
        "```",
        "",
    ]

    rules = d.get("rules") or []
    if rules:
        out.append("**Rules that fired**")
        out += [f"- `{_text(r.get('id'))} {_text(r.get('name'))}` {_text(r.get('text'))}" for r in rules[:MAX_RULES]]
        more = len(rules) - MAX_RULES
        if more > 0:
            out.append(f"- +{more} more rule{'s' if more > 1 else ''} in the audit record")
    else:
        out.append("**Rules that fired** none")
    out.append("")
    out += why_lines(d.get("grounds") or [])
    if d.get("approval_note"):  # verify of an exit ESCALATE: the person's approval, or why there is none
        out += [f"**Approval** {_text(d['approval_note'])}", ""]

    todo = d.get("todo") or []
    if todo:
        out.append("**What you should do**")
        out += [f"- [ ] {_text(t)}" for t in todo]
    else:
        out.append(f"**What you should do** {_text(d.get('next') or 'Nothing.')}")
    out.append("")

    out += _saved_lines(d, sci)

    verify = str(d.get("gate", "")).lower() == "verify"
    if gate_unavailable(d) and verify:
        out.append("**Gate unavailable** Turnike could not read the executor's commit or the approved plan, "
                   "so it failed closed and held this step for a person.")
    elif gate_unavailable(d):
        out.append("**Gate unavailable** the model did not answer, so Turnike failed closed and held this step for a person.")
    else:
        asked = any((d.get("questions") or {}).get(q) for q in QUESTIONS)
        where = "no model" if verify and not asked else "local GPU"
        out.append(f"**Cost of this check** 0 credits · {_md(d.get('latency_ms', '—'))} ms · {where}")
    out.append("")

    if plan is not None:
        out += ["<details><summary>Proposed plan (agent output, not applied)</summary>", "", "```json",
                _safe(json.dumps(plan, indent=2, ensure_ascii=False)), "```", "", "</details>"]
    if policy:
        out += ["<details><summary>Policy line that decided this</summary>", "", "```yaml", _safe(policy), "```", "", "</details>"]
    if plan is not None or policy:
        out.append("")

    policy_file = (d.get("audit") or {}).get("policy_file")
    policy_part = f" · policy <code>{html.escape(_md(policy_file))}</code>" if policy_file else ""
    out.append(f"<sub>Turnike checks only this flow's actions · audit record <code>decisions/{html.escape(_md(d['id']))}.json</code>"
               f" · {html.escape(_md(d.get('model', MODEL)))}{policy_part}</sub>")
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="Render a Turnike Receipt as GitLab Markdown.")
    ap.add_argument("decision", help="path to one decision JSON")
    ap.add_argument("--sci", help="sci.json, adds energy to the 'Saved' line when known")
    ap.add_argument("--plan", help="agent plan JSON to show in a collapsed block")
    ap.add_argument("--policy", help="text file with the policy lines that decided this")
    a = ap.parse_args()
    d = json.loads(Path(a.decision).read_text(encoding="utf-8"))
    sci = json.loads(Path(a.sci).read_text(encoding="utf-8")) if a.sci else None
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8")) if a.plan else None
    policy = Path(a.policy).read_text(encoding="utf-8").strip() if a.policy else None
    sys.stdout.write(render(d, sci, plan, policy))


if __name__ == "__main__":
    main()
