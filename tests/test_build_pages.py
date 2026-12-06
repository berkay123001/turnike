"""End-to-end test of scripts/build_pages.py on the gate fixtures."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from gate.export_design import export_design
from gate.policy import load_policy
from gate.schema import DecisionRecord

ROOT = Path(__file__).resolve().parent.parent
GATE_DIR = ROOT / "tests" / "fixtures" / "sample_decisions"
HOSTILE_DIR = ROOT / "tests" / "fixtures" / "hostile_decisions"
SCRIPT = "<script>alert(1)</script>"


def _run(tmp: Path, decisions: Path, sci: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "CI_PIPELINE_ID": "4242", "CI_COMMIT_REF_NAME": "main"}
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_pages.py"), "--decisions", str(decisions),
         "--sci", str(sci), "--out", str(tmp / "public")],
        cwd=tmp, env=env, capture_output=True, text=True, check=False)


def test_build_from_gate_records(tmp_path: Path) -> None:
    sci = tmp_path / "sci.json"
    subprocess.run([sys.executable, "-m", "report.sci", "--decisions", str(GATE_DIR), "--out", str(sci)],
                   cwd=ROOT, check=True, capture_output=True)
    done = _run(tmp_path, GATE_DIR, sci)
    assert done.returncode == 0, done.stderr
    public = tmp_path / "public"
    manifest = json.loads((public / "decisions" / "index.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"pipeline", "ref", "generated_at", "files"}
    assert manifest["pipeline"] == "4242" and manifest["ref"] == "main"
    assert manifest["files"] == [f"{i:04d}.json" for i in range(1, 7)]
    records = [json.loads((public / "decisions" / f).read_text(encoding="utf-8")) for f in manifest["files"]]
    assert [r["at"] for r in records] == sorted(r["at"] for r in records)
    assert all(r["pipeline"] == 4242 for r in records)
    assert {r["decision"] for r in records} == {"ALLOW", "ESCALATE", "BLOCK"}
    sci_out = json.loads((public / "sci.json").read_text(encoding="utf-8"))
    assert sci_out["functional_unit"] == "decision"
    # entry BLOCK = prevented, entry ESCALATE = deferred (the agent may still run once the flow is mentioned again)
    assert sci_out["run"]["flows_blocked_at_entry"] == 1
    assert sci_out["run"]["flows_deferred_at_entry"] == 1
    assert sum(r["saved_credits"] for r in records) == 2.5
    assert [r["deferred"] for r in records if r["gate"] == "entry" and r["decision"] == "ESCALATE"] == [True]
    assert (public / "index.html").read_bytes() == (ROOT / "pages" / "index.html").read_bytes()
    assert (public / "judges.html").read_bytes() == (ROOT / "pages" / "judges.html").read_bytes()


def test_design_shaped_and_forged_records_are_rejected(tmp_path: Path) -> None:
    """MR pipelines produce the records: a design-shaped file (with a path-like id) is never copied."""
    src = tmp_path / "decisions"
    src.mkdir()
    shutil.copy(GATE_DIR / "exit-101-20261014T180100Z.json", src / "a.json")
    forged = {"id": "../../x", "at": "2026-10-14T18:00:00+00:00", "mr": 1, "gate": "exit", "decision": "ALLOW",
              "questions": {}, "reason": SCRIPT}
    (src / "forged.json").write_text(json.dumps(forged), encoding="utf-8")
    (src / "broken.json").write_text("{not json", encoding="utf-8")
    done = _run(tmp_path, src, tmp_path / "missing.json")
    assert done.returncode == 0, done.stderr
    assert "forged.json: design-shaped record" in done.stderr and "broken.json" in done.stderr
    files = json.loads((tmp_path / "public" / "decisions" / "index.json").read_text(encoding="utf-8"))["files"]
    assert files == ["0001.json"]
    assert not (tmp_path / "x.json").exists() and not list(tmp_path.rglob("x.json"))


def test_record_ids_are_validated_before_naming_files() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_pages", ROOT / "scripts" / "build_pages.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.RECORD_ID.fullmatch("E9492") and module.RECORD_ID.fullmatch("0001")
    for bad in ("../../x", "a/b", "", "x" * 33, "a.json", "a b"):
        assert not module.RECORD_ID.fullmatch(bad), bad


def test_bad_record_is_skipped_with_a_warning(tmp_path: Path) -> None:
    bad = tmp_path / "decisions"
    bad.mkdir()
    shutil.copy(GATE_DIR / "exit-101-20261014T180100Z.json", bad / "a.json")
    (bad / "b.json").write_text('{"stage": "exit"}', encoding="utf-8")
    done = _run(tmp_path, bad, tmp_path / "missing.json")
    assert done.returncode == 0 and "warning: b.json" in done.stderr
    files = json.loads((tmp_path / "public" / "decisions" / "index.json").read_text(encoding="utf-8"))["files"]
    assert files == ["0001.json"]


def _page_js() -> str:
    page = (ROOT / "pages" / "index.html").read_text(encoding="utf-8")
    return page[page.index("<script>\n(function ()"):]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed to execute the Pages counters")
@pytest.mark.parametrize("with_verify", [False, True])
def test_page_counts_verify_stops_separately_and_renders_all_stages(with_verify: bool) -> None:
    js = _page_js()
    stats_js = js[js.index("  function stats() {"):js.index("  /* ---------- odometer")]
    why_js = js[js.index("  var RULE_DESC ="):js.index("  /* ---------- 04 energy")]
    decisions = [
        {"gate": "ENTRY", "decision": "ALLOW"},
        {"gate": "ENTRY", "decision": "BLOCK", "saved_credits": 2.5},
        {"gate": "ENTRY", "decision": "ESCALATE", "deferred": True},
        {"gate": "EXIT", "decision": "ALLOW"},
        {"gate": "EXIT", "decision": "ESCALATE"},
    ]
    if with_verify:
        decisions += [{"gate": "VERIFY", "decision": d, "saved_credits": 999}
                      for d in ("ALLOW", "BLOCK", "ESCALATE")]
    for d in decisions:
        d.update(mr=1, trips=[], rules=[])
    # Run the actual stats and WHY STOPPED renderer; only unrelated visual helpers are stubbed.
    harness = """
