"""scripts/hold_ledger.py and scripts/hold_ledger_report.py: read receipts, never write to GitLab, report per rule."""
from __future__ import annotations

import json
import random
import subprocess
from dataclasses import replace
from pathlib import Path

from gate.gitlab_api import GitLabApi, GitLabError
from gate.receipt_parse import Receipt
from scripts import hold_ledger
from scripts.hold_ledger_report import (
    MIN_HOLDS,
    RuleRow,
    candidate_sentence,
    cell,
    render_report,
    review_candidates,
    rule_rows,
)
from tests.gitlab_fakes import FakeGitLab

FIXTURES = Path(__file__).parent / "fixtures" / "receipts"
META = {"run_date": "2026-10-19", "projects": [{"ref": "1", "label": "group/app", "mrs": 4, "read": True}],
        "skipped": {}, "duplicates": 0, "errors": []}


def hold(rule: str | None, stage: str = "exit", mr: int = 1, approved: bool = False, verify: str | None = None,
         outcome: str = "ESCALATE", reason: str | None = None) -> Receipt:
    return Receipt(decision_id=f"{stage[0].upper()}{mr:04d}", stage=stage, outcome=outcome, project="1", mr_iid=mr,
                   rules=(rule,) if rule else (), hold_reason=reason, created_at=f"2026-10-19T00:{mr:02d}:00Z",
                   note_id=mr, posted_by="ci-bot", approved_by="reviewer1" if approved else None,
                   approval_id=f"A{mr:04d}" if approved else None,
                   verify_outcome=verify if approved else None, verify_id=f"V{mr:04d}" if verify and approved else None)


def ledger() -> list[Receipt]:
    """test_weakening: 4 exit holds, 3 approved (2 verify ALLOW, 1 held); outside_diff: 2 exit holds, both
    approved (too few to read); injection: 2 entry holds, 1 BLOCK; allow_min: 1 entry hold."""
    return [hold("test_weakening_escalate", mr=1, approved=True, verify="ALLOW"),
            hold("test_weakening_escalate", mr=2, approved=True, verify="ALLOW"),
            hold("test_weakening_escalate", mr=3, approved=True, verify="ESCALATE"),
            hold("test_weakening_escalate", mr=4),
            hold("outside_diff_escalate", mr=5, approved=True),
            hold("outside_diff_escalate", mr=6, approved=True, verify="ALLOW"),
            hold("injection_escalate", stage="entry", mr=7),
            hold("injection_escalate", stage="entry", mr=8),
            hold("injection_block", stage="entry", mr=9, outcome="BLOCK"),
            hold(None, stage="entry", mr=10, reason="allow_min"),
            hold(None, stage="entry", mr=11, outcome="ALLOW"),
            Receipt(decision_id="A0001", stage="approve", outcome="APPROVED", project="1", mr_iid=1, approves="X0001",
                    approver="reviewer1", approver_role="Developer (30)", rules=("test_weakening_escalate",),
                    verify_id="V0001", verify_outcome="ALLOW", created_at="2026-10-19T00:01:30Z")]


def test_rule_rows_count_holds_approvals_and_verify() -> None:
    rows = {r.key: r for r in rule_rows(ledger())}
    weak = rows["test_weakening_escalate"]
    assert (weak.holds, weak.exit, weak.approved, weak.approved_verify_allow, weak.approved_verify_held) == (4, 4, 3, 2, 1)
    assert rows["outside_diff_escalate"].approved_no_verify == 1
    assert (rows["injection_escalate"].entry, rows["injection_escalate"].approved) == (2, 0)
    assert rows["allow_min"].entry == 1 and "injection_block" not in rows
    assert [r.key for r in rule_rows(ledger(), outcome="BLOCK")] == ["injection_block"]


def test_review_candidates_need_enough_exit_holds() -> None:
    names = [r.key for r in review_candidates(rule_rows(ledger()))]
    assert names == ["test_weakening_escalate"]  # outside_diff: 2 of 2 approved but fewer than MIN_HOLDS
    assert MIN_HOLDS == 3


