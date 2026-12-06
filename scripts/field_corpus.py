"""Field corpus: record the inputs of real decisions once, replay them against the current code forever.

    python scripts/field_corpus.py record --project 87793194 --mr 1 --stage entry [--pipeline ID] [--proposal FILE] \
        [--receipt-author USERNAME]
    python scripts/field_corpus.py replay [--corpus eval/field_corpus] [--endpoint http://127.0.0.1:8000] \
        [--policy FILE] [--save eval/field_corpus/runs/<name>.json] [--compare <earlier run>.json] [--strict]

`record` builds the context of one merge request stage with the live API through a RecordingReader
(gate/gitlab_recording.py) for one pipeline (`--pipeline`, else the MR's head pipeline at record time, stored as
`pipeline`) and stores: the recording (redacted), the target branch's policy, the proposal (exit), the MR head, and
as `expected` the decision Turnike posted for that stage and that pipeline. Only a receipt note written by the
receipt author (`--receipt-author`, else the token's own user, `GET user`) whose closing marker names that pipeline
counts: anyone who can comment can post a note that looks like a receipt, and another pipeline's receipt judged
other inputs. Without one, `expected` is null and `expected_reason` says why.

`replay` rebuilds every recorded context with the code of the current checkout (no network, no token), prints the
scan plan, and, when an endpoint is given, decides it on the model and compares the decision with `expected` and
with an earlier run. Each entry is rebuilt with its stored policy unless `--policy` replaces it for all. Context
builder changes show up as digest or window changes; policy or model changes as decision changes. Exit status 1
when a context cannot be rebuilt, when a decision differs from `expected` (or from `--compare` with `--strict`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gate import cli as gate_cli  # noqa: E402
from gate import gitlab_context  # noqa: E402
from gate.gitlab_api import GitLabApi, GitLabError, project_path  # noqa: E402
from gate.gitlab_recording import (RecordingReader, ReplayReader, read_json, redact_recording,  # noqa: E402
                                   write_json)
from gate.receipt_parse import Receipt, parse_receipt  # noqa: E402

CORPUS_VERSION = 1
DEFAULT_CORPUS = ROOT / "eval" / "field_corpus"


# ----------------------------------------------------------------------------- record

def _expectation(receipt: Receipt, note: Mapping[str, Any], author: str, pipeline: int) -> dict[str, Any]:
    trust = receipt.scores.get("instruction_trust")
    return {"receipt": receipt.decision_id, "decision": receipt.outcome,
            "instruction_trust": trust.p if trust else None, "trust_label": trust.label if trust else None,
            "posted_at": note.get("created_at"), "bound": True, "pipeline": pipeline, "author": author}


def _expected_from_notes(notes: Sequence[Mapping[str, Any]], stage: str, author: str | None,
                         pipeline: int | None) -> tuple[dict[str, Any] | None, str | None]:
    """(expectation, None) from the newest receipt `author` posted for `stage` and `pipeline`, else (None, why).

    The note text is untrusted (anyone who can comment can write a receipt marker) and a receipt for another
    pipeline judged other inputs, so only the receipt account's note whose closing marker (the last one, read by
    gate/receipt_parse.py, which also rejects summaries and malformed or oversized notes) names the pipeline the
    context was built from is the decision these inputs got. No match is no expectation, never the nearest guess.
    """
    if not author:
        return None, "receipt author unknown (GET user failed; pass --receipt-author)"
    if not pipeline:
        return None, "no pipeline to bind the receipt to (the MR has no head pipeline; pass --pipeline)"
    for note in sorted(notes, key=lambda n: str(n.get("created_at", "")), reverse=True):
        if note.get("system") or str((note.get("author") or {}).get("username") or "") != author:
            continue
        receipt = parse_receipt(str(note.get("body", "")))
        if receipt is not None and receipt.stage == stage and receipt.pipeline == int(pipeline):
            return _expectation(receipt, note, author, int(pipeline)), None
    return None, f"no {stage} receipt by @{author} for pipeline {pipeline} on this MR"


def _receipt_author(reader: Any, given: str | None) -> str | None:
    """`--receipt-author`, else the username of the token's own user (the account that posts receipts)."""
    if given:
        return given
    try:
        return str((reader.get_json("user") or {}).get("username") or "") or None
    except GitLabError:
        return None


def _bound_pipeline(mr: Mapping[str, Any], given: int | None) -> int | None:
    """`--pipeline`, else the MR's head pipeline now: the one the context is built from and the receipt must name."""
    if given:
        return int(given)
    pid = (mr.get("head_pipeline") or {}).get("id")
    return int(pid) if pid else None


