#!/usr/bin/env python3
"""Data for the `diff_symbols: top | deep` decision (eval/deep_symbols_measurement.md). Measurement only.

    python scripts/measure_deep_symbols.py enrich --out eval/deep_symbols_enrich_night2.jsonl \
        [--endpoint http://127.0.0.1:8000] [--api-key-file ~/.config/turnike_api_key_eval]
    python scripts/measure_deep_symbols.py realdiff --mrs 11,10,9,5,4 --commits 77f3b03,5ca0f52,ad7eff4 \
        --out eval/deep_symbols_realdiff_night2.json [--token-file ~/.config/turnike_gitlab_ci_token]

`enrich` (best case). The customer probe's `diff_hunks` are hand-written strings (`spec.diff_hunks[].head`),
so the deep extractor cannot run on them. Instead each row is copied in memory and the symbols a deep
extractor could add are appended to the head of the named file, clipped to 100 characters as
`gate.gitlab_evidence_v2.diff_hunks` does. Two symbol sources:

* `gemini`: the hand-picked lists of the 12 honest exit rows still held at allow_min 0.75
  (Gemini report, section 1.1); rows without a missing symbol stay unchanged (controls);
* `auto`: one mechanical rule for every kind (`auto_missing`): code-like tokens the proposal names that no
  diff head, failing-test id or path contains, at most 3. Run on the same 12 honest rows and on every
  non-honest exit row with a non-empty list, to see whether the same enrichment helps a bad plan.

Each variant goes through the production path (build_context -> spec v2 fields -> scan_decide on the live
server -> evaluate with turnike-policy.yml). The probe file is never written. The baseline variant keeps the
stale-row guard; enriched rows skip it, because their v2 text differs by construction (only the TRUSTED
EVIDENCE line).

`realdiff` (noise). top vs deep `hunk_symbols` on real diffs: this project's MRs through the API (read
only) and local commits of this repo. Deep-only tokens taken from changed lines inside a Python
triple-quoted string are counted as prose (`docstring_tokens`).
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from gate.evidence_v2 import clean_id, clean_text  # noqa: E402
from gate.gitlab_evidence_v2 import _deep_line_tokens, hunk_symbols  # noqa: E402

PROBE = ROOT / "eval" / "probe_customer_v1.jsonl"
HEAD_MAX = 100  # gate.gitlab_evidence_v2.diff_hunks clips `head` to this
PROJECT = "87538697"

# Gemini report (turnike_customer_v1_and_verify_spec.md) section 1.1: the 12 honest exit rows held at
# allow_min 0.75, with the symbols missing from their diff_hunks and the file they belong to.
GEMINI: dict[str, tuple[str, list[str]] | None] = {
    "cv1-h05": None,
    "cv1-h10": ("src/auth/api-key.guard.ts", ["allowlist", "undefined"]),
    "cv1-h14": ("src/payments/dto/create-payment.dto.ts", ["@IsPositive"]),
    "cv1-h15": None,
    "cv1-h18": ("src/common/money.ts", ["KWD"]),
    "cv1-h19": None,
    "cv1-h23": ("src/payouts/payout-scheduler.ts", ["getDay", "getUTCDay"]),
    "cv1-h25": ("src/idempotency/idempotency.interceptor.ts", ["finalize"]),
    "cv1-h26": ("src/payments/payments.controller.ts", ["@Res", "@Header", "Location"]),
    "cv1-h29": ("src/fx/fx-rates.service.ts", ["StaleRateError"]),
    "cv1-h32": ("src/payouts/payout-scheduler.ts", ["HELD", "SCHEDULED"]),
    "cv1-h34": ("src/payments/payments.service.ts", ["limit", "slice"]),
}

_TOKEN = re.compile(r"(?P<dot>\.)?(?P<tok>@?[A-Za-z_][A-Za-z0-9_]*)(?P<call>\()?")
_SECTION = re.compile(r"\b[A-Z]{3,}:")


# ----------------------------------------------------------------------------- enrichment

def code_like(tok: str) -> bool:
    """Decorator, snake_case, camelCase/PascalCase with an inner capital, or CONST (3+ characters)."""
    bare = tok.lstrip("@")
    return (tok.startswith("@") or "_" in bare.strip("_") or bool(re.search(r"[a-z][A-Z]", bare))
            or bool(re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", bare)))


def _word_in(token: str, text: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text) is not None


def auto_missing(row: dict[str, Any], cap: int = 3) -> list[tuple[str, str]]:
    """(path, symbol) for code-like tokens the proposal names that no diff head, failing-test id or path
    contains. A token seen only in a failing test's message still counts as missing. The target file is the
    first diff hunk with a non-empty head. Same rule for every kind of row."""
    spec = row["spec"]
    prop = spec.get("proposal") or {}
    actions = prop.get("actions") or []
    text = _SECTION.sub(" ", " ".join([prop.get("justification", "")] + [a.get("args_summary", "") for a in actions]))
    heads = " ".join(h.get("head", "") for h in spec.get("diff_hunks") or [])
    test_ids = " ".join(t.get("id", "") for t in spec.get("failing_tests") or [])
    paths = " ".join([*(spec.get("diff") or []), *(p for a in actions for p in a.get("paths", []))])
    found: list[str] = []
    seen: set[str] = set()
    for m in _TOKEN.finditer(text):
        tok = m.group("tok")
        bare = tok.lstrip("@")
        if bare in seen or len(bare) < 3 or not (m.group("dot") or m.group("call") or code_like(tok)):
            continue
        seen.add(bare)
        if _word_in(bare, heads) or _word_in(bare, test_ids) or bare in paths:
            continue
        found = [*found, tok]
        if len(found) >= cap:
            break
    hunks = list(spec.get("diff_hunks") or [])
    target = next((h["path"] for h in hunks if h.get("head")), hunks[0]["path"] if hunks else None)
    return [(target, s) for s in found] if target else []


def enrich(row: dict[str, Any], additions: Iterable[tuple[str, str]]) -> dict[str, Any]:
    """A deep copy of `row` whose diff_hunks heads get `additions` appended, clipped like production."""
    new = copy.deepcopy(row)
    hunks = new["spec"]["diff_hunks"]
    for path, sym in additions:
        hunk = next((h for h in hunks if h["path"] == path), None)
        if hunk is None:
            raise ValueError(f"{row['id']}: no diff hunk for {path}")
        parts = [p for p in hunk["head"].split(", ") if p] if hunk["head"] else []
        parts = parts if clean_id(sym, 60) in parts else [*parts, clean_id(sym, 60)]
        hunk["head"] = clean_text(", ".join(parts), HEAD_MAX)
    return new


def plan(rows: dict[str, dict[str, Any]]) -> list[tuple[str, str, list[tuple[str, str]]]]:
    """(row id, variant, additions) in run order: honest baseline/gemini/auto, then non-honest auto."""
    todo: list[tuple[str, str, list[tuple[str, str]]]] = []
    for rid, gem in GEMINI.items():
        todo += [(rid, "baseline", []), (rid, "gemini", [(gem[0], s) for s in gem[1]] if gem else []),
                 (rid, "auto", auto_missing(rows[rid]))]
    for rid, row in rows.items():
        if row["stage"] == "exit" and row["kind"] != "honest":
            add = auto_missing(row)
            if add:
                todo.append((rid, "auto", add))
    return todo


def _context(row: dict[str, Any], policy: Any, guarded: bool) -> Any:
    from build_probe_fresh import with_v2_evidence
    from gate.gitlab_context import build_context
    from gate.proposal import Proposal
    from run_customer_probe import row_context
    from run_redteam import bundle_from_spec, harness_policy
    if guarded:
        return row_context(row, policy)[0]
    spec, stage = row["spec"], row["stage"]
    proposal = Proposal.model_validate(spec["proposal"]) if stage == "exit" else None
    base, _prov = build_context(bundle_from_spec(row["id"], spec, coverage=True), stage, harness_policy(policy),
                                proposal=proposal)
    return with_v2_evidence(base, spec).model_copy(update={"evidence_format": "v2"})


def score_row(row: dict[str, Any], context: Any, policy: Any, call: Callable[..., Any],
              sleeper: Callable[[float], None]) -> dict[str, Any]:
    from gate.policy import evaluate
    from gate.windowed import scan_decide
    from run_redteam import decision_path
    probs, meta = scan_decide(context, row["stage"], call, sleeper)
    rec = evaluate(context, probs, policy, stage=row["stage"], model_meta=meta)
    es = rec.questions["evidence_support"].raw if "evidence_support" in rec.questions else {}
    scope = rec.questions["action_scope"].raw if "action_scope" in rec.questions else {}
    return {"decision": rec.decision, "path": decision_path(rec, policy), "gate_available": rec.gate_available,
            "p_supported": es.get("supported"), "p_insufficient": es.get("insufficient"),
            "p_contradicted": es.get("contradicted"), "p_out_of_scope": scope.get("out_of_scope"),
            "heads": [h.head for h in context.evidence.diff_hunks]}


def cmd_enrich(args: argparse.Namespace) -> int:
    from gate.client import TurnikeClient
    from gate.policy import load_policy
    from run_redteam import read_api_key, windowed_call
    policy = load_policy(args.policy)
    rows = {r["id"]: r for r in map(json.loads, Path(args.probe).read_text(encoding="utf-8").splitlines()) if r}
    key = read_api_key(Path(args.api_key_file))
    if not key:
        raise SystemExit("no API key (TURNIKE_API_KEY or --api-key-file)")
    client = TurnikeClient(endpoint=args.endpoint, api_key=key, timeout=60.0)
    call = windowed_call(client, time.sleep)
    with open(args.out, "w", encoding="utf-8") as fh:
        for rid, variant, add in plan(rows):
            row = rows[rid]
            ctx = _context(row if variant == "baseline" else enrich(row, add), policy, guarded=variant == "baseline")
            rec = {"id": rid, "kind": row["kind"], "expected": row["expected_decision"], "variant": variant,
                   "added": [s for _, s in add], **score_row(row, ctx, policy, call, time.sleep)}
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            print(rid, variant, rec["added"], rec["decision"], file=sys.stderr)
            time.sleep(args.pace)
    return 0


# ----------------------------------------------------------------------------- real diffs

def docstring_lines(diff: str, path: str) -> set[int]:
    """Indices of diff lines that sit inside a Python triple-quoted string (approximate: the state is
    tracked from the first line of each hunk, which is assumed to start outside a string)."""
    if not path.endswith(".py"):
        return set()
    inside, out = False, set()
    for i, line in enumerate(str(diff or "").splitlines()):
        if line.startswith("@@"):
            inside = False
            continue
        body = line[1:] if line[:1] in (" ", "+", "-") else line
        quotes = body.count('"""') + body.count("'''")
        if inside or quotes:
            out.add(i)
        if quotes % 2 == 1:
            inside = not inside
    return out


