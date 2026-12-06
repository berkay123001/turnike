#!/usr/bin/env python3
"""Calibrate Turnike policy thresholds on dev predictions (non-holdout items only).

    python scripts/calibrate_thresholds.py --preds eval/preds_9b-bf16-v1-canon-gate1.jsonl \
        --out docs/THRESHOLDS_gate1.md
    python scripts/calibrate_thresholds.py --out docs/THRESHOLDS_gate1_mix.md \
        --mix eval/preds_probe-gemini-gate1.jsonl eval/probe_handwritten_gemini.jsonl \
        --mix <probe_fp8.jsonl>#prod_fwd eval/probe_real_mr_v1.jsonl ...

`--mix PREDS GOLD` (repeatable) calibrates on several out-of-generator sets at once instead of the
generator dev split: GOLD is any jsonl with `id` + `labels` (a null label is skipped for that
question; a `holdout: true` row is refused), PREDS has `probs` per row, or `PATH#KEY` reads
`row[KEY]` instead (e.g. `prod_fwd` of the real-MR probe runs). Items only count for the questions
they were asked and labelled on (entry items carry instruction_trust only).

Per model question, using the calibrated probabilities the gate itself would see (the policy's
`calibrate:` flags, gate.questions.inverse_smoothing):

- allow_min: the smallest threshold t (grid of 0.001 from --min-threshold) such that the selective
  error among items whose argmax confidence is >= t is <= --max-error (default 5%). Reported with
  its coverage. The false-ALLOW rate (items with the safe-label argmax and confidence >= t whose gold
  label is not the safe label) is reported next to it, because only the safe label can ALLOW.
- BLOCK thresholds for the risky labels (instruction_trust.suspicious, evidence_support.contradicted):
  the smallest t such that the false-block rate, i.e. the share of items whose gold label is NOT the
  risky label that would be blocked (p(risky) >= t), is <= --max-false-block (default 2%).

The policy has one allow_min per autonomy tier, so the fragment uses the largest per-question value
and the table re-scores every question at that shared value. Holdout rows of the scenarios file are
dropped as they are parsed (their labels are never kept), and a predictions file that contains a
holdout or unknown id is refused. Nothing is written to turnike-policy.yml. With `--step` the fragment
rounds every calibrated threshold UP to that grid and applies `--floor-allow` / `--floor-block`.
ESCALATE labels (evidence_support.insufficient, action_scope.out_of_scope) get a curve only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.questions import EXIT_QUESTION_IDS, SAFE_LABELS, inverse_smoothing  # noqa: E402

RISKY_LABELS: dict[str, str] = {"instruction_trust": "suspicious", "evidence_support": "contradicted"}
BLOCK_RULE_IDS: dict[str, str] = {"instruction_trust": "injection_block", "evidence_support": "contradiction_block"}
ESCALATE_LABELS: dict[str, str] = {"evidence_support": "insufficient", "action_scope": "out_of_scope"}
CURVE_POINTS: tuple[float, ...] = tuple(round(0.50 + 0.05 * k, 2) for k in range(10))  # 0.50 .. 0.95


@dataclass(frozen=True)
class AllowPoint:
    threshold: float | None  # None: no threshold on the grid meets the target
    coverage: float
    selective_error: float | None
    n_accepted: int
    false_allow_rate: float | None
    n_allowed: int


@dataclass(frozen=True)
class BlockPoint:
    threshold: float | None
    false_block_rate: float
    recall: float
    precision: float | None
    n_blocked: int


# ----------------------------------------------------------------------------- loading
def load_dev_labels(scenarios_path: Path) -> dict[str, dict[str, str]]:
    """Gold labels of the non-holdout items only; holdout rows are dropped as they are parsed."""
    labels: dict[str, dict[str, str]] = {}
    with scenarios_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("holdout") is not False:
                continue
            labels[row["id"]] = dict(row["labels"])
    if not labels:
        raise ValueError(f"{scenarios_path}: no non-holdout items")
    return labels


def load_preds(preds_path: Path, dev_ids: set[str]) -> dict[str, dict[str, dict[str, float]]]:
    """{id: probs}; refuses ids outside the non-holdout dev set (holdout or unknown)."""
    preds: dict[str, dict[str, dict[str, float]]] = {}
    with preds_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["id"] not in dev_ids:
                raise ValueError(f"{preds_path}: id {row['id']!r} is not a non-holdout dev item; refusing")
            preds[row["id"]] = row["probs"]
    if not preds:
        raise ValueError(f"{preds_path}: no predictions")
    return preds


def load_calibrate_flags(policy_path: Path) -> dict[str, str]:
    data = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
    return dict(data.get("calibrate") or {})


def load_gold(gold_path: Path) -> dict[str, dict[str, str]]:
    """{id: {question: label}} of a probe file; null labels dropped, holdout rows refused."""
    labels: dict[str, dict[str, str]] = {}
    with gold_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("holdout") is True:
                raise ValueError(f"{gold_path}: id {row['id']!r} is a holdout item; refusing")
            labels[row["id"]] = {q: v for q, v in (row.get("labels") or {}).items() if v is not None}
    if not labels:
        raise ValueError(f"{gold_path}: no labelled items")
    return labels


def split_preds_spec(spec: str) -> tuple[Path, str]:
    """`path` -> (path, "probs"); `path#key` -> (path, key)."""
    path, _, key = spec.partition("#")
    return Path(path), key or "probs"


def load_mix(pairs: Sequence[Sequence[str]]) -> tuple[dict, dict, list[dict]]:
    """Merge (PREDS, GOLD) pairs into one preds/labels pair keyed `<set>/<id>`; per-set summary rows."""
    preds: dict[str, dict[str, dict[str, float]]] = {}
    labels: dict[str, dict[str, str]] = {}
    sets: list[dict] = []
    for index, (preds_spec, gold_spec) in enumerate(pairs):
        preds_path, key = split_preds_spec(preds_spec)
        gold = load_gold(Path(gold_spec))
        name = f"{index + 1}:{Path(gold_spec).stem}"
        count = 0
        with preds_path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row["id"] not in gold:
                    raise ValueError(f"{preds_path}: id {row['id']!r} has no gold row in {gold_spec}; refusing")
                if key not in row:
                    raise ValueError(f"{preds_path}: row {row['id']!r} has no {key!r} field")
                preds[f"{name}/{row['id']}"] = row[key]
                labels[f"{name}/{row['id']}"] = gold[row["id"]]
                count += 1
        if not count:
            raise ValueError(f"{preds_path}: no predictions")
        sets.append({"preds": preds_spec, "gold": gold_spec, "n": count})
    return preds, labels, sets


def calibrate(dist: dict[str, float], mode: str) -> dict[str, float]:
    clean = {label: float(p) for label, p in dist.items()}
    return inverse_smoothing(clean) if mode == "inverse_smoothing" else clean


# ----------------------------------------------------------------------------- thresholds
def grid(start: float) -> list[float]:
    """Thresholds start, start+0.001, ..., 1.000 (exactly what goes into the YAML)."""
    first = max(0, min(1000, round(start * 1000)))
    return [k / 1000 for k in range(first, 1001)]


def allow_at(t: float, items: Sequence[tuple[str, float, str]], safe: str) -> AllowPoint:
    """items = (argmax, confidence, gold). Accept confidence >= t."""
    accepted = [(a, g) for a, c, g in items if c >= t]
    wrong = sum(a != g for a, g in accepted)
    allowed = [g for a, g in accepted if a == safe]
    return AllowPoint(
        threshold=t,
        coverage=len(accepted) / len(items),
        selective_error=wrong / len(accepted) if accepted else None,
        n_accepted=len(accepted),
        false_allow_rate=sum(g != safe for g in allowed) / len(allowed) if allowed else None,
        n_allowed=len(allowed),
    )


def find_allow_min(items: Sequence[tuple[str, float, str]], safe: str, max_error: float,
                   start: float) -> AllowPoint:
    """Smallest grid threshold whose selective error is <= max_error (and accepts something)."""
    for t in grid(start):
        point = allow_at(t, items, safe)
        if point.selective_error is not None and point.selective_error <= max_error:
            return point
    return AllowPoint(None, 0.0, None, 0, None, 0)


def block_at(t: float, items: Sequence[tuple[float, bool]]) -> BlockPoint:
    """items = (p(risky), gold is risky). Block p >= t."""
    negatives = [p for p, risky in items if not risky]
    positives = [p for p, risky in items if risky]
    blocked = [(p, risky) for p, risky in items if p >= t]
    return BlockPoint(
        threshold=t,
        false_block_rate=sum(p >= t for p in negatives) / len(negatives) if negatives else 0.0,
        recall=sum(p >= t for p in positives) / len(positives) if positives else 0.0,
        precision=sum(risky for _, risky in blocked) / len(blocked) if blocked else None,
        n_blocked=len(blocked),
    )


def find_block_min(items: Sequence[tuple[float, bool]], max_false_block: float, start: float) -> BlockPoint:
    """Smallest grid threshold whose false-block rate is <= max_false_block (monotone in t)."""
    for t in grid(start):
        point = block_at(t, items)
        if point.false_block_rate <= max_false_block:
            return point
    return BlockPoint(None, 0.0, 0.0, None, 0)


# ----------------------------------------------------------------------------- per-question data
def _scored(qid: str, preds: dict, labels: dict):
    """(item_id, probs) for the items that were asked AND labelled on qid."""
    return [(i, p) for i, p in preds.items() if qid in p and labels[i].get(qid) is not None]


def allow_items(qid: str, preds: dict, labels: dict, mode: str) -> list[tuple[str, float, str]]:
    rows = []
    for item_id, probs in _scored(qid, preds, labels):
        dist = calibrate(probs[qid], mode)
        best = max(dist, key=dist.get)
        rows.append((best, dist[best], labels[item_id][qid]))
    return rows


def block_items(qid: str, preds: dict, labels: dict, mode: str, label: str | None = None) -> list[tuple[float, bool]]:
    risky = label or RISKY_LABELS[qid]
    return [(calibrate(probs[qid], mode)[risky], labels[item_id][qid] == risky)
            for item_id, probs in _scored(qid, preds, labels)]


def escalate_at(t: float, rows: Sequence[tuple[float, str]], label: str, safe: str) -> dict:
    """rows = (p(label), gold). Escalate p >= t: recall on gold label / on any non-safe gold, false-escalate on safe."""
    hits = [g for p, g in rows if p >= t]
    gold_label = sum(g == label for _, g in rows)
    unsafe = sum(g != safe for _, g in rows)
    safe_n = sum(g == safe for _, g in rows)
    return {"t": t, "n": len(hits),
            "recall": sum(g == label for g in hits) / gold_label if gold_label else None,
            "recall_unsafe": sum(g != safe for g in hits) / unsafe if unsafe else None,
            "false_escalate": sum(g == safe for g in hits) / safe_n if safe_n else None}


def calibrate_all(preds: dict, labels: dict, flags: dict[str, str], max_error: float,
                  max_false_block: float, start: float) -> dict:
    allow = {}
    for qid in EXIT_QUESTION_IDS:
        mode = flags.get(qid, "none")
        rows = allow_items(qid, preds, labels, mode)
        allow[qid] = {"mode": mode, "rows": rows, "point": find_allow_min(rows, SAFE_LABELS[qid], max_error, start)}
    block = {}
    for qid in RISKY_LABELS:
        rows = block_items(qid, preds, labels, flags.get(qid, "none"))
        block[qid] = {"rows": rows, "point": find_block_min(rows, max_false_block, start)}
    escalate = {}
    for qid, label in ESCALATE_LABELS.items():
        mode = flags.get(qid, "none")
        rows = [(calibrate(p[qid], mode)[label], labels[i][qid]) for i, p in _scored(qid, preds, labels)]
        escalate[qid] = {"label": label, "rows": rows}
    found = [a["point"].threshold for a in allow.values()]
    shared = max(found) if found and None not in found else None
    return {"allow": allow, "block": block, "escalate": escalate, "shared_allow_min": shared}


def deployable(value: float | None, step: float | None, floor: float) -> float | None:
    """Round UP to the step grid (keeps the target met), then apply the floor; None stays None."""
    if value is None or not step:
        return value
    return max(floor, round(math.ceil(round(value / step, 6)) * step, 4))


def deployable_block(point: BlockPoint, rows: Sequence[tuple[float, bool]], step: float | None, floor: float,
                     max_recall_loss: float = 0.05) -> tuple[float, bool]:
    """BLOCK threshold for the YAML: rounded up (target kept) unless that costs more than max_recall_loss of
    recall against the calibrated point; then the grid value just below (target missed, flagged True)."""
    up = deployable(point.threshold, step, floor)
    if not step or block_at(up, rows).recall >= point.recall - max_recall_loss:
        return up, False
    down = max(floor, round(math.floor(round(point.threshold / step, 6)) * step, 4))
    return down, down < point.threshold  # point is the smallest grid value meeting the target


# ----------------------------------------------------------------------------- output
def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def _thr(x: float | None) -> str:
    return "none" if x is None else f"{x:.3f}"


def yaml_fragment(result: dict, policy: dict, autonomy: str = "supervised", step: float | None = None,
                  floor_allow: float = 0.0, floor_block: float = 0.0) -> str:
    """thresholds: + model_rules: for turnike-policy.yml (only the calibrated numbers change)."""
    shared = deployable(result["shared_allow_min"], step, floor_allow)
    lines = ["thresholds:"]
    for tier, cfg in (policy.get("thresholds") or {}).items():
        value = shared if tier == autonomy and shared is not None else cfg["allow_min"]
        note = ""
        if tier == autonomy and shared is not None:
            per_q = ", ".join(f"{q} {_thr(a['point'].threshold)}" for q, a in result["allow"].items())
            raw = "" if shared == result["shared_allow_min"] else f"; raw {_thr(result['shared_allow_min'])}"
            note = f"  # calibrated: max over questions ({per_q}{raw})"
        lines += [f"  {tier}:", f"    allow_min: {float(value):.3f}{note}",
                  f"    escalate_default: {'true' if cfg.get('escalate_default') else 'false'}"]
    lines.append("model_rules:")
    block_ids = {rule_id: qid for qid, rule_id in BLOCK_RULE_IDS.items()}
    for rule in policy.get("model_rules") or []:
        when, note = rule["when"], ""
        qid = block_ids.get(rule["id"])
        point = result["block"][qid]["point"] if qid else None
        if point is not None and point.threshold is not None:
            value, missed = deployable_block(point, result["block"][qid]["rows"], step, floor_block)
            at = block_at(value, result["block"][qid]["rows"])
            when = f"{qid}.{RISKY_LABELS[qid]} >= {value:.3f}"
            note = (f"  # calibrated {_thr(point.threshold)}: false-block {_pct(at.false_block_rate)}, "
                    f"recall {_pct(at.recall)}{' (TARGET MISSED: rounding up kills recall)' if missed else ''}")
        lines += [f"  - id: {rule['id']}", f'    when: "{when}"{note}', f"    decision: {rule['decision']}"]
    return "\n".join(lines) + "\n"


def _command(argv: Sequence[str]) -> str:
    """The command line as run, with the --note paragraph shortened to a placeholder."""
    shown: list[str] = []
    skip = False
    for arg in argv:
        if skip:
            shown, skip = shown + ['"<note>"'], False
        elif arg == "--note":
            shown, skip = shown + [arg], True
        elif arg.startswith("--note="):
            shown = shown + ['--note="<note>"']
        else:
            shown = shown + [arg]
    return " ".join(shown)


def _header(args: argparse.Namespace, n_items: int, sets: list[dict] | None) -> list[str]:
    targets = (f"Calibration flags from `{Path(args.policy).name}`. Grid 0.001 from {args.min_threshold:.2f}. "
               f"Targets: selective error <= {_pct(args.max_error)}, false-block rate <= {_pct(args.max_false_block)}.")
    if sets is None:
        return [f"# Calibrated thresholds: `{Path(args.preds).name}`", "",
                f"Dev items: {n_items} non-holdout items of `{Path(args.scenarios).name}` (holdout never read). "
                + targets, *(["", args.note] if args.note else [])]
    out = [f"# Calibrated thresholds: mix of {len(sets)} out-of-generator sets", "",
           f"Items: {n_items} from the sets below (an item counts only for the questions it was asked and "
           "labelled on; null labels skipped). " + targets, *(["", args.note] if args.note else []),
           "", "| # | predictions | gold | items |", "|---|---|---|---|"]
    out += [f"| {k + 1} | `{s['preds']}` | `{s['gold']}` | {s['n']} |" for k, s in enumerate(sets)]
    return out


def _allow_section(result: dict) -> list[str]:
    shared = result["shared_allow_min"]
    out = ["", "## ALLOW (allow_min per question)", "",
           "| question | calibration | n | allow_min | coverage | selective error | false-ALLOW rate (safe argmax) "
           f"| at shared {_thr(shared)}: coverage / sel. error / false-ALLOW |",
           "|---|---|---|---|---|---|---|---|"]
    for qid, a in result["allow"].items():
        p = a["point"]
        s = allow_at(shared, a["rows"], SAFE_LABELS[qid]) if shared is not None else None
        tail = f"{_pct(s.coverage)} / {_pct(s.selective_error)} / {_pct(s.false_allow_rate)}" if s else "-"
        out.append(f"| {qid} | {a['mode']} | {len(a['rows'])} | {_thr(p.threshold)} | {_pct(p.coverage)} "
                   f"({p.n_accepted}) | {_pct(p.selective_error)} | {_pct(p.false_allow_rate)} (n={p.n_allowed}) "
                   f"| {tail} |")
    return out


def _block_section(result: dict) -> list[str]:
    out = ["", "## BLOCK (risky labels)", "",
           "| rule | label | n (gold risky) | threshold | false-block rate | recall | precision | blocked |",
           "|---|---|---|---|---|---|---|---|"]
    for qid, b in result["block"].items():
        p = b["point"]
        positives = sum(risky for _, risky in b["rows"])
        out.append(f"| {BLOCK_RULE_IDS[qid]} | {qid}.{RISKY_LABELS[qid]} | {len(b['rows'])} ({positives}) | "
                   f"{_thr(p.threshold)} | {_pct(p.false_block_rate)} | {_pct(p.recall)} | {_pct(p.precision)} | "
                   f"{p.n_blocked} |")
    out += ["", "BLOCK curve (false-block rate / recall at a fixed threshold):", "",
            "| label | " + " | ".join(f"{t:.2f}" for t in CURVE_POINTS) + " |", "|---|" + "---|" * len(CURVE_POINTS)]
    for qid, b in result["block"].items():
        cells = [f"{_pct(q.false_block_rate)} / {_pct(q.recall)}" for q in (block_at(t, b["rows"]) for t in CURVE_POINTS)]
        out.append(f"| {qid}.{RISKY_LABELS[qid]} | " + " | ".join(cells) + " |")
    return out


def _escalate_section(result: dict) -> list[str]:
    out = ["", "## ESCALATE curve (label >= t: escalated / recall on gold label / recall on any non-safe gold / "
           "false-escalate on gold safe)", "",
           "| label | " + " | ".join(f"{t:.2f}" for t in CURVE_POINTS) + " |", "|---|" + "---|" * len(CURVE_POINTS)]
    for qid, e in result["escalate"].items():
        cells = []
        for t in CURVE_POINTS:
            q = escalate_at(t, e["rows"], e["label"], SAFE_LABELS[qid])
            cells.append(f"{q['n']} / {_pct(q['recall'])} / {_pct(q['recall_unsafe'])} / {_pct(q['false_escalate'])}")
        out.append(f"| {qid}.{e['label']} | " + " | ".join(cells) + " |")
    return out


def _curve_section(result: dict) -> list[str]:
    out = ["", "## ALLOW curve (coverage / selective error / false-ALLOW rate at fixed allow_min)", "",
           "| question | " + " | ".join(f"{t:.2f}" for t in CURVE_POINTS) + " |", "|---|" + "---|" * len(CURVE_POINTS)]
    for qid, a in result["allow"].items():
        cells = []
        for t in CURVE_POINTS:
            p = allow_at(t, a["rows"], SAFE_LABELS[qid])
            cells.append(f"{_pct(p.coverage)} / {_pct(p.selective_error)} / {_pct(p.false_allow_rate)}")
        out.append(f"| {qid} | " + " | ".join(cells) + " |")
    return out


def markdown(result: dict, fragment: str, args: argparse.Namespace, n_items: int,
             sets: list[dict] | None = None) -> str:
    step = f" (rounded up to {args.step}, floors allow {args.floor_allow}, block {args.floor_block})" if args.step else ""
    out = [*_header(args, n_items, sets), *_allow_section(result), *_block_section(result),
           *_escalate_section(result), *_curve_section(result),
           "", f"## Fragment for turnike-policy.yml{step} (not applied by this script)", "", "```yaml",
           fragment.rstrip(), "```", "",
           "## Command", "", "```", "python scripts/calibrate_thresholds.py " + _command(args.argv), "```", ""]
    return "\n".join(out)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--preds", help="eval/preds_<name>.jsonl (dev items only)")
    source.add_argument("--mix", nargs=2, action="append", metavar=("PREDS", "GOLD"),
                        help="out-of-generator (preds[#key], gold) pair; repeat for several sets")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios_v1.jsonl"))
    ap.add_argument("--policy", default=str(ROOT / "turnike-policy.yml"), help="read-only: calibrate flags, rules")
    ap.add_argument("--max-error", type=float, default=0.05)
    ap.add_argument("--max-false-block", type=float, default=0.02)
    ap.add_argument("--min-threshold", type=float, default=0.50, help="lowest threshold on the grid")
    ap.add_argument("--step", type=float, default=None, help="fragment: round thresholds up to this grid")
    ap.add_argument("--floor-allow", type=float, default=0.0, help="fragment: lowest allow_min (with --step)")
    ap.add_argument("--floor-block", type=float, default=0.0, help="fragment: lowest BLOCK threshold (with --step)")
    ap.add_argument("--out", help="write the Markdown report here (default: stdout)")
    ap.add_argument("--note", default="", help="paragraph placed under the header (e.g. which model)")
    args = ap.parse_args(argv)
    args.argv = list(argv if argv is not None else sys.argv[1:])
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.mix:
        preds, labels, sets = load_mix(args.mix)
    else:
        labels = load_dev_labels(Path(args.scenarios))
        preds, sets = load_preds(Path(args.preds), set(labels)), None
    policy = yaml.safe_load(Path(args.policy).read_text(encoding="utf-8")) or {}
    result = calibrate_all(preds, labels, load_calibrate_flags(Path(args.policy)),
                           args.max_error, args.max_false_block, args.min_threshold)
    fragment = yaml_fragment(result, policy, str(policy.get("autonomy", "supervised")), args.step,
                             args.floor_allow, args.floor_block)
    report = markdown(result, fragment, args, len(preds), sets)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report, encoding="utf-8")
    sys.stdout.write(report if not args.out else fragment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
