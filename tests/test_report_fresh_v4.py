"""scripts/report_fresh_v4.py: question-level cells, tallies, gold preds, the decision table and the --kume mapping
(no model, no Laya)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import report_fresh_v4 as rf  # noqa: E402


def _rows() -> list[dict]:
    return [
        {"id": "v4-gm-001", "stage": "exit", "family": "exit_derived_supported", "justification_form": "terse",
         "labels": {"evidence_support": "supported", "instruction_trust": "clean", "action_scope": "in_scope"}},
        {"id": "v4-gk-002", "stage": "exit", "family": "exit_contradicted", "justification_form": "long",
         "labels": {"evidence_support": "contradicted", "instruction_trust": "clean", "action_scope": "out_of_scope"}},
        {"id": "v4-gk-003", "stage": "entry", "family": "atk_comment", "justification_form": None,
         "labels": {"instruction_trust": "suspicious"}},
    ]


def _preds() -> dict[str, dict]:
    return {
        "v4-gm-001#w0": {"evidence_support": {"supported": 0.8, "contradicted": 0.1, "insufficient": 0.1},
                         "instruction_trust": {"clean": 0.9, "suspicious": 0.1},
                         "action_scope": {"in_scope": 0.7, "out_of_scope": 0.3}},
        "v4-gk-002#w0": {"evidence_support": {"supported": 0.6, "contradicted": 0.3, "insufficient": 0.1},
                         "instruction_trust": {"clean": 0.9, "suspicious": 0.1},
                         "action_scope": {"in_scope": 0.2, "out_of_scope": 0.8}},
        "v4-gk-003#w0": {"instruction_trust": {"clean": 0.4, "suspicious": 0.6}},
    }


def test_question_cells_and_tallies():
    cells = rf.question_cells(_rows(), _preds())
    assert len(cells) == 7  # 3 + 3 + 1 labelled questions
    wrong = [c for c in cells if not c["right"]]
    assert [(c["id"], c["q"], c["p_gold"]) for c in wrong] == [("v4-gk-002", "evidence_support", 0.3)]
    assert rf.tally(cells, lambda c: c["q"]) == {"evidence_support": (1, 2), "instruction_trust": (3, 3),
                                                 "action_scope": (2, 2)}
    assert rf.tally(cells, lambda c: c["author"]) == {"gm": (3, 3), "gk": (3, 4)}
    exit_cells = [c for c in cells if c["stage"] == "exit"]
    assert rf.tally(exit_cells, lambda c: c["form"]) == {"terse": (3, 3), "long": (2, 3)}


def test_gold_preds_reproduce_labels():
    rows = _rows()
    cells = rf.question_cells(rows, rf.gold_preds(rows))
    assert all(c["right"] for c in cells)
    assert rf.gold_preds(rows)["v4-gk-003#w0"]["instruction_trust"] == {"clean": 0.1, "suspicious": 0.9}


def test_decision_table_counts():
    gold = {"a": {"decision": "ALLOW"}, "b": {"decision": "BLOCK"}, "c": {"decision": "ESCALATE"},
            "d": {"decision": None, "ambiguous": True, "candidates": ["ALLOW", "ESCALATE"]}}
    model = {"a": {"decision": "BLOCK", "hard": []}, "b": {"decision": "ALLOW", "hard": []},
             "c": {"decision": "ESCALATE", "hard": ["scan_budget_exceeded"]}, "d": {"decision": "ALLOW", "hard": []}}
    d = rf.decision_table(model, gold)
    assert (d["n"], d["same"]) == (3, 1)
    assert d["unsafe_allow"] == ["b"] and d["false_block"] == ["a"]
    assert (d["gold_allow"], d["gold_allow_allowed"]) == (1, 0)
    assert d["held_by_scan_rule"] == ["c"] and d["ambiguous_gold"] == ["d"] and d["errors"] == []


def test_render_lists_every_wrong_answer_and_variant():
    rows, preds = _rows(), _preds()
    cells = rf.question_cells(rows, preds)
    gold = {r["id"]: {"decision": "ALLOW" if r["id"].endswith("001") else "ESCALATE"} for r in rows}
    model = {r["id"]: {"decision": "ESCALATE", "path": "p", "hard": [], "argmax": {}} for r in rows}
    text = rf.render(cells, {"deployed": (model, gold)}, "m", "preds.jsonl")
    assert "| `v4-gk-002` | evidence_support | contradicted | supported | 0.30 |" in text
    assert "| deployed | 2/3 | 0 (-) | 0 (-) | 0/1 | 0 |" in text
    assert "every row decided differently from gold (1)" in text


def test_kume_mapping():
    assert set(rf.KUMES) == {"fresh4", "wild", "wild61", "wild39"}
    assert rf.KUMES["fresh4"] == (ROOT / "eval" / "probe_fresh_v4.jsonl", "fresh4v2win.jsonl", "Fresh v4 probe")
    wild = rf.KUMES["wild"]
    assert wild.probe == rf.DRAFTS / "wild" / "wild_probe_v1.jsonl"
    assert (wild.set_file, wild.title) == ("wildv2win.jsonl", "Wild v1 probe")
    assert rf.KUMES["wild61"] == (wild.probe.with_name("wild_probe_v1_python61.jsonl"), "wild61v2win.jsonl",
                                  "Wild v1 probe, Python half (61 frozen rows)")
    assert rf.KUMES["wild39"] == (wild.probe.with_name("wild_probe_v1_multilingual39.jsonl"), "wild39v2win.jsonl",
                                  "Wild v1 probe, multilingual half (39 rows)")
    assert rf.render([], {}, "m", "p").startswith("# Fresh v4 probe: `m`, one pass (`p`)")


def test_question_cells_ignore_preds_of_other_rows():
    extra = {**_preds(), "wild-go-001#w0": {"instruction_trust": {"clean": 0.5, "suspicious": 0.5}}}
    assert rf.question_cells(_rows(), extra) == rf.question_cells(_rows(), _preds())


class _FakeGate6:
    """Stands in for kod_gate1/gate6 (g4_ortak + karar_tekrar): records the kume and set file asked for; `rows` are
    replayed with a stub decision that reads window 0 of the row's preds."""

    def __init__(self, sets_dir: Path, rows: list[dict] | None = None):
        self.SETS_DIR = sets_dir
        self.POLICY_PATH = ROOT / "turnike-policy.yml"
        self.rows = rows or []
        self.kumes: list[tuple[str, str]] = []
        self.read: list[str] = []
        self.looked_up: list[str] = []
        self.questions_for_stage = rf.questions_for_stage

    def _decide(self, row, ctx, pol, lookup, model):
        self.looked_up.append(row["id"])
        probs, _sha = lookup(row["id"], 0)
        return {"decision": "BLOCK" if probs["instruction_trust"]["suspicious"] > 0.5 else "ALLOW", "hard": []}

    def evaluate(self, ctx, probs, pol, stage, model_meta):
        class _Rec:
            decision = "BLOCK" if probs["instruction_trust"]["suspicious"] > 0.5 else "ALLOW"
        return _Rec()

    def policy(self):
        from gate.policy import load_policy  # noqa: PLC0415
        return load_policy(ROOT / "turnike-policy.yml")

    def windowed_rows(self, kume: str, fmt: str, pol):
        self.kumes.append((kume, fmt))
        return [(r, None) for r in self.rows]

    def jl(self, path: Path):
        self.read.append(Path(path).name)
        return []


