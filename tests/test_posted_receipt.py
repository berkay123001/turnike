"""Security review M4 for the receipt CI posts: the design receipt rendered for posting shows the coarse
counterfactual and no probabilities; the local/Pages render keeps the numbers; nothing else changes."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from gate import ci_receipt
from gate.export_design import export_design
from gate.note import main as note_main
from gate.note import render_design_note
from gate.policy import load_policy
from gate.schema import DecisionRecord
from tests.gitlab_fakes import FakeGitLab
from tests.golden import REGEN_ENV, golden_text

ROOT = Path(__file__).resolve().parent.parent
GROUNDED = ROOT / "tests" / "fixtures" / "grounded"
MR9 = GROUNDED / "entry-9-2951958254.json"  # the real MR !9 record (pipeline 2951958254)
MR9_WHY = GROUNDED / "entry-9-2951958254.posted-why.txt"
SAMPLES = ROOT / "tests" / "fixtures" / "sample_decisions"
POLICY_PATH = ROOT / "turnike-policy.yml"
POLICY = load_policy(str(POLICY_PATH))
META = {"id": "E8254", "pipeline": "2951958254", "reviewer": None, "source": None}


def _mr9() -> DecisionRecord:
    return DecisionRecord.model_validate(json.loads(MR9.read_text(encoding="utf-8")))


def _split(note: str) -> tuple[str, str, str]:
    """(before, "Why (evidence)" block through its closing fence, after)."""
    start = note.index("**Why (evidence)**")
    end = note.index("```\n", note.index("```text", start) + 1) + len("```\n")
    return note[:start], note[start:end], note[end:]


def _golden_why(block: str) -> str:
    """The golden posted "Why" block; a missing one fails, TURNIKE_REGEN_GOLDEN=1 (re)writes it (tests/golden.py)."""
    return golden_text(MR9_WHY, block)


def test_posted_mr9_why_block_matches_golden() -> None:
    block = _split(render_design_note(_mr9(), mr_meta=META, policy=POLICY, for_posting=True))[1]
    assert block == _golden_why(block)


def test_a_missing_golden_why_block_fails_unless_regenerating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "entry-9-new.posted-why.txt"
    monkeypatch.setattr(sys.modules[__name__], "MR9_WHY", target)
    monkeypatch.delenv(REGEN_ENV, raising=False)
    with pytest.raises(pytest.fail.Exception, match=f"missing: run the test with {REGEN_ENV}=1"):
        _golden_why("**Why (evidence)**\n")
    assert not target.exists()
    monkeypatch.setenv(REGEN_ENV, "1")
    assert _golden_why("**Why (evidence)**\n") == "**Why (evidence)**\n"
    assert target.read_text(encoding="utf-8") == "**Why (evidence)**\n"
    monkeypatch.delenv(REGEN_ENV)
    assert _golden_why("changed\n") == "**Why (evidence)**\n"  # read back, not rewritten


def test_posted_block_has_no_numbers_and_keeps_caps() -> None:
    block = _split(render_design_note(_mr9(), mr_meta=META, policy=POLICY, for_posting=True))[1]
    assert "p(" not in block and "(p " not in block and not re.search(r"\d\.\d", block)
    assert "Without" not in block and "Several lines together decide the outcome." in block
    quote = next(line for line in block.splitlines() if line.startswith('    "'))
    assert quote.endswith('… (truncated, 273 chars)"') and len(quote) <= 4 + 2 + 200


def test_posted_receipt_differs_only_in_the_why_block() -> None:
    posted = render_design_note(_mr9(), mr_meta=META, policy=POLICY, for_posting=True)
    local = render_design_note(_mr9(), mr_meta=META, policy=POLICY)
    p_before, p_why, p_after = _split(posted)
    l_before, l_why, l_after = _split(local)
    assert (p_before, p_after) == (l_before, l_after)
    assert "p(suspicious) 0.91 on its own" in l_why and "Without all 2 quoted lines it would ALLOW." in l_why
    assert p_why != l_why


def test_pages_export_keeps_the_numbers() -> None:
    grounds = export_design(_mr9(), None, META, POLICY)["grounds"]
    assert grounds[0]["head"].endswith("p(suspicious) 0.91 on its own")
    assert "(p 0.90;" in grounds[0]["counterfactual"]
    coarse = export_design(_mr9(), None, META, POLICY, for_posting=True)["grounds"]
    assert coarse[0]["head"] == "MR description, line 27"


def test_ci_posts_the_coarse_receipt(tmp_path: Path) -> None:
    api = FakeGitLab({})
    out = tmp_path / "receipt.md"
    argv = [str(MR9), "--policy", str(POLICY_PATH), "--project", "87538697", "--mr", "9",
            "--pipeline", "2951958254", "--out", str(out)]
    assert ci_receipt.main(argv, api=api) == 0
    body = api.posts[0][1]["body"]
    assert MR9_WHY.read_text(encoding="utf-8") in body
    assert "p(suspicious)" not in body and "Without this line" not in body


def test_receipt_without_grounds_is_identical_for_posting() -> None:
    for name in sorted(p.name for p in SAMPLES.glob("*.json")):
        record = DecisionRecord.model_validate(json.loads((SAMPLES / name).read_text(encoding="utf-8")))
        assert not record.grounds
        assert render_design_note(record, mr_meta={"id": "X1"}, policy=POLICY, for_posting=True) == \
            render_design_note(record, mr_meta={"id": "X1"}, policy=POLICY), name


def test_note_cli_for_posting(tmp_path: Path) -> None:
    out = tmp_path / "note.md"
    assert note_main([str(MR9), "--design", "--for-posting", "--id", "E8254", "--policy", str(POLICY_PATH),
                      "--out", str(out)]) == 0
    assert MR9_WHY.read_text(encoding="utf-8") in out.read_text(encoding="utf-8")