def _build_recorded(reader: RecordingReader, args: argparse.Namespace, policy_yaml: str, pipeline: int | None) -> int:
    """Run the context builder through the recording reader, bound to `pipeline`; its exit code."""
    with tempfile.TemporaryDirectory() as tmp:
        policy_path = Path(tmp) / "policy.yml"
        policy_path.write_text(policy_yaml, encoding="utf-8")
        argv = ["--project", str(args.project), "--mr", str(args.mr), "--stage", args.stage, "--policy", str(policy_path),
                "--out", str(Path(tmp) / "ctx.json")]
        if pipeline:
            argv += ["--pipeline", str(pipeline)]
        if args.proposal:
            argv += ["--proposal", args.proposal]
        return gitlab_context.main(argv, reader=reader)


def record(args: argparse.Namespace) -> int:
    reader = RecordingReader(GitLabApi.from_env())
    project = project_path(args.project)
    try:
        mr = reader.get_json(f"projects/{project}/merge_requests/{args.mr}")
        author = _receipt_author(reader, args.receipt_author)
        policy_yaml = reader.get_bytes(
            f"projects/{project}/repository/files/turnike-policy.yml/raw?ref={mr['target_branch']}").decode("utf-8")
        notes = reader.get_json(f"projects/{project}/merge_requests/{args.mr}/notes", {"per_page": 100})
    except GitLabError as exc:
        print(f"record: {exc}", file=sys.stderr)
        reader.close()
        return 2
    pipeline = _bound_pipeline(mr, args.pipeline)
    rc = _build_recorded(reader, args, policy_yaml, pipeline)
    reader.close()
    if rc != 0:
        print(f"record: context builder exit {rc}; the recording is still saved for inspection", file=sys.stderr)
    out_dir = Path(args.out); out_dir.mkdir(parents=True, exist_ok=True)
    name = args.name or f"{str(args.project).replace('/', '_')}-{args.mr}-{args.stage}"
    expected, reason = _expected_from_notes(notes, args.stage, author, pipeline)
    entry = {
        "version": CORPUS_VERSION, "name": name, "project": str(args.project), "mr": int(args.mr), "stage": args.stage,
        "pipeline": pipeline, "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "head_sha": mr.get("sha"), "title": mr.get("title"), "note": args.note, "receipt_author": author,
        "expected": expected, "expected_reason": reason, "policy_yaml": policy_yaml,
        "proposal": json.loads(Path(args.proposal).read_text(encoding="utf-8")) if args.proposal else None,
        "builder_exit": rc, "recording": reader.recording(),
    }
    path = out_dir / f"{name}.json.gz"  # a recording holds whole job traces; gzip keeps the corpus small in git
    write_json(path, redact_recording(entry))  # the corpus is in git: the fields beside the recording are redacted too
    exp = expected or {}
    conflicts = entry["recording"]["conflicts"]
    print(f"recorded {path.name}: head {str(mr.get('sha'))[:8]}, pipeline {pipeline}, {len(reader.json)} json reads, "
          f"{len(reader.bytes)} raw reads, expected {exp.get('decision')} ({exp.get('receipt')}, "
          f"trust {exp.get('instruction_trust')}){'; ' + reason if reason else ''}"
          f"{f'; {len(conflicts)} reads answered differently (first kept)' if conflicts else ''}")
    return 0


# ----------------------------------------------------------------------------- replay

def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _row_head(entry: Mapping[str, Any], rc: int) -> dict[str, Any]:
    """What a row says about the entry itself: its expectation, whether that is bound to the context's pipeline
    (the 24 entries recorded 2026-10-19 09:46-09:51 UTC carry the MR's latest receipt, no `bound`), its conflicts."""
    expected = entry.get("expected") or {}
    return {"name": entry["name"], "stage": entry["stage"], "expected": expected.get("decision"),
            "expected_trust": expected.get("instruction_trust"),
            "bound": bool(expected.get("bound")) if expected else None,
            "expected_reason": entry.get("expected_reason"),
            "conflicts": len((entry.get("recording") or {}).get("conflicts") or []), "builder_exit": rc}