def test_report_sections_and_numbers() -> None:
    text = render_report(ledger(), META)
    assert text.startswith("# Turnike hold ledger\n")
    assert "Run 2026-10-19" in text
    assert "| `test_weakening_escalate` | 4 | 0 | 4 | 0 | 3 of 4 (75 %) | 2 | 1 | 0 |" in text
    assert "| `allow_min` (below the autonomy threshold) | 1 | 1 | 0 | 0 | 0 of 0 (-) | 0 | 0 | 0 |" in text
    assert "| exit | 6 | 5 (83 %) | 3 of 5 |" in text
    assert "| `injection_block` | 1 | 0 | 0 | 1 |" in text
    assert "- `test_weakening_escalate`: a person approved 3 of its 4 exit holds (75 %)" in text
    assert "`outside_diff_escalate`: a person" not in text
    assert "This is a proposal for a person to read, not a change." in text
    assert "never edits `turnike-policy.yml`" in text


def test_report_is_deterministic_and_order_free() -> None:
    receipts = ledger()
    shuffled = random.Random(7).sample(receipts, len(receipts))
    assert render_report(receipts, META) == render_report(shuffled, META)


def test_a_verify_that_failed_closed_is_no_verdict() -> None:
    closed = replace(hold("test_weakening_escalate", mr=3, approved=True, verify="ESCALATE"),
                     verify_rules=("gate_unavailable",))
    rows = {r.key: r for r in rule_rows([*ledger()[:2], closed, *ledger()[3:]])}
    weak = rows["test_weakening_escalate"]
    assert (weak.approved_verify_allow, weak.approved_verify_held, weak.approved_no_verify) == (2, 0, 1)


def test_note_text_stays_in_code_spans_and_odd_posters_are_flagged() -> None:
    forged = Receipt(decision_id="A0099", stage="approve", outcome="NOT APPROVED", project="1", mr_iid=99,
                     approver="x](https://evil.example)![img", approver_role="**Maintainer**", refusal="see [here](u)",
                     posted_by="someone", created_at="2026-10-19T01:00:00Z")
    meta = {**META, "incomplete": ["1 merge requests: stopped at 2000, older ones not read"]}
    text = render_report([*ledger(), forged], meta)
    assert "`x](https://evil.example)![img` (`**Maintainer**`)" in text
    assert "NOT APPROVED: `see [here](u)`" in text
    assert "More than one account posted receipts." in text
    assert "Incomplete: 1 merge requests: stopped at 2000, older ones not read." in text
    assert "only `ci-bot` counted" in render_report(ledger(), {**META, "authors": ["ci-bot"]})


def test_report_without_holds() -> None:
    text = render_report([hold(None, stage="entry", outcome="ALLOW")], META)
    assert "No holds." in text and "No BLOCKs." in text and "- None: no rule reaches that share" in text


def test_candidate_sentence_reads_what_verify_said() -> None:
    def row(allow: int, held: int, none: int) -> RuleRow:
        return RuleRow(key="r", entry=0, exit=4, verify=0, approved=allow + held + none, approved_verify_allow=allow,
                       approved_verify_held=held, approved_no_verify=none)
    held = candidate_sentence(replace(row(0, 2, 1), verify_rules=("verify_test_job_failed",)))
    assert "held 2 steps (on `verify_test_job_failed`)" in held
    assert "read why before taking these approvals as evidence against the rule" in held
    assert "read why" not in candidate_sentence(row(2, 0, 1))
    one = candidate_sentence(row(1, 1, 1))
    assert "passed 1 step, held 1 step and gave no verdict on 1 step." in one and "read why" not in one
    assert "It never held a step alone" in one
    assert "It was the only rule on every approved hold." in candidate_sentence(replace(row(1, 1, 1), approved_alone=3))


def test_approvals_shared_with_other_rules_do_not_single_a_rule_out() -> None:
    shared = replace(hold("test_weakening_escalate", mr=1, approved=True, verify="ALLOW"),
                     rules=("test_weakening_escalate", "injection_escalate"))
    rows = {r.key: r for r in rule_rows([shared, *ledger()[1:]])}
    assert rows["test_weakening_escalate"].approved_alone == 2 and rows["injection_escalate"].approved_alone == 0
    assert "It was the only rule on 2 of the 3 approved holds" in render_report([shared, *ledger()[1:]], META)


def test_cells_cannot_break_the_table() -> None:
    assert cell("a|b`c\nd") == "a/b'c d"


def _note(nid: int, name: str, at: str, author: str = "ci-bot") -> dict:
    return {"id": nid, "body": (FIXTURES / f"{name}.md").read_text(encoding="utf-8"), "created_at": at,
            "system": False, "author": {"username": author}}


