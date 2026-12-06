#!/usr/bin/env python3
"""Score a VM-format eval set through a running Turnike server and compare two prediction files.

    python scripts/score_server_set.py score --data <set.jsonl> --out <preds.jsonl> \
        [--endpoint http://127.0.0.1:8000] [--api-key-file ~/.config/turnike_api_key_eval] [--chunk 24]
    python scripts/score_server_set.py compare --a <preds.jsonl> --b <preds.jsonl> [--json out.json]

`--data` rows carry `id`, `text` and `questions` (the eval_sets/*.jsonl files the VM scorer reads, e.g.
`kod_gate1/gate5/eval_sets/fresh3v2win.jsonl`; their {question, options} form is sent as {label: description},
which the server replaces with the canonical text anyway). Each row goes through POST /v1/score_batch, without
permutation averaging (as the VM runs), and the output has the VM preds format: {"id", "probs", "latency_s"}.
`compare` reports, per question, the argmax agreement and the max |delta p| over the ids both files share.
The API key is read from a file and never printed.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.client import GateUnavailable, TurnikeClient  # noqa: E402

Scorer = Callable[[list[dict[str, Any]]], dict[str, Any]]
DEFAULT_KEY_FILE = Path.home() / ".config" / "turnike_api_key_eval"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Rows of a JSONL file; duplicate ids are refused."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = [r["id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"{path}: duplicate ids")
    return rows


def make_scorer(client: TurnikeClient, sleeper: Callable[[float], None] = time.sleep, max_429: int = 8) -> Scorer:
    """client.score_batch (no permutation averaging) with back-off on 429."""
    def score(items: list[dict[str, Any]]) -> dict[str, Any]:
        for attempt in range(max_429 + 1):
            try:
                return client.score_batch(items, permutation_avg=False, timeout=120.0)
            except GateUnavailable as exc:
                if str(exc) != "HTTP 429" or attempt == max_429:
                    raise
                sleeper(min(60.0, 4.0 * 2 ** attempt))
        raise AssertionError("unreachable")
    return score


def server_questions(questions: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The server's question form {id: {label: description}}; VM rows carry {id: {question, options}}."""
    return {qid: dict(q["options"]) if "options" in q else dict(q) for qid, q in questions.items()}


def _chunks(rows: list[dict[str, Any]], size: int) -> Iterable[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def score_rows(rows: list[dict[str, Any]], scorer: Scorer, chunk: int = 24) -> tuple[list[dict[str, Any]], str]:
    """VM-format predictions for `rows` (input order) and the model name the server reported."""
    preds: list[dict[str, Any]] = []
    models: set[str] = set()
    for part in _chunks(rows, chunk):
        resp = scorer([{"id": r["id"], "text": r["text"], "questions": server_questions(r["questions"])}
                       for r in part])
        models.add(str(resp.get("model", "unknown")))
        by_id = {it["id"]: it for it in resp.get("items", [])}
        missing = [r["id"] for r in part if r["id"] not in by_id]
        if missing:
            raise SystemExit(f"server response missing items: {missing[:5]}")
        preds.extend({"id": r["id"], "probs": by_id[r["id"]]["raw"],
                      "latency_s": round(by_id[r["id"]]["latency_ms"] / 1000.0, 4)} for r in part)
    if len(models) != 1:
        raise SystemExit(f"server model changed during the run: {sorted(models)}")
    return preds, models.pop()


def _argmax(dist: dict[str, float]) -> str:
    return max(dist, key=lambda k: dist[k])


def compare(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-question argmax agreement and max |delta p| on the shared ids (a vs b)."""
    pa, pb = {r["id"]: r["probs"] for r in a}, {r["id"]: r["probs"] for r in b}
    common = [i for i in pa if i in pb]
    questions: dict[str, dict[str, Any]] = {}
    disagreements: list[dict[str, Any]] = []
    for rid in common:
        for q in sorted(set(pa[rid]) & set(pb[rid])):
            da, db = pa[rid][q], pb[rid][q]
            stat = questions.setdefault(q, {"n": 0, "agree": 0, "max_abs_dp": 0.0})
            stat["n"] += 1
            ka, kb = _argmax(da), _argmax(db)
            stat["agree"] += ka == kb
            stat["max_abs_dp"] = max(stat["max_abs_dp"], max(abs(da[k] - db.get(k, 0.0)) for k in da))
            if ka != kb:
                disagreements.append({"id": rid, "question": q, "a": ka, "b": kb,
                                      "a_p": round(da[ka], 4), "b_p": round(db[kb], 4)})
    return {"n_common": len(common), "only_a": sorted(set(pa) - set(pb)), "only_b": sorted(set(pb) - set(pa)),
            "questions": questions, "disagreements": disagreements}


def _cmd_score(args: argparse.Namespace) -> int:
    key = Path(args.api_key_file).read_text(encoding="utf-8").strip()
    if not key:
        raise SystemExit(f"empty API key file {args.api_key_file}")
    rows = load_jsonl(Path(args.data))
    preds, model = score_rows(rows, make_scorer(TurnikeClient(args.endpoint, api_key=key, timeout=120.0)),
                              chunk=args.chunk)
    Path(args.out).write_text("".join(json.dumps(p) + "\n" for p in preds), encoding="utf-8")
    print(f"scored {len(preds)} rows on {model} -> {args.out}")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    res = compare(load_jsonl(Path(args.a)), load_jsonl(Path(args.b)))
    for q, s in sorted(res["questions"].items()):
        print(f"{q}: argmax agree {s['agree']}/{s['n']}, max |dp| {s['max_abs_dp']:.4f}")
    total = sum(s["n"] for s in res["questions"].values())
    agree = sum(s["agree"] for s in res["questions"].values())
    print(f"all questions: {agree}/{total}; shared ids {res['n_common']}, only a {len(res['only_a'])}, "
          f"only b {len(res['only_b'])}")
    for d in res["disagreements"]:
        print(f"  differs: {d['id']} {d['question']} a={d['a']} ({d['a_p']}) b={d['b']} ({d['b_p']})")
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("score")
    s.add_argument("--data", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--endpoint", default="http://127.0.0.1:8000")
    s.add_argument("--api-key-file", default=str(DEFAULT_KEY_FILE))
    s.add_argument("--chunk", type=int, default=24)
    c = sub.add_parser("compare")
    c.add_argument("--a", required=True)
    c.add_argument("--b", required=True)
    c.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    return {"score": _cmd_score, "compare": _cmd_compare}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
