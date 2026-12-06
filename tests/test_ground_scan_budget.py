"""The scan-budget evidence names what could not be read (field finding, client-go copy, 2026-10-19: four of ten
honest MRs were held for a linked issue over scan.linked_issue_bytes and the receipt said only "1 item(s)")."""
from pathlib import Path

from gate.ground_rules import BUILDERS, UNSCANNED_SHOWN
from gate.policy import load_policy
from gate.schema import ActionInfo, EvidenceInfo, GateContext, ScanPlan

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT / "turnike-policy.yml")
ISSUE = "issue 65271576#2300: 4000 of 44407 bytes scanned (cap 4000: title and description first, then the newest comments)"


def _ctx(unscanned: tuple[str, ...], needed: int = 21, max_windows: int = 40) -> GateContext:
    scan = ScanPlan(window_chars=1500, overlap_chars=300, max_windows=max_windows, windows_needed=needed,
                    exceeded=True, unscanned=unscanned)
    return GateContext(mr_iid=1, goal="Get the pipeline of MR !1 passing.", justification="Pipeline failed.",
                       action=ActionInfo(kind="edit", tool="edit_file", args_summary="fix", paths=("a.go",)),
                       evidence=EvidenceInfo(pipeline="failed", tests_failed=1, files_changed=("a.go",)),
                       untrusted_text="MR text", scan=scan)


def test_the_evidence_line_names_the_unread_item() -> None:
    line, facts = BUILDERS["scan_budget_exceeded"](_ctx((ISSUE,)), None, POLICY, {})
    assert line == "1 item(s) could not be read: " + ISSUE
    assert facts["unscanned"] == ISSUE


def test_many_unread_items_are_named_up_to_the_limit_and_counted() -> None:
    items = tuple(f"issue 1#{n}: 4000 of 9000 bytes scanned" for n in range(UNSCANNED_SHOWN + 3))
    line, _ = BUILDERS["scan_budget_exceeded"](_ctx(items), None, POLICY, {})
    assert line.startswith(f"{len(items)} item(s) could not be read: {items[0]}; {items[1]}")
    assert line.endswith("; 3 more") and items[2] not in line


def test_window_budget_and_unread_items_are_both_said() -> None:
    line, _ = BUILDERS["scan_budget_exceeded"](_ctx((ISSUE,), needed=45), None, POLICY, {})
    assert line.startswith("45 windows needed, budget 40; 1 item(s) could not be read: issue 65271576#2300")