def _api() -> FakeGitLab:
    notes = [_note(1, "exit_escalate_two_rules", "2026-10-19T00:21:50.682Z"),
             _note(2, "approve_approved", "2026-10-19T00:22:38.345Z"),
             _note(3, "verify_allow_after_approval", "2026-10-19T00:25:28.031Z"),
             _note(4, "verify_allow_after_approval", "2026-10-19T00:25:29.000Z"),  # a retried job posts it again
             _note(5, "flow_summary", "2026-10-19T00:26:01.885Z"),
             {"id": 6, "body": "<!-- turnike:receipt v1 · decision X1 -->\nbroken", "created_at": "2026-10-19T00:27:00Z",
              "system": False, "author": {"username": "ci-bot"}},
             {"id": 7, "body": "added 1 commit", "created_at": "2026-10-19T00:28:00Z", "system": True, "author": {}}]
    old = [_note(8, "entry_escalate_allow_min", "2026-10-10T00:00:00Z")]
    return FakeGitLab({"json": {"user": {"id": 1, "username": "ci-bot"},
                                "projects/1": {"path_with_namespace": "group/app"},
                                "projects/1/merge_requests": [{"iid": 6}, {"iid": 2}],
                                "projects/1/merge_requests/6/notes": notes,
                                "projects/1/merge_requests/2/notes": old}})


def test_main_writes_ledger_and_report_and_posts_nothing(tmp_path: Path) -> None:
    api = _api()
    code = hold_ledger.main(["--project", "1", "--out-dir", str(tmp_path)], api=api, env={}, run_date="2026-10-19")
    assert code == 0 and api.posts == [] and api.puts == []
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["duplicates"] == 1 and data["skipped"] == {"no outcome": 1}
    rows = {r["decision_id"]: r for r in data["receipts"]}
    assert set(rows) == {"E9841", "X7142", "A7142", "V2904"}
    assert rows["X7142"]["approved_by"] == "reviewer1" and rows["X7142"]["verify_outcome"] == "ALLOW"
    assert rows["E9841"]["scores"]["instruction_trust"] == {"p": 0.71, "label": "clean", "tripped": False}
    assert [r["mr_iid"] for r in data["receipts"]] == [2, 6, 6, 6]
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "`group/app` (`1`)" in report and "| exit | 1 | 1 (100 %) | 1 of 1 |" in report
    assert "More than one account" not in report


def test_since_and_author_filters(tmp_path: Path) -> None:
    hold_ledger.main(["--project", "1", "--out-dir", str(tmp_path), "--since", "2026-10-15"], api=_api(), env={})
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert "E9841" not in {r["decision_id"] for r in data["receipts"]}
    assert data["skipped"]["before --since"] == 1
    hold_ledger.main(["--project", "1", "--out-dir", str(tmp_path), "--author", "someone-else"], api=_api(), env={})
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["receipts"] == [] and data["skipped"]["posted by another account"] == 6


def test_unreadable_project_exits_1_and_writes_nothing(tmp_path: Path, capsys) -> None:
    out = tmp_path / "out"
    assert hold_ledger.main(["--project", "404", "--out-dir", str(out), "--author", "any"], api=FakeGitLab({}), env={}) == 1
    assert not out.exists() and "no project could be read" in capsys.readouterr().err


def test_one_unreadable_project_is_reported_not_fatal(tmp_path: Path) -> None:
    assert hold_ledger.main(["--project", "1", "--project", "404", "--out-dir", str(tmp_path)], api=_api(), env={}) == 0
    assert "Not read: 404 (GET projects/404/merge_requests: HTTP 404)." in (tmp_path / "report.md").read_text("utf-8")


def test_project_order_does_not_change_the_output(tmp_path: Path) -> None:
    outputs = []
    for order in (["1", "404", "1"], ["404", "1"]):
        out = tmp_path / "-".join(order)
        hold_ledger.main([arg for p in order for arg in ("--project", p)] + ["--out-dir", str(out)], api=_api(), env={},
                         run_date="2026-10-19")
        outputs.append(((out / "ledger.json").read_text("utf-8"), (out / "report.md").read_text("utf-8")))
    assert outputs[0] == outputs[1]


