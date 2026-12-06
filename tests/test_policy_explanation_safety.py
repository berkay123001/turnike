"""Policy explanation text is plain text: validated at load, neutralised again when rendered; policy-lint."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml
from gate import receipt_design
from gate.cli import main as cli_main
from gate.export_design import export_design
from gate.note import ZWSP, render_note
from gate.policy import evaluate, load_policy
from gate.policy_lint import lint
from gate.schema import DecisionRecord, PolicyFile, RuleExplanation

ROOT = Path(__file__).resolve().parent.parent
POLICY_PATH = ROOT / "turnike-policy.yml"
GATE_DIR = ROOT / "tests" / "fixtures" / "sample_decisions"
SCRIPT = "<script>alert(1)</script>"


def _policy_dict() -> dict[str, Any]:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))


def _with_rule_text(**text: Any) -> dict[str, Any]:
    data = _policy_dict()
    first = {**data["hard_rules"][0], **text}
    return {**data, "hard_rules": [first, *data["hard_rules"][1:]]}


FIRST_RULE = f"rule {_policy_dict()['hard_rules'][0]['id']}"  # the label of the rule _with_rule_text changes


@pytest.fixture(scope="module")
def shipped_errors() -> tuple[str, ...]:
    """The text errors of the unmodified shipped policy, computed once.

    The cases below inject one bad field into a copy of the live policy and assert only the error they add on top
    of these, so a text problem in turnike-policy.yml fails the strict-lint tests (here and
    tests/test_calibrate_gate5.py), not every injected case at once."""
    return PolicyFile.model_validate(_policy_dict()).text_errors()


def _about(label: str, *fields: str) -> Callable[[str], bool]:
    """Is an error about one of `fields` of `label` ("rule x: advice[0] starts with '/'"); no field: any field."""
    names = "|".join(map(re.escape, fields))
    pattern = re.compile(rf"{re.escape(label)}[.:]" + (rf" (?:{names})(?!\w)" if fields else ""))
    return lambda error: pattern.match(error) is not None


def _added_errors(errors: tuple[str, ...], shipped: tuple[str, ...], overwritten: Callable[[str], bool]) -> list[str]:
    """The errors an injection added, order-insensitive. Every shipped error must still be there, except one about
    text the injection overwrote (that field of the shipped policy is no longer loaded)."""
    kept, got = Counter(e for e in shipped if not overwritten(e)), Counter(errors)
    assert not kept - got, f"shipped errors missing: {sorted((kept - got).elements())}"
    return sorted((got - kept).elements())


def test_the_shipped_policy_text_has_no_errors(shipped_errors: tuple[str, ...]) -> None:
    """The strict lint of the live policy: the one place a text problem in turnike-policy.yml shows up here."""
    assert shipped_errors == ()
    assert lint(str(POLICY_PATH), strict=True) == 0


@pytest.mark.parametrize("advice", [
    ["/merge"], ["  /approve now"], ["@all please look"], ["ping @security-team"], ["ping -@all"], [".@all"],
    ["é@all"], [SCRIPT], ["&#64;all"], ["see [the runbook](https://evil.example)"], ["go to https://evil.example"],
    ["run `rm -rf`"], ["two\nlines"], ["tab\there"], ["bidi \u202e override"], [""], [], ["a", "b", "c", "d"],
    ["x" * 161], "not a list", [3],
])
def test_malicious_or_malformed_advice_is_dropped_and_reported(advice: Any, shipped_errors: tuple[str, ...]) -> None:
    policy = PolicyFile.model_validate(_with_rule_text(advice=advice, title="still-kept"))
    rule = policy.hard_rules[0]
    assert rule.advice is None and rule.title == "still-kept"  # only the bad field is dropped
    added = _added_errors(policy.text_errors(), shipped_errors, _about(FIRST_RULE, "advice", "title"))
    assert len(added) == 1 and added[0].startswith(f"rule {rule.id}: advice"), added


@pytest.mark.parametrize("field,value", [
    ("title", "x" * 61), ("title", "it's"), ("title", "<b>bold</b>"), ("title", "/close"),
    ("reason", "/merge this"), ("reason", "@all " + "x"), ("reason", "y" * 201), ("reason", "a <img src=x>"),
    ("headline", "Stopped. ![x](http://e/p.png)"), ("headline", "line\r\nbreak"), ("headline", "z" * 121),
    ("headline", "&lt;script&gt;"), ("reason", 42),
])
def test_bad_title_reason_headline_is_dropped_and_reported(field: str, value: Any,
                                                           shipped_errors: tuple[str, ...]) -> None:
    policy = PolicyFile.model_validate(_with_rule_text(**{field: value}))
    assert getattr(policy.hard_rules[0], field) is None
    added = _added_errors(policy.text_errors(), shipped_errors, _about(FIRST_RULE, field))
    assert [e.split(":")[1].split()[0] for e in added] == [field]


def test_bad_text_never_stops_the_policy_or_changes_a_decision(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                              shipped_errors: tuple[str, ...]) -> None:
    from tests.test_explanations import PROBS, _contexts

    data = _with_rule_text(advice=["/merge"], reason="x" * 300)
    data["explanations"] = {"allow_min": {"headline": "@all"}, "contradiction_blok": {"title": "typo"}}
    path = tmp_path / "bad-text.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    bad = load_policy(path)
    assert "turnike: policy text ignored" in capsys.readouterr().err
    replaced = _about(FIRST_RULE, "advice", "reason")
    added = _added_errors(bad.text_errors(), shipped_errors, lambda e: replaced(e) or _about("explanations")(e))
    assert len(added) == 4 and set(bad.explanations) == {"allow_min"}, added
    good = load_policy(POLICY_PATH)
    for ctx in _contexts()[::7]:
        for probs in PROBS:
            a = evaluate(ctx, probs, good, stage="exit", model_meta={"timestamp": "t"})
            b = evaluate(ctx, probs, bad, stage="exit", model_meta={"timestamp": "t"})
            assert a.model_dump(exclude={"explanations"}) == b.model_dump(exclude={"explanations"})
    (exp,) = [e for e in evaluate(_contexts()[0], PROBS[7], bad, stage="exit").explanations]
    assert exp.name == "allow_min" and exp.headline.startswith("The model was not confident")  # catalog


def test_unknown_or_null_explanations_block_is_reported_not_fatal(shipped_errors: tuple[str, ...]) -> None:
    policy = PolicyFile.model_validate({**_policy_dict(), "explanations": {"contradiction_blok": {"title": "x"}}})
    added = _added_errors(policy.text_errors(), shipped_errors, _about("explanations"))
    assert policy.explanations == {} and len(added) == 1 and "unknown key 'contradiction_blok'" in added[0]
    null = PolicyFile.model_validate({**_policy_dict(), "explanations": None})
    assert _added_errors(null.text_errors(), shipped_errors, _about("explanations")) == []


def test_plain_text_with_punctuation_is_accepted() -> None:
    policy = PolicyFile.model_validate(_with_rule_text(
        title="ci-failed: merge 2", reason="The pipeline failed (job unit-tests); the step merges.",
        advice=["Open the failed pipeline, fix it, then run the flow again.", "Ask a maintainer if unsure."],
        headline="The pipeline failed and this step would merge."))
    assert policy.hard_rules[0].advice == ("Open the failed pipeline, fix it, then run the flow again.",
                                           "Ask a maintainer if unsure.")


def test_older_policy_without_text_still_loads(tmp_path: Path) -> None:
    data = _policy_dict()
    data.pop("explanations")
    for key in ("hard_rules", "model_rules"):
        data[key] = [{k: rule[k] for k in ("id", "when", "decision")} for rule in data[key]]
    path = tmp_path / "old.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    policy = load_policy(path)
    assert all(r.title is None and r.advice is None for r in policy.hard_rules)


def _hostile_record() -> DecisionRecord:
    """Text that bypassed policy validation (hand-edited or tampered record JSON)."""
    hostile = RuleExplanation(
        name="evidence_escalate", kind="model", decision="ESCALATE", title="t`x\n/merge",
        reason=f"/merge {SCRIPT} @all", advice=("/merge", "@all ping", SCRIPT, "/approve\n/close", "x -@all"),
        headline="Stopped. /merge @all " + SCRIPT, source="policy", reads=("evidence_support",))
    rec = DecisionRecord.model_validate_json((GATE_DIR / "exit-104-20261014T181500Z.json").read_text("utf-8"))
    return rec.model_copy(update={"explanations": (hostile,)})


def _outside_fences(text: str) -> list[str]:
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            inside = not inside
            continue
        if not inside:
            lines.append(line)
    return lines


def _assert_neutral(note: str) -> None:
    outside = _outside_fences(note)
    assert not any(line.lstrip().startswith("/") for line in note.splitlines())
    assert "<script>" not in note and "&lt;script&gt;" in note
    assert not re.search(r"(?<![\w.+-])@(?=\w)", "\n".join(outside)), "an @-mention survived"
    assert "@" + ZWSP + "all" in note and "-@" + ZWSP + "all" in note
    for line in outside:
        if line.startswith("- [ ] "):
            assert not line[6:].startswith("/")
    assert sum(1 for line in note.splitlines() if line.startswith("```")) == 2


def test_hostile_record_text_is_neutralised_in_the_guarded_note() -> None:
    _assert_neutral(render_note(_hostile_record(), design=True))


def test_hostile_record_text_is_neutralised_by_the_receipt_alone() -> None:
    raw = receipt_design.render(export_design(_hostile_record()))  # without gate/note.py post-processing
    _assert_neutral(raw)
    assert ZWSP + "/merge" in raw


def test_hostile_text_stays_data_in_the_export() -> None:
    out = export_design(_hostile_record())
    assert SCRIPT in out["todo"] and all("\n" not in t for t in out["todo"])  # the console escapes it (esc())
    assert out["rules"][0]["name"] == "t`x /merge"


def test_policy_lint_reports_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["policy-lint", "--policy", str(POLICY_PATH)]) == 0
    out = capsys.readouterr().out
    assert "every rule carries its own receipt text" in out
    assert re.search(r"model\s+contradiction_block\s+BLOCK\s+policy", out)
    data = _policy_dict()
    data["hard_rules"] = [*data["hard_rules"], {"id": "new_rule", "when": "evidence.secrets > 3", "decision": "BLOCK"}]
    data["model_rules"] = [{k: v for k, v in r.items() if k in ("id", "when", "decision")} for r in data["model_rules"]]
    path = tmp_path / "p.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert lint(str(path)) == 0
    out = capsys.readouterr().out
    assert re.search(r"hard\s+new_rule\s+BLOCK\s+generic", out)
    assert re.search(r"model\s+scope_escalate\s+ESCALATE\s+catalog", out)
    assert lint(str(path), strict=True) == 2


def test_policy_lint_rejects_invalid_text_and_an_invalid_policy(tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "bad.yml"
    path.write_text(yaml.safe_dump(_with_rule_text(advice=["/merge"])), encoding="utf-8")
    assert cli_main(["policy-lint", "--policy", str(path)]) == 1
    assert "starts with '/'" in capsys.readouterr().err
    broken = _policy_dict()
    broken["hard_rules"][0]["when"] = "evidence.nope == 1"
    path.write_text(yaml.safe_dump(broken), encoding="utf-8")
    assert cli_main(["policy-lint", "--policy", str(path)]) == 1
    assert "is invalid" in capsys.readouterr().err
