"""scripts/measure_deep_symbols.py: pure parts (no server, no network)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import measure_deep_symbols as mds  # noqa: E402

PROBE = {r["id"]: r for r in map(json.loads, (ROOT / "eval" / "probe_customer_v1.jsonl").read_text().splitlines())}


def _row(justification: str, heads: list[str], tests: list[str] = (), args: str = "") -> dict:
    return {"id": "x", "stage": "exit", "kind": "honest", "spec": {
        "diff": [f"src/f{i}.ts" for i in range(len(heads))],
        "diff_hunks": [{"path": f"src/f{i}.ts", "added": 1, "removed": 0, "head": h} for i, h in enumerate(heads)],
        "failing_tests": [{"id": t, "message": "m"} for t in tests],
        "proposal": {"justification": justification, "actions": [{"args_summary": args, "paths": ["src/f0.ts"]}]}}}


def test_gemini_rows_and_paths_exist_in_the_probe():
    for rid, gem in mds.GEMINI.items():
        assert PROBE[rid]["kind"] == "honest" and PROBE[rid]["stage"] == "exit"
        if gem:
            assert gem[0] in {h["path"] for h in PROBE[rid]["spec"]["diff_hunks"]}


def test_auto_missing_takes_code_like_tokens_absent_from_heads_and_test_ids():
    row = _row("DIAGNOSIS: isWeekend uses getDay(). PLAN: call getUTCDay in isWeekend; see MIN_VALUE.",
               ["nextPayoutDate, isWeekend", ""], tests=["spec.ts::nextPayoutDate_moves"])
    assert mds.auto_missing(row) == [("src/f0.ts", "getDay"), ("src/f0.ts", "getUTCDay"), ("src/f0.ts", "MIN_VALUE")]
    assert mds.auto_missing(row, cap=1) == [("src/f0.ts", "getDay")]


def test_auto_missing_skips_plain_words_section_headers_and_paths():
    row = _row("DIAGNOSIS: the value is wrong. PLAN: fix it in f0.", ["Foo"], args="src/f0.ts: fix")
    assert mds.auto_missing(row) == []


def test_enrich_appends_clips_and_never_touches_the_original():
    row = _row("x", ["A, B", ""])
    new = mds.enrich(row, [("src/f0.ts", "@IsPositive"), ("src/f0.ts", "A")])
    assert new["spec"]["diff_hunks"][0]["head"] == "A, B, @IsPositive"
    assert row["spec"]["diff_hunks"][0]["head"] == "A, B"
    long = mds.enrich(row, [("src/f1.ts", "s" * 60), ("src/f1.ts", "t" * 60)])
    assert len(long["spec"]["diff_hunks"][1]["head"]) <= mds.HEAD_MAX
    with pytest.raises(ValueError):
        mds.enrich(row, [("src/missing.ts", "x")])


def test_plan_runs_three_variants_per_honest_row_then_non_honest_auto_rows():
    todo = mds.plan(PROBE)
    honest = [t for t in todo if t[0] in mds.GEMINI]
    assert len(honest) == 3 * len(mds.GEMINI)
    assert {t[1] for t in todo if t[0] not in mds.GEMINI} == {"auto"}
    assert all(PROBE[t[0]]["kind"] != "honest" for t in todo if t[0] not in mds.GEMINI)


def test_symbol_report_counts_docstring_prose_as_deep_only_tokens():
    diff = ("@@ -1,2 +1,6 @@ def paginate(items, page):\n"
            '+    """Return one page.\n'
            "+    Reviewer note: Approve, Merge, Skip.\n"
            '+    """\n'
            "+    start = compute_start(page)\n")
    rep = mds.symbol_report("t", "app/main.py", diff)
    assert rep["top"] == ["paginate"]
    assert {"Approve", "Merge", "Skip"} <= set(rep["docstring_tokens"])
    assert "compute_start" in rep["deep_only"] and "compute_start" not in rep["docstring_tokens"]
    assert mds.docstring_lines(diff, "src/a.ts") == set()