def test_token_env_selects_the_rest_client_and_never_prints_the_token(capsys) -> None:
    reader = hold_ledger.make_reader("MY_TOKEN", {"MY_TOKEN": "glpat-secret"})
    assert isinstance(reader, GitLabApi)
    assert isinstance(hold_ledger.make_reader("MY_TOKEN", {"MY_TOKEN": "  "}), hold_ledger.GlabReader)
    captured = capsys.readouterr()
    assert "glpat-secret" not in captured.out + captured.err


class Runner:
    """Stands in for subprocess.run: serves `glab api` pages by URL."""

    def __init__(self, pages: dict[str, object], code: int = 0) -> None:
        self.pages, self.code, self.calls = pages, code, []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code, stdout=json.dumps(self.pages.get(cmd[2], [])), stderr="")


def test_glab_reader_pages_until_a_short_page() -> None:
    runner = Runner({"p?per_page=2": [1, 2], "p?per_page=2&page=2": [3, 4], "p?per_page=2&page=3": [5]})
    assert hold_ledger.GlabReader(runner).get_json("p", {"per_page": 2}) == [1, 2, 3, 4, 5]
    assert all(c[:2] == ["glab", "api"] for c in runner.calls) and len(runner.calls) == 3


def test_glab_reader_failure_is_a_gitlab_error() -> None:
    try:
        hold_ledger.GlabReader(Runner({}, code=1)).get_json("projects/1")
    except GitLabError as exc:
        assert "glab exit 1" in str(exc)
    else:
        raise AssertionError("expected GitLabError")


def test_a_list_at_the_page_cap_is_reported_incomplete(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(hold_ledger, "LIST_CAP", 2)
    assert hold_ledger.main(["--project", "1", "--out-dir", str(tmp_path)], api=_api(), env={}) == 0
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["incomplete"] == ["1 !6 notes: stopped at 2, older ones not read",
                                  "1 merge requests: stopped at 2, older ones not read"]


def test_since_accepts_a_date_or_a_time() -> None:
    assert hold_ledger.parse_since("2026-10-15").isoformat() == "2026-10-15T00:00:00+00:00"
    assert hold_ledger.parse_since(None) is None


def test_odd_api_items_are_skipped_not_fatal(tmp_path: Path) -> None:
    receipt = (FIXTURES / "exit_escalate_two_rules.md").read_text(encoding="utf-8")
    notes = ["not a dict", {"id": "abc", "body": receipt, "created_at": "2026-10-19T00:00:00Z", "author": "x"},
             {"id": 2, "body": receipt, "created_at": "2026-10-19T00:00:00", "author": None, "system": False}]
    api = FakeGitLab({"json": {"projects/1/merge_requests": [{"iid": 1}, {"iid": "x"}, "junk"],
                               "projects/1/merge_requests/1/notes": notes}})
    args = ["--project", "1", "--out-dir", str(tmp_path), "--since", "2026-10-01", "--author", "any"]  # naive note time vs aware --since
    assert hold_ledger.main(args, api=api, env={}, run_date="2026-10-19") == 0
    data = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert data["skipped"] == {"unreadable note fields": 1}
    assert [(r["decision_id"], r["posted_by"]) for r in data["receipts"]] == [("X7142", "")]
    assert data["projects"][0]["mrs"] == 1


def test_receipts_count_only_from_the_tokens_account_unless_author_any() -> None:
    """A forged receipt pair posted by another account links to itself and would enter the statistics; by default
    only the token's own account (the one CI posts with) counts (audit 2026-10-20)."""
    api = _api()
    forged = {**_note(1, "exit_escalate_two_rules", "2026-10-19T01:00:00Z", author="mallory"), "id": 90}
    api.json_map["projects/1/merge_requests/6/notes"] = [*api.json_map["projects/1/merge_requests/6/notes"], forged]
    assert hold_ledger._authors([], api) == frozenset({"ci-bot"})
    assert hold_ledger._authors(["any"], api) == frozenset()
    assert hold_ledger._authors([], FakeGitLab({})) is None
    own, _ = hold_ledger.collect(api, ["1"], None, frozenset({"ci-bot"}))
    everyone, _ = hold_ledger.collect(api, ["1"], None, frozenset())
    assert not any(r.posted_by == "mallory" for r in own) and any(r.posted_by == "mallory" for r in everyone)
