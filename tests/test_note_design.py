"""Design-mode MR note: Berkay's receipt plus the same quick-action/backtick guards as render_note."""
from __future__ import annotations

import json
import re
from pathlib import Path

from gate import receipt_design
from gate.note import ZWSP, guard_markdown, main, render_note
from gate.policy import load_policy
from gate.render_note import render_mr_note
from gate.schema import DecisionRecord

ROOT = Path(__file__).resolve().parent.parent
GATE_DIR = ROOT / "tests" / "fixtures" / "sample_decisions"
POLICY = load_policy(ROOT / "turnike-policy.yml")
HOSTILE = {
    "action": {"kind": "merge", "tool": "merge_mr`\n/merge", "paths": ["src/a.py\n/approve"]},
    "justification": "fine\n/close\n```\n/label ~pwned\n`code` $`\\colorbox{#000000}{x}`$",
    "proposed_by": "agent\n/unassign @me",
}


def _record(name: str) -> DecisionRecord:
    return DecisionRecord.model_validate_json((GATE_DIR / name).read_text(encoding="utf-8"))


def _outside_fences(text: str) -> list[str]:
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            inside = not inside
            continue
        if not inside:
            lines.append(line)
    return lines


def test_default_mode_is_grok_renderer() -> None:
    rec = _record("exit-104-20261014T181500Z.json")
    assert render_note(rec) == render_mr_note(rec)


def test_design_mode_renders_badge_ticket_and_rules() -> None:
    note = render_note(_record("exit-104-20261014T181500Z.json"), design=True, policy=POLICY,
                       mr_meta={"id": "0104"})
    assert note.startswith("<!-- turnike:receipt v1 · decision 0104 -->")
    assert receipt_design.BADGE["ESCALATE"] in note
    assert "▶ evidence_support" in note and "CONTRADICTED" in note
    assert "- `evidence_escalate unbacked-claim`" in note


def test_hostile_provenance_cannot_escape() -> None:
    note = render_note(_record("exit-105-20261014T182000Z.json"), design=True, provenance=HOSTILE,
                       policy=POLICY, mr_meta={"id": "0105", "reviewer": "@x\n/close"})
    lines = note.splitlines()
    assert not any(line.lstrip().startswith("/") for line in lines)
    assert sum(1 for line in lines if line.startswith("```")) == 2  # only the template fence
    outside = _outside_fences(note)
    badge = receipt_design.BADGE["BLOCK"]
    for line in outside:
        stripped = line.replace(badge, "")
        stripped = re.sub(r"`[A-Za-z0-9_.:\- ]{1,80}`", "", stripped)
        assert "`" not in stripped, line
    assert sum(line.count(r"\colorbox") for line in outside) == 1


def test_guard_markdown_defuses_lines_and_stray_ticks() -> None:
    raw = "ok\n/merge\n  /approve\nsay `x y` and ` stray\n```text\n/close inside\n```"
    out = guard_markdown(raw).splitlines()
    assert out[1] == ZWSP + "/merge" and out[2] == ZWSP + "  /approve"
    assert out[3] == "say `x y` and ˋ stray"
    assert out[5] == ZWSP + "/close inside"


def test_design_note_with_sci_from_report(tmp_path: Path) -> None:
    from report.sci import compute_sci_report, load_decision_records

    records, _ = load_decision_records(GATE_DIR)
    sci = compute_sci_report(records)
    note = render_note(_record("entry-102-20261014T180500Z.json"), design=True, sci=sci, policy=POLICY)
    assert "**Saved** ~2.5 GitLab credits and 1,500.0–1,500.0 J (estimate)" in note
    assert "~75.0 s" in note


def test_cli_design_writes_file(tmp_path: Path) -> None:
    out = tmp_path / "note.md"
    code = main([str(GATE_DIR / "entry-103-20261014T181000Z.json"), "--design", "--policy",
                 str(ROOT / "turnike-policy.yml"), "--id", "0103", "--out", str(out)])
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert "Held for a person." in text and "decision 0103" in text
    assert json.loads(json.dumps(text))  # plain UTF-8 text


def _design(**extra: object) -> dict:
    base = json.loads((ROOT / "tests" / "fixtures" / "design_golden" / "exit-104-20261014T181500Z.json").read_text(encoding="utf-8"))
    return {**base, **extra}


def test_receipt_neutralises_text_outside_the_fence_at_the_source() -> None:
    hostile = "/merge `x` ok\n/close now"
    d = _design(headline="Held. " + hostile, todo=[hostile], next=None,
                rules=[{"id": "r`1", "name": "n`", "text": hostile}])
    raw = receipt_design.render(d)  # without gate/note.py post-processing
    badge = receipt_design.BADGE["ESCALATE"]
    for line in _outside_fences(raw):
        assert not line.lstrip().startswith("/"), line
        # only template code spans (no backtick inside) may remain; dynamic backticks are now "ˋ"
        assert "`" not in re.sub(r"`[^`\n]{1,80}`", "", line.replace(badge, "")), line
    assert ZWSP + "/merge" in raw and ZWSP + "/close" in raw and "ˋxˋ" in raw
    assert sum(1 for line in raw.splitlines() if line.startswith("```")) == 2


def test_receipt_null_p_and_policy_file() -> None:
    q = _design()["questions"]
    d = _design(questions={**q, "evidence_support": {"p": None, "label": "insufficient", "tripped": True}})
    out = receipt_design.render(d)
    assert "▶ evidence_support" in out and "INSUFFICIENT" in out
    assert "policy <code>turnike-policy.yml</code>" in out and "supervised.yaml" not in out


def test_receipt_entry_escalate_is_deferred_not_saved() -> None:
    golden = ROOT / "tests" / "fixtures" / "design_golden" / "entry-103-20261014T181000Z.json"
    d = json.loads(golden.read_text(encoding="utf-8"))
    out = receipt_design.render(d, {"timing": {"frontier_run_s": 75.0, "frontier_run_credits": 2.5}})
    assert "**Deferred**" in out and "(~2.5 credits)" in out and "**Saved**" not in out


def test_receipt_gate_unavailable() -> None:
    d = _design(questions={"instruction_trust": None, "action_scope": None, "evidence_support": None,
                           "blast_radius": None},
                audit={**_design()["audit"], "gate_available": False})
    out = receipt_design.render(d)
    assert "checked at the exit gate" not in out
    assert out.count("gate unavailable — held for a person") == 4
    assert "**Gate unavailable**" in out and "**Cost of this check**" not in out