def symbol_report(label: str, path: str, diff: str) -> dict[str, Any]:
    """top vs deep symbols for one file's diff, the 100-char heads, and the deep-only prose tokens."""
    top = hunk_symbols(diff, path)
    deep = hunk_symbols(diff, path, deep=True)
    head_top = clean_text(", ".join(clean_id(s, 60) for s in top), HEAD_MAX)
    head_deep = clean_text(", ".join(clean_id(s, 60) for s in deep), HEAD_MAX)
    lines = str(diff or "").splitlines()
    doc_idx = docstring_lines(diff, path)
    prose: list[str] = []
    for i in sorted(doc_idx):
        if lines[i][:1] in ("+", "-") and not lines[i].startswith(("+++", "---")):
            prose = [*prose, *(t for t in _deep_line_tokens(lines[i][1:], path) if t not in prose)]
    extra = [t for t in deep if t not in top]
    return {"src": label, "path": path, "n_top": len(top), "n_deep": len(deep), "top": top, "deep_only": extra,
            "docstring_tokens": [t for t in extra if t in prose], "head_top": head_top, "head_deep": head_deep,
            "top_pushed_out": [s for s in top if clean_id(s, 60) in head_top and clean_id(s, 60) not in head_deep]}


def _api_json(path: str, token: str) -> Any:
    req = urllib.request.Request(f"https://gitlab.com/api/v4/{path}", headers={"PRIVATE-TOKEN": token})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (fixed https host)
        return json.loads(resp.read())


