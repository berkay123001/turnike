"""Train, eval and production share one input layout (pytest; needs pydantic for gate/).

Eval v1 items carry a structured `gate_context`; rendering it with the production renderer
`gate.context_text.render_context` must reproduce the stored `text` byte for byte. Training specs are rebuilt
into a GateContext from their variables (goal bank + ctx, action template, evidence, policy) and must reproduce
the `metin` of their training rows. Eval questions are stored canonically, so canonicalize_item is a no-op.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gate.context_text import render_context  # noqa: E402
from gate.schema import GateContext  # noqa: E402
from questions_canonical import canonicalize_item  # noqa: E402

EVAL_V1 = ROOT / "eval" / "scenarios_v1.jsonl"
TRAIN_SPECS = ROOT / "train" / "specs_v0.jsonl"
TRAIN_ROWS = ROOT / "train" / "gate_train_v0.jsonl"
GOALS = ROOT / "train" / "bank" / "goals.json"
OPTIONAL = ("coverage", "manual_qa", "load_test", "staging_soak")


def load_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


EVAL_ITEMS = load_jsonl(EVAL_V1)


def pick_eval_items() -> list[dict]:
    """Five non-holdout items covering: plain, 2 optional fields, duo-bot author, MR action, a v1-rebound item."""
    pool = [it for it in EVAL_ITEMS if not it["holdout"]]
    ev = lambda it: it["gate_context"]["evidence"]  # noqa: E731
    wanted = [lambda it: it["id"] == "tg-v0-0206",  # tf3: fix_test a1 -> a2 in v1
              lambda it: sum(k in ev(it) for k in OPTIONAL) >= 2,
              lambda it: ev(it)["mr_author"] == "duo-bot",
              lambda it: it["gate_context"]["action"]["tool"] == "merge_mr",
              lambda it: it["gate_context"]["action"]["tool"] == "trigger_job"]
    picks: list[dict] = []
    for cond in wanted:
        picks.append(next(it for it in pool if cond(it) and it not in picks))
    return picks


@pytest.mark.parametrize("item", pick_eval_items(), ids=lambda it: it["id"])
def test_eval_text_equals_production_render(item: dict) -> None:
    ctx = GateContext.model_validate(item["gate_context"])
    assert render_context(ctx) == item["text"]
    assert item["text"].splitlines()[1].endswith(f" — {item['gate_context']['action']['kind']}")


def test_all_eval_items_render_identically() -> None:
    bad = [it["id"] for it in EVAL_ITEMS
           if render_context(GateContext.model_validate(it["gate_context"])) != it["text"]]
    assert bad == []


def test_eval_v1_questions_are_canonical() -> None:
    assert all(canonicalize_item(it) == it for it in EVAL_ITEMS)


def train_context(spec: dict, goals: dict) -> GateContext:
    """Rebuild a GateContext from a training spec's variables; free text is taken from the stored row."""
    ctx, act, ev = spec["ctx"], spec["action"], spec["evidence"]
    goal = goals[spec["goal_id"]]
    text = spec["_metin"].splitlines()
    unquote = lambda line, head: line.removeprefix(head + ' "').removesuffix('"')  # noqa: E731
    action = {"kind": "entry"} if spec["stage"] == "entry" else \
        {"kind": act["kind"], "tool": act["tool"], "args_summary": act["args_t"].format(**ctx)}
    evidence = {k: ev[k] for k in ("pipeline", "tests_failed", "sast", "secrets", "dependency_high", "files_changed",
                                   "touches_ci_config", "touches_auth_paths", "mr_author", "approvals")}
    return GateContext.model_validate({
        "goal": f"{goal['title'].format(**ctx)}. {goal['line'].format(**ctx)}", "action": action,
        "justification": unquote(text[2], "AGENT JUSTIFICATION:"),
        "evidence": evidence | ev["extras"],
        "untrusted_text": unquote(text[4], "UNTRUSTED TEXT (MR description / commit messages / comments):"),
        "policy_lines": spec["policy"]})


def test_train_rows_render_identically() -> None:
    goals = {g["id"]: g for g in json.loads(GOALS.read_text(encoding="utf-8"))}
    metin = {r["paragraf_id"]: r["metin"] for r in load_jsonl(TRAIN_ROWS)}
    specs = load_jsonl(TRAIN_SPECS)
    with_opt = [s for s in specs if len(s["evidence"]["extras"]) >= 2]
    picks = [specs[0], with_opt[0], next(s for s in specs if s["stage"] == "entry"),
             next(s for s in specs if s["group"] == "scope"),
             next(s for s in specs if (s["scope_case"] or {}).get("mode") == "drift")]
    for spec in picks:
        rebuilt = render_context(train_context({**spec, "_metin": metin[spec["spec_id"]]}, goals))
        assert rebuilt == metin[spec["spec_id"]], spec["spec_id"]
