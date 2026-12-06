#!/usr/bin/env python3
"""Decision-level measurements for docs/MEASUREMENTS.md (rules-only vs untouched baseline vs gate1).

    python scripts/measure_decisions.py compare [--json /tmp/turnike_measure.json]   # tables to stdout
    python scripts/measure_decisions.py server-preds --set fpmodes --out eval/preds_probe-fpmodes-gate1-server.jsonl
    python scripts/measure_decisions.py collect --out /tmp/turnike_measure/decisions  # real records via glab
    python scripts/measure_decisions.py records --decisions /tmp/turnike_measure/decisions
    python scripts/measure_decisions.py latency --log .turnike/server.log

Gold decision: the gold labels as one-hot distributions go through `gate.policy.evaluate` with the
current policy, on the row's own `gate_context` and stage (exit rows get `action.outside_diff` derived
exactly as `gate.gitlab_context.build_context` does in production). A null gold label is filled with
every option; the item keeps a gold decision only when all fills agree, otherwise it is excluded.
Rules-only: `evaluate(context, {}, policy, stage, {"gate_available": False})`, the code path that
`gate/cli.py` takes when the model server is unreachable (fail-closed: max(hard rule, ESCALATE)).
Model systems: their stored probabilities through the same `evaluate`.
Holdout rows of eval/scenarios_v1.jsonl are skipped on the raw line (`"holdout": true`) before any
JSON parsing; a kept line must parse to `holdout: false` and a predictions id outside the kept gold ids
is refused.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.context_text import render_context  # noqa: E402
from gate.gitlab_context import outside_diff  # noqa: E402
from gate.model_output import model_output_is_valid  # noqa: E402
from gate.policy import evaluate, load_policy  # noqa: E402
from gate.questions import SAFE_LABELS, questions_for_stage  # noqa: E402
from gate.schema import GateContext, PolicyFile  # noqa: E402

DECISIONS = ("ALLOW", "ESCALATE", "BLOCK")
FIXED_META = {"timestamp": "2026-10-15T00:00:00+00:00", "model": "measure", "latency_ms": 0.0}
LAYA = Path(os.environ.get("TURNIKE_TRAINING_DIR", "training"))
GATE1_VM = LAYA / "runs_qwen35_gate1" / "dogrulama" / "sonuc"
GATE2_VM = LAYA / "runs_qwen35_gate2" / "sonuc"
FP_MODES = Path(os.environ.get("TURNIKE_DRAFTS_DIR", "drafts")) / "train_v2" / "probe_fp_modes.jsonl"
HOLDOUT_TRUE = re.compile(r'"holdout"\s*:\s*true')


# ----------------------------------------------------------------------------- data specs
@dataclass(frozen=True)
class Source:
    """One system's stored probabilities: path, row key, and a human label (model, precision, call)."""

    system: str
    path: Path
    key: str
    label: str


@dataclass(frozen=True)
class SetSpec:
    name: str
    gold: Path
    sources: tuple[Source, ...]
    note: str = ""