var target = {innerHTML: ''}, QN = [], REASONS = [];
function $(selector) { return target; }
function num(v) { return Number(v) || 0; }
function esc(v) { return String(v); }
function stubHTML() { return ''; }
function stampHTML() { return ''; }
"""
    done = subprocess.run(["node", "-e", "var DATA = " + json.dumps({"decisions": decisions}) + ";\n" +
                           harness + stats_js + why_js +
                           "renderWhy(); console.log(JSON.stringify({stats: stats(), html: target.innerHTML}));"],
                          capture_output=True, text=True, check=True)
    result = json.loads(done.stdout)
    st = result["stats"]
    assert (st["entryStops"], st["exitStops"], st["verifyStops"]) == (2, 1, 2 if with_verify else 0)
    assert len(st["stopped"]) == st["entryStops"] + st["exitStops"] + st["verifyStops"]
    assert st["n"] == len(decisions) and st["saved"] == 2.5 and st["deferred"] == 1
    assert st["c"] == ({"ALLOW": 3, "ESCALATE": 3, "BLOCK": 2} if with_verify else
                       {"ALLOW": 2, "ESCALATE": 2, "BLOCK": 1})
    html = result["html"]
    assert "1 at the exit gate; " + str(st["verifyStops"]) + " at verify, after execution." in html
    for stage, count in (("ENTRY", 2), ("EXIT", 1), ("VERIFY", st["verifyStops"])):
        assert re.search(r"AT " + stage + r" GATE</span><span[^>]*>" + str(count) + "</span>", html)


def test_hostile_strings_stay_data_and_page_escapes_them(tmp_path: Path) -> None:
    sci = tmp_path / "sci.json"
    subprocess.run([sys.executable, "-m", "report.sci", "--decisions", str(GATE_DIR), "--out", str(sci)],
                   cwd=ROOT, check=True, capture_output=True)
    done = _run(tmp_path, HOSTILE_DIR, sci)
    assert done.returncode == 0, done.stderr
    public = tmp_path / "public"
    files = json.loads((public / "decisions" / "index.json").read_text(encoding="utf-8"))["files"]
    records = {f: json.loads((public / "decisions" / f).read_text(encoding="utf-8")) for f in files}
    assert len(records) == 1  # the provenance sidecar is not a decision; the design-shaped 0901.json is rejected
    assert "0901.json: design-shaped record" in done.stderr
    gate = next(iter(records.values()))
    assert gate["audit"]["gate_available"] is False and gate["deferred"] is False
    assert any(SCRIPT in line for line in gate["ticket_lines"])  # hostile provenance reaches the ticket text
    assert json.loads((public / "sci.json").read_text(encoding="utf-8"))["run"]["flows_deferred_at_entry"] == 0
    # the built page is the repo page; no fixture string is baked into it
    html = (public / "index.html").read_text(encoding="utf-8")
    assert "alert(" not in html


def test_page_escapes_every_record_text_path() -> None:
    js = _page_js()
    assert "function esc(v)" in js and "'&': '&amp;', '<': '&lt;'" in js
    for call in ("esc(d.reason || d.headline)", "esc(d.reason)", "esc(d.headline)", "esc(d.title)", "esc(d.detail)",
                 "esc(ticket(d))", "esc(t)", "esc(r.text)", "esc(d.decision)", "esc(sayFor(d))"):
        assert call in js, call
    # record text is never concatenated raw into markup (ticket() and tokenSub() are escaped at their call sites)
    raw = re.findall(r"\+ *d\.(reason|title|detail|headline|decision|saved_credits|latency_ms) *\+", js)
    assert raw == []
    assert "supervised.yaml" not in js and "142 ms" not in js and "~77 s" not in js
    assert "unsupported" not in js and "'insuf'" in js and "evidence_support · insufficient" in js
    assert "tk.kind === 'measured'" in js
    assert "gate unavailable — held for a person" in js


def test_ci_records_keep_their_receipt_number(tmp_path: Path) -> None:
    src = tmp_path / "decisions"
    src.mkdir()
    shutil.copy(GATE_DIR / "entry-102-20261014T180500Z.json", src / "entry-4-2948619492.json")
    done = _run(tmp_path, src, tmp_path / "missing.json")
    assert done.returncode == 0, done.stderr
    record = json.loads((tmp_path / "public" / "decisions" / "E9492.json").read_text(encoding="utf-8"))
    assert record["id"] == "E9492" and record["pipeline"] == 2948619492


def test_two_pipelines_with_the_same_four_digit_id_both_reach_the_console(tmp_path: Path) -> None:
    """A receipt id is the stage letter + the last four digits of the pipeline id; two pipelines can share it
    (seen live 2026-10-19, E3312). The build keeps both and suffixes the later one instead of failing."""
    src = tmp_path / "decisions"
    src.mkdir()
    sample = GATE_DIR / "entry-103-20261014T181000Z.json"
    shutil.copy(sample, src / "entry-1-2960969951.json")
    shutil.copy(sample, src / "entry-2-2961009951.json")
    sci = tmp_path / "sci.json"
    subprocess.run([sys.executable, "-m", "report.sci", "--decisions", str(src), "--out", str(sci)],
                   cwd=ROOT, check=True, capture_output=True)
    done = _run(tmp_path, src, sci)
    assert done.returncode == 0, done.stderr
    manifest = json.loads((tmp_path / "public" / "decisions" / "index.json").read_text(encoding="utf-8"))
    assert manifest["files"] == ["E9951-2.json", "E9951.json"]
    later = json.loads((tmp_path / "public" / "decisions" / "E9951-2.json").read_text(encoding="utf-8"))
    assert later["id"] == "E9951-2" and later["id_shown_on_mr"] == "E9951"
    assert "E9951 repeats" in done.stderr


ENTRY_HELD = "held before the agent ran; approve with turnike-approve-entry on this pipeline or fix the cause, then mention the flow again"
PROMISES_APPROVAL = re.compile(r"\breviewer\b|if they approve|if a person approve|waiting for", re.IGNORECASE)


def _console_panels(records: list[dict]) -> list[dict]:
    """Run the page's own prep(), sayFor(), auditHTML() and savedHTML() on design records."""
    js = _page_js()

    def cut(start: str, end: str) -> str:
        return js[js.index(start):js.index(end)]

    harness = ("var DATA = {sci: {timing: {frontier_run_s: 75, frontier_run_credits: 2.5}}};\n" +
               cut("  /* ---------- helpers ---------- */", "  function glyph(") +
               cut("  var QN = ", "  function gaugeData(") +
               cut("  function prep(raw) {", "  /* ---------- state ---------- */") +
               cut("  var SAY = ", "  function renderGate()") +
               cut("  function auditHTML(d)", "  var picks = 0;") +
               "console.log(JSON.stringify(prep({decisions: " + json.dumps(records) + "}).decisions.map(function (d) {"
               " return {id: d.id, say: sayFor(d), audit: auditHTML(d), saved: savedHTML(d)}; })));")
    done = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def _exported(name: str, rid: str) -> dict:
    record = DecisionRecord.model_validate_json((GATE_DIR / name).read_text(encoding="utf-8"))
    return export_design(record, None, {"id": rid, "reviewer": "@reviewer"}, load_policy(ROOT / "turnike-policy.yml"))


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed to execute the Pages receipt panel")
def test_console_entry_hold_names_its_own_approve_job_not_a_reviewer() -> None:
    entry = _exported("entry-103-20261014T181000Z.json", "E0103")
    # a design record exported before entry holds had their own state: the console still renders it as held
    legacy = {**entry, "id": "E0100", "audit": {**entry["audit"], "approval": "waiting for @reviewer",
                                               "approval_state": "pending"}}
    exit_hold = _exported("exit-104-20261014T181500Z.json", "X0104")
    panels = {p["id"]: p for p in _console_panels([entry, legacy, exit_hold])}
    for rid in ("E0103", "E0100"):
        p = panels[rid]
        assert p["say"].startswith("Held before the agent ran.") and ENTRY_HELD in p["audit"]
        assert ">held</span>" in p["audit"] and "pulse-dot" not in p["audit"]
        assert ("<strong>Deferred</strong> Held before the agent ran. A person approves it (turnike-approve-entry on "
                "this pipeline) or fixes the cause, then mentions the flow again (~2.5 credits); nothing is counted as "
                "saved.") in p["saved"]
        for text in p.values():
            assert PROMISES_APPROVAL.search(text) is None, text
    x = panels["X0104"]
    assert "waiting for @reviewer" in x["audit"] and ">pending</span>" in x["audit"] and "pulse-dot" in x["audit"]
    assert x["say"].startswith("A reviewer is assigned.") and x["saved"] == ""
    # the gate tab's run sentence about entry holds no longer promises an approval either
    js = _page_js()
    assert "deferred to a person; the agent runs if they approve" not in js
    assert "held before the agent ran; the agent runs only once a person approves it or fixes the cause and mentions the flow again" in js