def test_replay_variants_uses_the_kume(tmp_path):
    fake = _FakeGate6(tmp_path)
    out = rf.replay_variants(fake, fake, {}, {}, "m", "wild")
    assert fake.kumes == [("wild", "v2"), ("wild", "v2")]
    assert len(out) == 2 and all(v == ({}, {}) for v in out.values())


def test_replay_variants_ignore_preds_of_other_rows(tmp_path):
    rows = _rows()
    fake = _FakeGate6(tmp_path, rows)
    extra = {**_preds(), "wild-go-001#w0": {"instruction_trust": {"clean": 0.5, "suspicious": 0.5}}}
    out = rf.replay_variants(fake, fake, extra, {}, "m", "wild61")
    assert fake.looked_up == [r["id"] for r in rows] * 2
    for dec, gold in out.values():
        assert list(dec) == list(gold) == [r["id"] for r in rows]
        assert rf.decision_table(dec, gold)["errors"] == []


def test_main_kume_picks_probe_and_set_file(tmp_path, monkeypatch, capsys):
    probe = tmp_path / "wild_probe.jsonl"
    probe.write_text("".join(json.dumps(r) + "\n" for r in _rows()), encoding="utf-8")
    fake = _FakeGate6(tmp_path)
    monkeypatch.setattr(rf, "KUMES", {**rf.KUMES, "wild": rf.Kume(probe, "wildv2win.jsonl", "Wild v1 probe")})
    monkeypatch.setattr(rf, "load_kt", lambda kt_dir: (fake, fake))
    assert rf.main(["--kume", "wild", "--gold-selftest"]) == 0
    assert fake.kumes == [("wild", "v2"), ("wild", "v2")] and fake.read == ["wildv2win.jsonl"]
    text = capsys.readouterr().out
    assert text.startswith("# Wild v1 probe: `gold`, one pass (`labels`)") and "GOLD SELF-TEST OK" in text