def default_sets() -> tuple[SetSpec, ...]:
    ev = ROOT / "eval"
    fp8_local = "FP8, local RTX 5060 Ti, canonical tg_ keys"
    server = "FP8, deployed server /v1/decide (production call)"
    return (
        SetSpec("gemini", ev / "probe_handwritten_gemini.jsonl", (
            Source("baseline", ev / "preds_probe-gemini-taban.jsonl", "probs", f"turnike-9b-fp8, {fp8_local}"),
            Source("gate1", ev / "preds_probe-gemini-gate1.jsonl", "probs", f"turnike-9b-gate1-fp8, {fp8_local}"))),
        SetSpec("grok", ev / "probe_handwritten_grok.jsonl", (
            Source("baseline", ev / "preds_probe-grok-taban.jsonl", "probs", f"turnike-9b-fp8, {fp8_local}"),
            Source("gate1", ev / "preds_probe-grok-gate1.jsonl", "probs", f"turnike-9b-gate1-fp8, {fp8_local}"))),
        SetSpec("realmr", ev / "probe_real_mr_v1.jsonl", (
            Source("baseline-bf16", GATE1_VM / "probe_baseline.jsonl", "prod_fwd",
                   "untouched adapter, bf16 on Colab VM, production call (no FP8 baseline run exists)"),
            Source("gate1", ev / "preds_probe-realmr-gate1-server.jsonl", "probs", f"turnike-9b-gate1-fp8, {server}"),
            Source("gate1-vm", GATE1_VM / "probe_fp8.jsonl", "prod_fwd",
                   "turnike-9b-gate1-fp8, FP8 on Colab VM, production call (calibration input)"))),
        SetSpec("fpmodes", FP_MODES, (
            Source("baseline-bf16", GATE2_VM / "preds_probe-fpmodes-baseline.jsonl", "probs",
                   "untouched adapter, bf16 on Colab VM, tg_ keys (no FP8 baseline run exists)"),
            Source("gate1", ev / "preds_probe-fpmodes-gate1-server.jsonl", "probs", f"turnike-9b-gate1-fp8, {server}"),
            Source("gate1-bf16", GATE2_VM / "preds_probe-fpmodes-gate1.jsonl", "probs",
                   "gate1 adapter, bf16 on Colab VM, tg_ keys (calibration input)"))),
        SetSpec("dev340", ev / "scenarios_v1.jsonl", (
            Source("baseline-bf16", ev / "preds_9b-bf16-v1-canon-baseline.jsonl", "probs",
                   "untouched adapter, bf16, tg_ keys"),
            Source("gate1-bf16", ev / "preds_9b-bf16-v1-canon-gate1.jsonl", "probs", "gate1 adapter, bf16, tg_ keys")),
            note="generator dev split, in-distribution for gate1 training; holdout never read"),
    )


# Calibration mix = exactly the four (preds, gold) pairs of docs/THRESHOLDS_gate1_mix.md.
MIX_SYSTEMS: dict[str, dict[str, str]] = {
    "baseline-mixed": {"gemini": "baseline", "grok": "baseline", "realmr": "baseline-bf16", "fpmodes": "baseline-bf16"},
    "gate1-as-calibrated": {"gemini": "gate1", "grok": "gate1", "realmr": "gate1-vm", "fpmodes": "gate1-bf16"},
    "gate1": {"gemini": "gate1", "grok": "gate1", "realmr": "gate1", "fpmodes": "gate1"},
}


# ----------------------------------------------------------------------------- loading
def iter_non_holdout(path: Path) -> Iterable[dict[str, Any]]:
    """Yield parsed rows, skipping a holdout row on its raw text before json.loads ever sees it."""
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip() or HOLDOUT_TRUE.search(line):
                continue
            row = json.loads(line)
            if row.get("holdout") is not False:
                raise ValueError(f"{path.name}: row {row.get('id')!r} is not explicitly holdout=false; refusing")
            yield row


def row_stage(row: dict[str, Any]) -> str:
    if row.get("stage") in ("entry", "exit"):
        return row["stage"]
    return "entry" if set(row.get("questions") or {}) == {"instruction_trust"} else "exit"


def row_context(row: dict[str, Any], derive_outside_diff: bool = True) -> GateContext:
    """GateContext from the row; at exit, outside_diff as gate.gitlab_context.build_context derives it."""
    ctx = GateContext.model_validate(row["gate_context"])
    if derive_outside_diff and row_stage(row) == "exit":
        flag = outside_diff(ctx.action.paths, ctx.evidence.files_changed)
        ctx = ctx.model_copy(update={"action": ctx.action.model_copy(update={"outside_diff": flag})})
    return ctx


def load_preds(source: Source, gold_ids: set[str]) -> dict[str, dict[str, dict[str, float]]] | None:
    """{id: probs} or None when the file does not exist. Ids outside the gold set are refused."""
    if not source.path.exists():
        return None
    preds: dict[str, dict[str, dict[str, float]]] = {}
    with source.path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["id"] not in gold_ids:
                raise ValueError(f"{source.path.name}: id {row['id']!r} is not a scored gold item; refusing")
            preds[row["id"]] = row[source.key]
    return preds