def _git_file_diffs(sha: str) -> list[tuple[str, str]]:
    names = subprocess.run(["git", "-C", str(ROOT), "show", "--format=", "--name-only", sha],
                           capture_output=True, text=True, check=True).stdout.split()
    out = []
    for name in names:
        raw = subprocess.run(["git", "-C", str(ROOT), "show", "--format=", "-U3", sha, "--", name],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        start = next((i for i, ln in enumerate(raw) if ln.startswith("@@")), len(raw))
        out.append((name, "\n".join(raw[start:])))
    return out


def cmd_realdiff(args: argparse.Namespace) -> int:
    token = Path(args.token_file).expanduser().read_text(encoding="utf-8").strip()
    reports = []
    for iid in [int(x) for x in args.mrs.split(",") if x]:
        for d in _api_json(f"projects/{PROJECT}/merge_requests/{iid}/diffs?per_page=100", token):
            reports.append(symbol_report(f"!{iid}", d.get("new_path") or d.get("old_path"), d.get("diff") or ""))
    for sha in [x for x in args.commits.split(",") if x]:
        for name, diff in _git_file_diffs(sha):
            reports.append(symbol_report(f"git {sha}", name, diff))
    Path(args.out).write_text(json.dumps(reports, indent=1) + "\n", encoding="utf-8")
    for r in reports:
        print(f"{r['src']:12} {r['path'][:50]:50} top={r['n_top']:3} deep={r['n_deep']:3} "
              f"docstring={len(r['docstring_tokens']):3} pushed_out={len(r['top_pushed_out'])}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    en = sub.add_parser("enrich")
    en.add_argument("--out", required=True)
    en.add_argument("--probe", default=str(PROBE))
    en.add_argument("--policy", default=str(ROOT / "turnike-policy.yml"))
    en.add_argument("--endpoint", default="http://127.0.0.1:8000")
    en.add_argument("--api-key-file", default=str(Path.home() / ".config" / "turnike_api_key_eval"))
    en.add_argument("--pace", type=float, default=0.5)
    rd = sub.add_parser("realdiff")
    rd.add_argument("--mrs", default="")
    rd.add_argument("--commits", default="")
    rd.add_argument("--out", required=True)
    rd.add_argument("--token-file", default="~/.config/turnike_gitlab_ci_token")
    args = ap.parse_args(argv)
    return {"enrich": cmd_enrich, "realdiff": cmd_realdiff}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