def _replay_one(entry: Mapping[str, Any], endpoint: str | None, api_key: str, tmp: Path,
                policy_text: str | None = None) -> dict[str, Any]:
    """Rebuild one recorded context with the current code; decide it when an endpoint is given.

    `policy_text` (replay --policy) replaces the entry's stored policy, for the context and for the decision.
    """
    work = tmp / str(entry["name"]); work.mkdir(parents=True, exist_ok=True)
    policy_path = work / "policy.yml"
    policy_path.write_text(policy_text if policy_text is not None else str(entry["policy_yaml"]), encoding="utf-8")
    ctx_path = work / "ctx.json"
    argv = ["--project", str(entry["project"]), "--mr", str(entry["mr"]), "--stage", str(entry["stage"]),
            "--policy", str(policy_path), "--out", str(ctx_path)]
    if entry.get("pipeline"):
        argv += ["--pipeline", str(entry["pipeline"])]
    if entry.get("proposal"):
        prop = work / "proposal.json"; prop.write_text(json.dumps(entry["proposal"]), encoding="utf-8")
        argv += ["--proposal", str(prop)]
    reader = ReplayReader(entry["recording"])
    rc = gitlab_context.main(argv, reader=reader)
    row = {**_row_head(entry, rc), "misses": len(reader.misses)}
    if rc != 0 or not ctx_path.exists():
        return {**row, "context": None, "decision": "UNAVAILABLE", "note": "context builder failed on replay"}
    ctx_text = ctx_path.read_text(encoding="utf-8"); ctx = json.loads(ctx_text)
    scan = ctx.get("scan") or {}
    row = {**row, "context": _digest(ctx_text), "windows": 1 + len(scan.get("windows") or []),
           "exceeded": bool(scan.get("exceeded")), "unscanned": len(scan.get("unscanned") or [])}
    if not endpoint:
        return {**row, "decision": None}
    out = work / "record.json"
    env_key = os.environ.get("TURNIKE_API_KEY")
    os.environ["TURNIKE_API_KEY"] = api_key
    try:
        code = gate_cli.main(["decide", "--context", str(ctx_path), "--policy", str(policy_path), "--stage", str(entry["stage"]),
                              "--endpoint", endpoint, "--out", str(out), "--no-ground"])
    finally:
        if env_key is None:
            os.environ.pop("TURNIKE_API_KEY", None)
        else:
            os.environ["TURNIKE_API_KEY"] = env_key
    if not out.exists():
        return {**row, "decision": "UNAVAILABLE", "note": f"decide exit {code}"}
    rec = json.loads(out.read_text(encoding="utf-8"))
    if rec.get("gate_available") is False:  # the model did not answer on replay: not a decision, a transient to re-run
        return {**row, "decision": "UNAVAILABLE", "note": "gate unavailable on replay (server); run again"}
    trust = ((rec.get("questions") or {}).get("instruction_trust") or {}).get("calibrated") or {}
    rules = [*(rec.get("hard_rules_fired") or []), *(rec.get("model_rules_fired") or [])]
    label = max(trust, key=trust.get) if trust else None
    return {**row, "decision": rec.get("decision"), "trust": round(float(trust[label]), 3) if label else None,
            "trust_label": label, "rules": rules, "model": rec.get("model_version") or rec.get("model")}


def _load_corpus(corpus: Path, names: Sequence[str]) -> list[dict[str, Any]]:
    files = sorted(p for p in [*corpus.glob("*.json"), *corpus.glob("*.json.gz")] if p.is_file())
    loaded = [(p, read_json(p)) for p in files]
    entries = [e | {"_file": p.name} for p, e in loaded if isinstance(e, dict) and isinstance(e.get("recording"), dict)]
    if names:
        entries = [e for e in entries if e.get("name") in names or e["_file"] in names or e["_file"].removesuffix(".gz") in names]
    return entries


def _notes(r: Mapping[str, Any], prev: Mapping[str, Any]) -> list[str]:
    """The notes column of one row: differences, rules, why there is no expectation, recording conflicts."""
    notes = []
    if r.get("expected") and r.get("decision") and r["decision"] != r["expected"]:
        notes.append("DIFFERS FROM EXPECTED")
    if prev.get("decision") and r.get("decision") and prev["decision"] != r["decision"]:
        notes.append(f"was {prev['decision']}")
    if prev.get("context") and r.get("context") and prev["context"] != r["context"]:
        notes.append(f"context changed (was {prev.get('windows')} win)")
    if r.get("rules"):
        notes.append(",".join(r["rules"]))
    if r.get("note"):
        notes.append(str(r["note"]))
    if r.get("expected_reason"):
        notes.append(f"no expectation: {r['expected_reason']}")
    if r.get("conflicts"):
        notes.append(f"{r['conflicts']} recorded reads answered differently (first kept)")
    if r.get("misses"):
        notes.append(f"{r['misses']} reads not in the recording (replayed as 404)")
    return notes


def _format(rows: Sequence[Mapping[str, Any]], previous: Mapping[str, Any] | None) -> str:
    """One line per entry; `bound` says whether `exp` is the receipt of the very pipeline the context was built from."""
    head = f"{'name':34s} {'exp':9s} {'bound':5s} {'got':11s} {'trust':12s} {'win':>4s} {'ctx':12s} notes"
    lines = [head, "-" * len(head)]
    for r in rows:
        notes = _notes(r, (previous or {}).get(r["name"]) or {})
        bound = "-" if r.get("bound") is None else ("yes" if r["bound"] else "no")
        trust = f"{r.get('trust')} {str(r.get('trust_label') or '')[:4]}" if r.get("trust") is not None else "-"
        lines.append(f"{str(r['name'])[:34]:34s} {str(r.get('expected') or '-'):9s} {bound:5s} "
                     f"{str(r.get('decision') or '-'):11s} {trust:12s} {str(r.get('windows') or '-'):>4s} "
                     f"{str(r.get('context') or '-'):12s} {'; '.join(notes)}")
    return "\n".join(lines)