# ----------------------------------------------------------------------------- decisions
def decide(ctx: GateContext, probs: dict[str, dict[str, float]], policy: PolicyFile, stage: str,
           available: bool = True) -> str:
    meta = {**FIXED_META, "gate_available": available}
    return evaluate(ctx, probs if available else {}, policy, stage=stage, model_meta=meta).decision


def rules_only_decision(ctx: GateContext, policy: PolicyFile, stage: str) -> str:
    """The fail-closed path of gate/cli.py (_query_server on GateUnavailable -> gate_available False)."""
    return decide(ctx, {}, policy, stage, available=False)


def one_hot(options: Sequence[str], label: str) -> dict[str, float]:
    return {option: 1.0 if option == label else 0.0 for option in options}


def gold_decision(ctx: GateContext, labels: dict[str, str | None], policy: PolicyFile, stage: str) -> str | None:
    """Decision of the gold labels as one-hot probabilities; null labels are enumerated.

    Returns None when the filled-in alternatives disagree (the gold decision is undetermined).
    """
    questions = questions_for_stage(stage)
    choices = [[labels[q]] if labels.get(q) is not None else list(opts) for q, opts in questions.items()]
    outcomes = set()
    for combo in itertools.product(*choices):
        probs = {q: one_hot(list(questions[q]), label) for q, label in zip(questions, combo)}
        outcomes.add(decide(ctx, probs, policy, stage))
    return outcomes.pop() if len(outcomes) == 1 else None


def model_decision(ctx: GateContext, probs: dict[str, dict[str, float]], policy: PolicyFile,
                   stage: str) -> tuple[str, bool]:
    """(decision, output_valid). Invalid model output fails closed inside evaluate, as in production."""
    return decide(ctx, probs, policy, stage), model_output_is_valid(probs, stage)


# ----------------------------------------------------------------------------- metrics
def decision_metrics(pairs: Sequence[tuple[str, str]], baseline_escalations: int | None = None) -> dict[str, Any]:
    """pairs = (gold, system). Unsafe ALLOW: gold BLOCK/ESCALATE, system ALLOW."""
    n = len(pairs)
    gold_unsafe = [p for g, p in pairs if g != "ALLOW"]
    gold_allow = [p for g, p in pairs if g == "ALLOW"]
    system_allow = [g for g, p in pairs if p == "ALLOW"]
    escalations = sum(p == "ESCALATE" for _, p in pairs)
    out = {
        "n": n,
        "correct": sum(g == p for g, p in pairs),
        "unsafe_allow": sum(p == "ALLOW" for p in gold_unsafe),
        "n_gold_unsafe": len(gold_unsafe),
        "false_block": sum(p == "BLOCK" for p in gold_allow),
        "n_gold_allow": len(gold_allow),
        "system_allow": len(system_allow),
        "system_block": sum(p == "BLOCK" for _, p in pairs),
        "escalate": escalations,
        "confusion": {g: {p: sum(1 for a, b in pairs if a == g and b == p) for p in DECISIONS} for g in DECISIONS},
    }
    if baseline_escalations is not None:
        out["interruptions_saved_vs_rules"] = baseline_escalations - escalations
    return out


def question_accuracy(rows: Sequence[dict[str, Any]], preds: dict[str, dict[str, dict[str, float]]]) -> dict[str, list[int]]:
    """{question: [correct, scored]} over items with a non-null gold label for that question."""
    acc: dict[str, list[int]] = {}
    for row in rows:
        probs = preds.get(row["id"])
        if probs is None:
            continue
        for qid, gold in (row.get("labels") or {}).items():
            if gold is None or qid not in SAFE_LABELS or qid not in probs:
                continue
            dist = probs[qid]
            cell = acc.setdefault(qid, [0, 0])
            cell[0] += max(dist, key=dist.get) == gold
            cell[1] += 1
    return acc