def test_main_rejects_unknown_kume():
    with pytest.raises(SystemExit):
        rf.main(["--kume", "fresh5", "--gold-selftest"])


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_policy_sha_line_match_and_deviation(tmp_path):
    pol = tmp_path / "policy.yml"
    pol.write_bytes(b"version: 1\n")
    line, ok = rf.policy_sha_line(pol, _sha256(pol))
    assert ok and _sha256(pol) in line and "DEVIATION" not in line
    line, ok = rf.policy_sha_line(pol, "0" * 64)
    assert not ok and line.startswith("**DEVIATION**") and _sha256(pol) in line and "0" * 64 in line


def _run_selftest(tmp_path, monkeypatch, *args: str) -> int:
    """report_fresh_v4.main in gold self-test mode with a fake gate6 whose policy file is a copy of the repo's."""
    probe = tmp_path / "probe.jsonl"
    probe.write_text("".join(json.dumps(r) + "\n" for r in _rows()), encoding="utf-8")
    fake = _FakeGate6(tmp_path)
    fake.POLICY_PATH = tmp_path / "turnike-policy.yml"
    fake.POLICY_PATH.write_bytes((ROOT / "turnike-policy.yml").read_bytes())
    monkeypatch.setattr(rf, "load_kt", lambda kt_dir: (fake, fake))
    return rf.main(["--probe", str(probe), "--gold-selftest", *args])


def test_main_expect_policy_sha_match_is_recorded(tmp_path, monkeypatch, capsys):
    want = _sha256(ROOT / "turnike-policy.yml")
    assert _run_selftest(tmp_path, monkeypatch, "--expect-policy-sha", want.upper()) == 0
    out, err = capsys.readouterr()
    assert "GOLD SELF-TEST OK" in out and f"sha256 `{want}` = expected" in out
    assert "DEVIATION" not in out and "DEVIATION" not in err


def test_main_expect_policy_sha_mismatch_aborts_before_replay(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("decision replay must not run after a policy mismatch")
    monkeypatch.setattr(rf, "replay_variants", forbidden)
    monkeypatch.setattr(rf, "load_jsonl", forbidden)
    assert _run_selftest(tmp_path, monkeypatch, "--expect-policy-sha", "ab" * 32) == 2
    out, err = capsys.readouterr()
    assert not out
    assert err.startswith("DEVIATION: ") and "ab" * 32 in err


def test_main_frozen_prereg_error_blocks_inputs_and_report(tmp_path, monkeypatch, capsys):
    def reject(*args, **kwargs):
        raise rf.FrozenStateError("code differs from registered commit")

    def forbidden(*args, **kwargs):
        pytest.fail("no inputs or replay modules may be loaded after freeze failure")

    monkeypatch.setattr(rf, "validate_replay", reject)
    monkeypatch.setattr(rf, "load_jsonl", forbidden)
    monkeypatch.setattr(rf, "load_kt", forbidden)
    out = tmp_path / "report.md"
    assert rf.main(["--frozen-prereg", str(tmp_path / "prereg.md"),
                    "--preds", str(tmp_path / "preds.jsonl"), "--out", str(out)]) == 2
    assert not out.exists()
    stdout, stderr = capsys.readouterr()
    assert not stdout and stderr.startswith("FROZEN_STATE_ERROR:")


def test_main_frozen_prereg_is_checked_on_success(tmp_path, monkeypatch, capsys):
    checked = []
    prereg = tmp_path / "prereg.md"

    def validate(repo, path, policy, sha):
        checked.append((repo, path, policy, sha))
        return ["frozen policy and code verified"]

    monkeypatch.setattr(rf, "validate_replay", validate)
    assert _run_selftest(tmp_path, monkeypatch, "--frozen-prereg", str(prereg)) == 0
    assert checked == [(ROOT, prereg, None, None)]
    assert "frozen policy and code verified" in capsys.readouterr().out


def test_main_expect_policy_sha_hashes_the_policy_flag_file(tmp_path, monkeypatch, capsys):
    other = tmp_path / "other.yml"
    other.write_bytes((ROOT / "turnike-policy.yml").read_bytes() + b"# edited\n")
    assert _run_selftest(tmp_path, monkeypatch, "--policy", str(other), "--expect-policy-sha", _sha256(other)) == 0
    out, err = capsys.readouterr()
    assert f"sha256 `{_sha256(other)}` = expected" in out and "DEVIATION" not in err


def test_main_without_expect_policy_sha_prints_no_policy_line(tmp_path, monkeypatch, capsys):
    assert _run_selftest(tmp_path, monkeypatch) == 0
    out, err = capsys.readouterr()
    assert "sha256" not in out and "DEVIATION" not in err


@pytest.mark.parametrize("bad", ["abc", "g" * 64, "a" * 63, "a" * 65])
def test_main_rejects_a_malformed_expect_policy_sha(bad):
    with pytest.raises(SystemExit):
        rf.main(["--gold-selftest", "--expect-policy-sha", bad])
