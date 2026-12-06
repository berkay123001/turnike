"""Post the Turnike Receipt for a CI gate decision on the merge request.

    python -m gate.ci_receipt decisions/entry-7-123.json --context turnike/entry.context.json \
        --policy turnike/policy.target.yml --project $CI_PROJECT_ID --mr $CI_MERGE_REQUEST_IID \
        --pipeline $CI_PIPELINE_ID --out turnike/entry-receipt.md

Renders the guarded design receipt for posting (gate/note.py --design --for-posting: coarse evidence,
no probabilities, security review M4); if that fails for any reason it
falls back to the default renderer (gate/render_note.py). The note is posted with the token from
gate.gitlab_api (TURNIKE_GITLAB_TOKEN first). Posting never changes the gate's decision or exit
code: this command always exits 0 and reports problems on stderr without the token.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from gate.gitlab_api import GitLabApi, GitLabError, project_path
from gate.note import render_note
from gate.policy import load_policy
from gate.schema import DecisionRecord

MARKER = "<!-- turnike-receipt stage={stage} pipeline={pipeline} -->"
RECORD_STEM = re.compile(r"^(entry|exit|verify)-(\d+)-(\d+)$")
STAGE_LETTER = {"entry": "E", "exit": "X", "verify": "V"}


def receipt_id(stage: str, pipeline: str | int | None) -> str | None:
    """Short receipt number shared by the MR note and the Pages console: E/X/V + last 4 pipeline digits."""
    if pipeline is None or not str(pipeline).isdigit():
        return None
    return f"{STAGE_LETTER.get(stage, 'E')}{int(pipeline) % 10000:04d}"


def ids_from_record_name(name: str) -> tuple[str, int] | None:
    """(receipt id, pipeline id) for a CI record name such as entry-3-2948613721.json."""
    match = RECORD_STEM.match(Path(name).name.removesuffix(".json"))
    if not match:
        return None
    pipeline = int(match.group(3))
    return str(receipt_id(match.group(1), pipeline)), pipeline


def _read_json(path: str | None) -> Any:
    if not path or not Path(path).exists():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def render_receipt(record: DecisionRecord, context: Any = None, policy_path: str | None = None,
                   pipeline: str | None = None, receipt_id: str | None = None) -> str:
    """Design receipt with the safety post-processing, else the default note."""
    try:
        policy = load_policy(policy_path) if policy_path and Path(policy_path).exists() else None
        meta = {"id": receipt_id, "pipeline": pipeline, "reviewer": None, "source": None}
        body = render_note(record, design=True, sci=None, provenance=context, mr_meta=meta, policy=policy,
                           for_posting=True)
    except Exception as exc:  # noqa: BLE001 - the default note is always available
        print(f"turnike: design receipt failed ({type(exc).__name__}), using the default note", file=sys.stderr)
        body = render_note(record)
    return f"{body.rstrip()}\n\n{MARKER.format(stage=record.stage, pipeline=pipeline or '-')}\n"


def post_receipt(api: Any, project: str, mr_iid: int, body: str) -> int | None:
    """POST the note; returns the note id."""
    note = api.post_json(f"projects/{project_path(project)}/merge_requests/{mr_iid}/notes", {"body": body})
    return note.get("id") if isinstance(note, dict) else None


def main(argv: Sequence[str] | None = None, api: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="gate.ci_receipt", description=__doc__.splitlines()[0])
    parser.add_argument("record", help="gate DecisionRecord JSON written by `gate decide`")
    parser.add_argument("--context", default=None, help="GateContext JSON used for the decision")
    parser.add_argument("--policy", default=None, help="policy file the decision used")
    parser.add_argument("--project", required=True)
    parser.add_argument("--mr", type=int, required=True)
    parser.add_argument("--pipeline", default=None)
    parser.add_argument("--out", default=None, help="also write the rendered note here")
    parser.add_argument("--no-post", action="store_true", help="render only")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        record = DecisionRecord.model_validate(_read_json(args.record))
        body = render_receipt(record, _read_json(args.context), args.policy, args.pipeline,
                              receipt_id(record.stage, args.pipeline))
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(body, encoding="utf-8")
        if args.no_post:
            return 0
        note_id = post_receipt(api or GitLabApi.from_env(), args.project, args.mr, body)
        print(f"turnike: receipt posted on !{args.mr} (note {note_id})")
    except (GitLabError, OSError, ValueError) as exc:
        print(f"turnike: receipt not posted ({type(exc).__name__}: {str(exc)[:160]})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