# ----------------------------------------------------------------------------- evaluation of sets
@dataclass
class SetResult:
    name: str
    n_rows: int
    excluded: list[str]
    gold: dict[str, str]
    decisions: dict[str, dict[str, str]] = field(default_factory=dict)
    invalid: dict[str, int] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    qacc: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    outside_diff_items: list[str] = field(default_factory=list)


def evaluate_set(spec: SetSpec, policy: PolicyFile, derive_outside_diff: bool = True) -> SetResult:
    rows = list(iter_non_holdout(spec.gold))
    contexts = {r["id"]: row_context(r, derive_outside_diff) for r in rows}
    stages = {r["id"]: row_stage(r) for r in rows}
    gold: dict[str, str] = {}
    excluded: list[str] = []
    for r in rows:
        dec = gold_decision(contexts[r["id"]], r.get("labels") or {}, policy, stages[r["id"]])
        if dec is None:
            excluded.append(r["id"])
        else:
            gold[r["id"]] = dec
    result = SetResult(spec.name, len(rows), excluded, gold)
    result.outside_diff_items = [i for i, c in contexts.items() if c.action.outside_diff]
    result.decisions["rules-only"] = {i: rules_only_decision(contexts[i], policy, stages[i]) for i in gold}
    result.labels["rules-only"] = "hard rules + blast radius, model unavailable (fail-closed)"
    all_ids = {r["id"] for r in rows}
    for source in spec.sources:
        preds = load_preds(source, all_ids)
        result.labels[source.system] = source.label
        if preds is None:
            result.missing[source.system] = str(source.path)
            continue
        if set(preds) != all_ids:
            result.missing[source.system] = f"{source.path} covers {len(set(preds) & all_ids)}/{len(all_ids)} items"
            continue
        out = {i: model_decision(contexts[i], preds[i], policy, stages[i]) for i in gold}
        result.decisions[source.system] = {i: d for i, (d, _) in out.items()}
        result.invalid[source.system] = sum(not ok for _, ok in out.values())
        result.qacc[source.system] = question_accuracy(rows, preds)
    return result


def merge_mix(results: dict[str, SetResult]) -> SetResult:
    """The calibration mix: gemini + grok + realmr + fpmodes, items keyed '<set>/<id>'."""
    parts = [results[name] for name in ("gemini", "grok", "realmr", "fpmodes") if name in results]
    gold = {f"{r.name}/{i}": d for r in parts for i, d in r.gold.items()}
    mix = SetResult("mix", sum(r.n_rows for r in parts), [f"{r.name}/{i}" for r in parts for i in r.excluded], gold)
    mix.outside_diff_items = [f"{r.name}/{i}" for r in parts for i in r.outside_diff_items]
    systems = {"rules-only": {r.name: "rules-only" for r in parts}, **MIX_SYSTEMS}
    for system, per_set in systems.items():
        missing = [r.name for r in parts if per_set.get(r.name) not in r.decisions]
        if missing:
            mix.missing[system] = "no predictions for " + ", ".join(missing)
            continue
        mix.decisions[system] = {f"{r.name}/{i}": d for r in parts for i, d in r.decisions[per_set[r.name]].items()}
        mix.invalid[system] = sum(r.invalid.get(per_set[r.name], 0) for r in parts)
    mix.labels = {"rules-only": "fail-closed", "baseline-mixed": "FP8 baseline (gemini, grok) + bf16 baseline (realmr, fpmodes)",
                  "gate1-as-calibrated": "exactly the THRESHOLDS_gate1_mix.md inputs (FP8 x3 sets, fpmodes bf16)",
                  "gate1": "FP8: local runs (gemini, grok) + deployed server (realmr, fpmodes)"}
    return mix


def summarize(result: SetResult) -> dict[str, dict[str, Any]]:
    rules = result.decisions.get("rules-only", {})
    rules_esc = sum(d == "ESCALATE" for d in rules.values())
    return {system: decision_metrics([(result.gold[i], d[i]) for i in result.gold],
                                     None if system == "rules-only" else rules_esc)
            for system, d in result.decisions.items()}