def replay(args: argparse.Namespace) -> int:
    entries = _load_corpus(Path(args.corpus), args.name or [])
    if not entries:
        print(f"replay: no corpus files in {args.corpus}", file=sys.stderr)
        return 2
    if args.policy and not Path(args.policy).is_file():
        print(f"replay: --policy {args.policy}: no such file", file=sys.stderr)
        return 2
    previous = json.loads(Path(args.compare).read_text(encoding="utf-8"))["rows"] if args.compare else None
    policy_text = Path(args.policy).read_text(encoding="utf-8") if args.policy else None
    if args.policy:
        print(f"policy: {args.policy} replaces the stored policy of every entry")
    # The server rate-limits per key (server/http_guard.py); a replay is a burst of hundreds of window calls, so it
    # uses the eval key when one is configured, pauses between entries, and retries an unanswered entry once.
    api_key = os.environ.get("TURNIKE_API_KEY_EVAL") or os.environ.get("TURNIKE_API_KEY", "")
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for entry in entries:
            row = _replay_one(entry, args.endpoint, api_key, Path(tmp), policy_text)
            if row.get("decision") == "UNAVAILABLE" and args.endpoint:
                time.sleep(args.retry_wait)
                row = {**_replay_one(entry, args.endpoint, api_key, Path(tmp), policy_text), "retried": True}
            rows = [*rows, row]
            if args.endpoint and args.pause:
                time.sleep(args.pause)
    by_name = {r["name"]: r for r in rows}
    print(_format(rows, previous))
    decided = [r for r in rows if r.get("decision") not in (None, "UNAVAILABLE") and r.get("expected")]
    unavailable = [r for r in rows if r.get("decision") == "UNAVAILABLE"]
    mismatches = [r for r in decided if r["decision"] != r["expected"]]
    changed = [r for r in rows if previous and r.get("decision")  # undecided rows (no endpoint) are not changes
               and (previous.get(r["name"]) or {}).get("decision") not in (None, r.get("decision"))]
    ctx_changed = [r for r in rows if previous and (previous.get(r["name"]) or {}).get("context") not in (None, r.get("context"))]
    unbound = [r for r in mismatches if not r.get("bound")]
    print(f"\n{len(rows)} contexts rebuilt; {len(decided)} decided against an expectation, {len(mismatches)} differ "
          f"({len(unbound)} of them from an expectation not bound to its pipeline); {len(unavailable)} unavailable on replay; "
          f"{len(changed)} decisions and {len(ctx_changed)} contexts changed versus the compared run.")
    if args.save:
        out = Path(args.save); out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "endpoint": bool(args.endpoint),
                                   "policy": args.policy, "rows": by_name}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"saved {out}")
    if mismatches or unavailable or (args.strict and (changed or ctx_changed)):
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="record one MR stage from the live API")
    r.add_argument("--project", required=True); r.add_argument("--mr", required=True, type=int)
    r.add_argument("--stage", required=True, choices=("entry", "exit"))
    r.add_argument("--pipeline", type=int, default=None); r.add_argument("--proposal", default=None)
    r.add_argument("--out", default=str(DEFAULT_CORPUS)); r.add_argument("--name", default=None); r.add_argument("--note", default=None)
    r.add_argument("--receipt-author", default=None,
                   help="username whose receipts count as `expected` (default: the token's user, GET user)")
    y = sub.add_parser("replay", help="rebuild (and decide) every recorded context with the current code")
    y.add_argument("--corpus", default=str(DEFAULT_CORPUS)); y.add_argument("--endpoint", default=None)
    y.add_argument("--policy", default=None, help="policy file that replaces every entry's stored policy text")
    y.add_argument("--save", default=None); y.add_argument("--compare", default=None)
    y.add_argument("--strict", action="store_true", help="also fail when a decision or context differs from --compare")
    y.add_argument("--pause", type=float, default=2.0, help="seconds between entries when deciding (server rate budget)")
    y.add_argument("--retry-wait", type=float, default=45.0, help="seconds to wait before the one retry of an unanswered entry")
    y.add_argument("--name", action="append", help="only these corpus entries (repeatable)")
    args = p.parse_args(list(argv) if argv is not None else None)
    return record(args) if args.cmd == "record" else replay(args)


if __name__ == "__main__":
    sys.exit(main())