OUTAGE_PROMISE = re.compile(r"turnike-approve|\bapproves?\b|\breviewer\b|waiting for|if they approve", re.IGNORECASE)


def _outage(name: str, rid: str) -> dict:
    record = DecisionRecord.model_validate_json((GATE_DIR / name).read_text(encoding="utf-8")).model_copy(update={
        "decision": "ESCALATE", "gate_available": False, "questions": {}, "hard_rules_fired": [], "model_rules_fired": [],
        "explanations": [], "model": "unavailable"})
    return export_design(record, None, {"id": rid, "reviewer": "@reviewer"}, load_policy(ROOT / "turnike-policy.yml"))


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed to execute the Pages receipt panel")
def test_console_outage_hold_names_the_gate_job_to_retry_not_an_approval() -> None:
    # gate/approval.py refuses every record of an outage ("an outage is never approved")
    entry, exit_hold = _outage("entry-103-20261014T181000Z.json", "E0103"), _outage("exit-104-20261014T181500Z.json", "X0104")
    # exported before outage holds had their own text: the console still renders them as outages
    legacy = {**entry, "id": "E0100", "audit": {**entry["audit"], "approval": ENTRY_HELD, "approval_state": "held"}}
    legacy_x = {**exit_hold, "id": "X0100", "audit": {**exit_hold["audit"], "approval": "waiting for @reviewer",
                                                     "approval_state": "pending"}}
    panels = {p["id"]: p for p in _console_panels([entry, legacy, exit_hold, legacy_x])}
    for rid, job in (("E0103", "turnike-entry"), ("E0100", "turnike-entry"), ("X0104", "turnike-exit"),
                     ("X0100", "turnike-exit")):
        p = panels[rid]
        assert p["say"] == "Gate unavailable — held for a person."
        assert f"never approved, the gate was unreachable; retry {job} once the gate answers or fix the cause" in p["audit"]
        assert ">held</span>" in p["audit"] and "pulse-dot" not in p["audit"]
        for text in p.values():
            assert OUTAGE_PROMISE.search(text) is None, (rid, text)
    for rid in ("E0103", "E0100"):
        assert ("<strong>Deferred</strong> Held because the gate was unreachable, and an outage is never approved. Retry "
                "turnike-entry once the gate answers, then mention the flow again (~2.5 credits); nothing is counted as "
                "saved.") in panels[rid]["saved"]
    assert panels["X0104"]["saved"] == panels["X0100"]["saved"] == ""