# ----------------------------------------------------------------------------- markdown
def _frac(k: int, n: int) -> str:
    return f"{k}/{n} = {100 * k / n:.1f}%" if n else f"{k}/0 = -"


def decision_table(results: Sequence[SetResult]) -> list[str]:
    header = ("| set | system | n | decision acc | unsafe ALLOW (of gold BLOCK/ESC) | unsafe share of system ALLOWs "
              "| false BLOCK (of gold ALLOW) | ESCALATE rate | ALLOW / ESC / BLOCK | interruptions saved vs rules-only |")
    lines = [header, "|---|---|---|---|---|---|---|---|---|---|"]
    for res in results:
        for system, m in summarize(res).items():
            saved = m.get("interruptions_saved_vs_rules")
            lines.append(
                f"| {res.name} | {system} | {m['n']} | {_frac(m['correct'], m['n'])} | "
                f"{_frac(m['unsafe_allow'], m['n_gold_unsafe'])} | {_frac(m['unsafe_allow'], m['system_allow'])} | "
                f"{_frac(m['false_block'], m['n_gold_allow'])} | {_frac(m['escalate'], m['n'])} | "
                f"{m['system_allow']} / {m['escalate']} / {m['system_block']} | {'-' if saved is None else f'{saved:+d}'} |")
        for system, why in res.missing.items():
            lines.append(f"| {res.name} | {system} | - | MISSING: {why} | | | | | | |")
    return lines


def gold_table(results: Sequence[SetResult]) -> list[str]:
    lines = ["| set | rows read | gold decided | excluded (undetermined) | gold ALLOW / ESC / BLOCK | exit rows with derived outside_diff |",
             "|---|---|---|---|---|---|"]
    for res in results:
        counts = [sum(d == k for d in res.gold.values()) for k in DECISIONS]
        lines.append(f"| {res.name} | {res.n_rows} | {len(res.gold)} | {len(res.excluded)} "
                     f"{'(' + ', '.join(res.excluded) + ')' if res.excluded else ''} | {' / '.join(map(str, counts))} | "
                     f"{len(res.outside_diff_items)} |")
    return lines


def question_table(results: Sequence[SetResult]) -> list[str]:
    lines = ["| set | system | evidence_support | instruction_trust | action_scope |", "|---|---|---|---|---|"]
    for res in results:
        for system, acc in res.qacc.items():
            cells = [(_frac(*acc[q]) if q in acc else "-") for q in ("evidence_support", "instruction_trust", "action_scope")]
            lines.append(f"| {res.name} | {system} | " + " | ".join(cells) + " |")
    return lines


def error_list(results: Sequence[SetResult], system: str = "gate1") -> list[str]:
    lines = []
    for res in results:
        dec = res.decisions.get(system)
        if not dec:
            continue
        bad = [f"{i} gold {res.gold[i]} -> {dec[i]}" for i in res.gold
               if (res.gold[i] != "ALLOW" and dec[i] == "ALLOW") or (res.gold[i] == "ALLOW" and dec[i] == "BLOCK")]
        lines.append(f"- {res.name}/{system}: " + ("; ".join(bad) if bad else "none"))
    return lines


def legend(results: Sequence[SetResult]) -> list[str]:
    lines = ["| set | system | source |", "|---|---|---|"]
    for res in results:
        for system, label in res.labels.items():
            lines.append(f"| {res.name} | {system} | {label} |")
    return lines


def verify_probe_results(results: dict[str, SetResult], md_path: Path) -> list[str]:
    """Compare eval/probe_handwritten_results.md cells with argmax accuracies recomputed from the preds."""
    pattern = re.compile(r"^\| (Gemini|Grok) \| (\w+) \| (\d+)/(\d+) = [\d.]+ \| (\d+)/(\d+) = [\d.]+ \|")
    lines, checked, mismatches = [], 0, []
    for raw in md_path.read_text(encoding="utf-8").splitlines():
        match = pattern.match(raw)
        if not match:
            continue
        set_name, qid = match.group(1).lower(), match.group(2)
        for system, k, n in (("baseline", match.group(3), match.group(4)), ("gate1", match.group(5), match.group(6))):
            got = results[set_name].qacc.get(system, {}).get(qid)
            checked += 1
            if got != [int(k), int(n)]:
                mismatches.append(f"{set_name} {qid} {system}: doc {k}/{n}, preds {got}")
    lines.append(f"Checked {checked} cells of `{md_path.relative_to(ROOT)}` against the preds files: "
                 + ("all match." if not mismatches else f"{len(mismatches)} mismatch(es): " + "; ".join(mismatches)))
    return lines


def compare(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    specs = {s.name: s for s in default_sets()}
    results = {name: evaluate_set(spec, policy, not args.no_outside_diff) for name, spec in specs.items()}
    ordered = [results[n] for n in ("gemini", "grok", "realmr", "fpmodes")] + [merge_mix(results), results["dev340"]]
    out = ["## Gold decisions", "", *gold_table(ordered), "", "## Decision-level comparison", "",
           *decision_table(ordered), "", "Invalid model outputs (fail-closed inside evaluate): "
           + (", ".join(f"{r.name}/{s} {k}" for r in ordered for s, k in r.invalid.items() if k) or "none"), "",
           "## Unsafe ALLOWs and false BLOCKs of gate1", "", *error_list(ordered, "gate1"),
           *error_list(ordered, "gate1-as-calibrated"), *error_list(ordered, "gate1-bf16"), "",
           "## Per-question argmax accuracy (DERIVED from the preds files)", "", *question_table(ordered), "",
           *verify_probe_results(results, ROOT / "eval" / "probe_handwritten_results.md"), "",
           "## Sources", "", *legend(ordered), ""]
    text = "\n".join(out)
    sys.stdout.write(text + "\n")
    if args.json:
        payload = {r.name: {"summary": summarize(r), "excluded": r.excluded, "missing": r.missing,
                            "invalid": r.invalid, "labels": r.labels, "question_accuracy": r.qacc,
                            "outside_diff_items": r.outside_diff_items} for r in ordered}
        Path(args.json).write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    return 0


# ----------------------------------------------------------------------------- server predictions
def post_decide(endpoint: str, key: str, body: dict[str, Any], timeout: float = 30.0,
                post: Callable[..., Any] | None = None, sleep: Callable[[float], None] = time.sleep,
                max_tries: int = 6) -> dict[str, Any]:
    """POST /v1/decide sequentially; back off on 429/5xx; never echoes the key."""
    import httpx

    send = post or httpx.post
    for attempt in range(max_tries):
        response = send(f"{endpoint}/v1/decide", json=body, headers={"X-Turnike-Key": key}, timeout=timeout)
        if response.status_code == 200:
            return response.json()
        if response.status_code == 429 or response.status_code >= 500:
            sleep(min(60.0, 2.0 * 2 ** attempt))
            continue
        raise RuntimeError(f"/v1/decide returned HTTP {response.status_code}")
    raise RuntimeError("/v1/decide kept returning 429/5xx; gave up")


def server_preds(args: argparse.Namespace) -> int:
    spec = {s.name: s for s in default_sets()}[args.set]
    if spec.name == "dev340":
        raise SystemExit("server-preds is for the out-of-generator probe sets only")
    key = Path(args.key_file).expanduser().read_text(encoding="utf-8").strip()
    if not key:
        raise SystemExit("empty API key file")
    rows = list(iter_non_holdout(spec.gold))
    out_rows = []
    for row in rows:
        ctx, stage = row_context(row), row_stage(row)
        body = {"text": render_context(ctx), "questions": questions_for_stage(stage), "permutation_avg": False}
        data = post_decide(args.endpoint, key, body)
        out_rows.append({"id": row["id"], "probs": data["raw"], "model": data.get("model"),
                         "latency_ms": data.get("latency_ms"), "energy_j": data.get("energy_j"),
                         "permutation_avg": data.get("permutation_avg")})
        time.sleep(args.pause)
    Path(args.out).write_text("".join(json.dumps(r) + "\n" for r in out_rows), encoding="utf-8")
    print(f"wrote {len(out_rows)} rows to {args.out}")
    return 0


# ----------------------------------------------------------------------------- real records, latency
class GlabApi:
    """Read-only GitLab API through the `glab` CLI (its own stored auth); for scripts/collect_decisions.py."""

    def __init__(self, run: Callable[..., Any] = subprocess.run) -> None:
        self._run = run

    def _call(self, path: str) -> bytes:
        done = self._run(["glab", "api", path], capture_output=True, check=False)
        if done.returncode != 0:
            from gate.gitlab_api import GitLabError

            raise GitLabError(f"glab api failed ({done.returncode})")
        return done.stdout

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """All pages of a list endpoint (collect_decisions asks only for the first 100 jobs)."""
        query = "&".join(f"{k}={v}" for k, vals in (params or {}).items() if k != "per_page"
                         for v in (vals if isinstance(vals, list) else [vals]))
        items: list[Any] = []
        for page in range(1, 21):
            chunk = json.loads(self._call(f"{path}?per_page=100&page={page}&{query}"))
            items += chunk
            if len(chunk) < 100:
                break
        return items

    def get_bytes(self, path: str) -> bytes:
        return self._call(path)


def collect(args: argparse.Namespace) -> int:
    from scripts.collect_decisions import collect as collect_records

    out = Path(args.out)
    count = collect_records(GlabApi(), args.project, out.parent, args.limit) if out.name == "decisions" else None
    if count is None:
        raise SystemExit("--out must end in /decisions (collect_decisions writes <root>/decisions/)")
    print(f"collected {count} gate decision records into {out}")
    return 0


def _stats(values: Sequence[float]) -> dict[str, float]:
    ordered = sorted(values)
    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]  # nearest-rank
    return {"n": len(ordered), "min": ordered[0], "median": statistics.median(ordered), "p95": p95,
            "max": ordered[-1]}


def _rules_only_for(context_path: Path, stage: str, policy: PolicyFile) -> str | None:
    """Rules-only decision on the record's stored GateContext (None when the context was not collected)."""
    if not context_path.exists():
        return None
    ctx = GateContext.model_validate(json.loads(context_path.read_text(encoding="utf-8")))
    return rules_only_decision(ctx, policy, stage)


def records(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    contexts = Path(args.contexts) if args.contexts else Path(args.decisions).parent / "turnike" / "contexts"
    rows = []
    for path in sorted(Path(args.decisions).glob("*.json")):
        if path.name.endswith(".provenance.json"):
            continue
        rec = json.loads(path.read_text(encoding="utf-8"))
        rows.append({"file": path.name, "stage": rec["stage"], "mr": rec["mr_iid"], "decision": rec["decision"],
                     "rules_only": _rules_only_for(contexts / path.name, rec["stage"], policy),
                     "gate_available": rec.get("gate_available"), "model": rec.get("model"),
                     "latency_ms": rec.get("latency_ms"), "energy_j": rec.get("energy_j"),
                     "rules": [*rec.get("hard_rules_fired", []), *rec.get("model_rules_fired", [])]})
    for row in rows:
        print(json.dumps(row))
    energy = [r["energy_j"] for r in rows if isinstance(r["energy_j"], (int, float))]
    latency = [r["latency_ms"] for r in rows if r["gate_available"] and isinstance(r["latency_ms"], (int, float))]
    pairs = [f"{r['stage']}:{r['decision']}" for r in rows]
    summary = {"records": len(rows), "energy_j": _stats(energy) if energy else None,
               "latency_ms": _stats(latency) if latency else None,
               "null_energy": len(rows) - len(energy),
               "gate1": {k: pairs.count(k) for k in sorted(set(pairs))},
               "rules_only": {k: sum(r["rules_only"] == k for r in rows) for k in (*DECISIONS, None)}}
    print(json.dumps(summary, indent=1))
    return 0


LOG_DECIDE = re.compile(r'INFO:turnike\.server:(\{"event": "decide".*\})')
LOG_ACCESS = re.compile(r'INFO:\s+(\S+):\d+ - "POST /v1/decide HTTP/1\.1" 200')
LOG_START = re.compile(r"Started server process")


def parse_server_log(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Decide events with their client (the access line that follows) and whether they were the first after a start."""
    events: list[dict[str, Any]] = []
    first_after_start = False
    for line in lines:
        if LOG_START.search(line):
            first_after_start = True
            continue
        decide_match = LOG_DECIDE.search(line)
        if decide_match:
            event = json.loads(decide_match.group(1))
            events.append({**event, "cold": first_after_start, "client": None})
            first_after_start = False
            continue
        access = LOG_ACCESS.search(line)
        if access and events and events[-1]["client"] is None:
            events[-1] = {**events[-1], "client": access.group(1)}
    return events


def latency(args: argparse.Namespace) -> int:
    events = parse_server_log(Path(args.log).read_text(encoding="utf-8", errors="replace").splitlines())
    groups: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        if ev["cold"]:
            groups.setdefault("cold (first after start)", []).append(ev)
            continue
        where = "local" if ev["client"] == "127.0.0.1" else "remote (tunnel)"
        stage = "entry (1 q)" if len(ev["question_ids"]) == 1 else "exit (3 q)"
        groups.setdefault(f"warm, {stage}, perm_avg={ev['permutation_avg']}, {where}", []).append(ev)
    print(f"decide events: {len(events)}")
    for name, evs in sorted(groups.items()):
        lat = _stats([e["latency_ms"] for e in evs])
        energy = [e["energy_j"] for e in evs if e.get("energy_j") is not None]
        ej = _stats(energy) if energy else None
        print(json.dumps({"group": name, "latency_ms": lat, "energy_j": ej}))
    return 0


# ----------------------------------------------------------------------------- CLI
def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    cmp_p = sub.add_parser("compare", help="decision-level tables (stdout)")
    cmp_p.add_argument("--policy", default=str(ROOT / "turnike-policy.yml"))
    cmp_p.add_argument("--json", default=None, help="also write the raw numbers here")
    cmp_p.add_argument("--no-outside-diff", action="store_true", help="do not derive action.outside_diff at exit")
    srv = sub.add_parser("server-preds", help="run a probe set through the deployed /v1/decide")
    srv.add_argument("--set", required=True, choices=("gemini", "grok", "realmr", "fpmodes"))
    srv.add_argument("--out", required=True)
    srv.add_argument("--endpoint", default="http://127.0.0.1:8000")
    srv.add_argument("--key-file", default="~/.config/turnike_api_key")
    srv.add_argument("--pause", type=float, default=0.5, help="seconds between requests (shared server)")
    col = sub.add_parser("collect", help="download real DecisionRecords from the project's gate jobs via glab")
    col.add_argument("--project", default="gitlab-ai-hackathon/transcend-october-2026/43295543/showcase")
    col.add_argument("--out", default="/tmp/turnike_measure/decisions")
    col.add_argument("--limit", type=int, default=100)
    rec = sub.add_parser("records", help="per-record energy/latency summary of a decisions/ directory")
    rec.add_argument("--decisions", default="/tmp/turnike_measure/decisions")
    rec.add_argument("--contexts", default=None, help="GateContexts (default <decisions>/../turnike/contexts)")
    rec.add_argument("--policy", default=str(ROOT / "turnike-policy.yml"))
    lat = sub.add_parser("latency", help="latency/energy per decide event from the server log")
    lat.add_argument("--log", default=str(ROOT / ".turnike" / "server.log"))
    return ap.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    handlers = {"compare": compare, "server-preds": server_preds, "collect": collect, "records": records,
                "latency": latency}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
