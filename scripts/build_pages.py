#!/usr/bin/env python3
"""Build the GitLab Pages site for Turnike.

Reads the gate's decisions/ directory (gate DecisionRecords, gate/schema.py), converts every
record with gate/export_design.py into the console's record shape, writes
public/decisions/<id>.json plus the manifest public/decisions/index.json that the page reads
(a static site cannot list a folder), converts sci.json (report/sci.py output) into the
console's sci.json and copies pages/index.html to public/index.html and pages/judges.html (the static
"for judges" page, no script) to public/judges.html.

    python scripts/build_pages.py --decisions decisions --sci sci.json --out public

Only gate DecisionRecords are published, and every one is re-exported here (security review
2026-10-15, M6): the records come from MR pipeline artifacts, which run MR-branch code, so a file that
is already in the console's design shape, is not valid JSON or does not validate as a DecisionRecord is
skipped with a warning, never copied. A record id must match `^[A-Za-z0-9_-]{1,32}$` before it names a
file; any other id is skipped with a warning.
sci.json `run.flows_blocked_at_entry` counts entry BLOCKs only (the frontier run never happens);
`run.flows_deferred_at_entry` counts entry ESCALATEs (the agent runs once a person approves the hold or fixes the
cause and mentions the flow again). Both are taken from the records being published, so the page and sci.json agree.
In GitLab CI the manifest records the pipeline id and branch (CI_PIPELINE_ID, CI_COMMIT_REF_NAME).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gate.ci_receipt import ids_from_record_name  # noqa: E402
from gate.export_design import export_design, export_sci, is_design_record, is_design_sci  # noqa: E402
from gate.policy import load_policy  # noqa: E402
from gate.schema import DecisionRecord, PolicyFile  # noqa: E402

REQUIRED = ("id", "at", "mr", "gate", "decision", "questions")
DECISIONS = {"ALLOW", "ESCALATE", "BLOCK"}
PROVENANCE_SUFFIX = ".provenance.json"
RECORD_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def check(record: dict, name: str) -> None:
    missing = [k for k in REQUIRED if k not in record]
    if missing:
        raise SystemExit(f"{name}: missing fields {missing}")
    if str(record["decision"]).upper() not in DECISIONS:
        raise SystemExit(f"{name}: decision must be one of {sorted(DECISIONS)}")
    if str(record["gate"]).lower() not in {"entry", "exit", "verify"}:
        raise SystemExit(f"{name}: gate must be 'entry', 'exit' or 'verify'")


def _pipeline_id() -> int | str | None:
    raw = os.environ.get("CI_PIPELINE_ID")
    return int(raw) if raw and raw.isdigit() else raw


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path.name}: invalid JSON ({exc.msg})") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path.name}: expected a JSON object")
    return data


def _provenance(src: Path, prov_dir: Path | None, stem: str) -> dict | None:
    for candidate in ((prov_dir / f"{stem}.json") if prov_dir else None, src / f"{stem}{PROVENANCE_SUFFIX}"):
        if candidate is not None and candidate.exists():
            return _load(candidate)
    return None


def _gate_record(path: Path) -> DecisionRecord | None:
    """The file as a gate DecisionRecord, or None (warned): bad JSON, design shape, invalid record."""
    try:
        data = _load(path)
    except SystemExit as exc:
        warn(f"{exc} - skipped")
        return None
    if is_design_record(data):
        warn(f"{path.name}: design-shaped record, not a gate DecisionRecord - skipped")
        return None
    try:
        return DecisionRecord.model_validate(data)
    except ValueError as exc:
        warn(f"{path.name}: not a gate DecisionRecord ({exc.__class__.__name__}) - skipped")
        return None


def convert_records(src: Path, prov_dir: Path | None, policy: PolicyFile | None) -> list[dict[str, Any]]:
    """Return design records exported from the gate records (numbered by time); everything else is skipped."""
    gate: list[tuple[str, str, DecisionRecord]] = []
    for path in sorted(src.glob("*.json")):
        if path.name == "index.json" or path.name.endswith(PROVENANCE_SUFFIX):
            continue
        record = _gate_record(path)
        if record is not None:
            gate.append((path.name, path.stem, record))
    gate.sort(key=lambda item: (item[2].timestamp, item[0]))
    pipeline = _pipeline_id()
    converted = []
    for index, (name, stem, record) in enumerate(gate, start=1):
        # CI records (entry-<iid>-<pipeline>.json) keep the number their MR receipt shows.
        ids = ids_from_record_name(name)
        meta = ({"id": ids[0], "pipeline": ids[1], "source": name} if ids
                else {"id": f"{index:04d}", "pipeline": pipeline, "source": name})
        out = export_design(record, _provenance(src, prov_dir, stem), meta, policy)
        check(out, name)
        if not RECORD_ID.fullmatch(str(out.get("id", ""))):
            warn(f"{name}: record id {str(out.get('id'))[:40]!r} is not [A-Za-z0-9_-]{{1,32}} - skipped")
            continue
        converted.append(out)
    return converted


def entry_counts(records: list[dict[str, Any]]) -> dict[str, int]:
    """Entry BLOCK = frontier run prevented; entry ESCALATE = deferred to a person (not prevented)."""
    def count(decision: str) -> int:
        return sum(1 for r in records
                   if str(r.get("gate")).lower() == "entry" and str(r.get("decision")).upper() == decision)
    return {"flows_blocked_at_entry": count("BLOCK"), "flows_deferred_at_entry": count("ESCALATE")}


def write_sci(sci: Path, out: Path, records: list[dict[str, Any]] | None = None) -> None:
    if not sci.exists():
        print(f"note: {sci} not found, the Energy tab will show the bundled sample")
        return
    data = _load(sci)
    shaped = data if is_design_sci(data) else export_sci(data)
    if records is not None:
        shaped = {**shaped, "run": {**(shaped.get("run") or {}), **entry_counts(records)}}
    (out / "sci.json").write_text(json.dumps(shaped, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--decisions", default="decisions", help="folder with one JSON file per decision")
    ap.add_argument("--sci", default="sci.json", help="sci.json from report/sci.py (or design shape)")
    ap.add_argument("--out", default="public", help="Pages folder that will hold index.html")
    ap.add_argument("--page", default=str(ROOT / "pages" / "index.html"), help="console HTML to publish")
    ap.add_argument("--judges", default=str(ROOT / "pages" / "judges.html"), help="static judges page to publish")
    ap.add_argument("--policy", default=str(ROOT / "turnike-policy.yml"), help="policy used by the gate")
    ap.add_argument("--provenance", default=None, help="folder with <record-stem>.json GateContext files")
    args = ap.parse_args()

    src, out = Path(args.decisions), Path(args.out)
    if not src.is_dir():
        raise SystemExit(f"{src}: decisions folder not found")
    policy = load_policy(args.policy) if Path(args.policy).exists() else None
    records = convert_records(src, Path(args.provenance) if args.provenance else None, policy)

    dest = out / "decisions"
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    for record in records:
        if not RECORD_ID.fullmatch(str(record.get("id", ""))):  # convert_records checked it; never trust a name
            raise SystemExit(f"invalid record id {str(record.get('id'))[:40]!r}")
        name = f"{record['id']}.json"
        if name in files:
            # A receipt id is the stage letter and the last four digits of the pipeline id (gate/ci_receipt.py), so two
            # pipelines can share one (seen live 2026-10-19, E3312). Both decisions stay on the console; the later one
            # is shown with a suffix and keeps the id its MR receipt shows.
            suffix = 2
            while f"{record['id']}-{suffix}.json" in files:
                suffix += 1
            warn(f"decision id {record['id']} repeats across pipelines; the console shows the later one as {record['id']}-{suffix}")
            record = {**record, "id_shown_on_mr": record["id"], "id": f"{record['id']}-{suffix}"}
            name = f"{record['id']}.json"
        (dest / name).write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        files = [*files, name]

    manifest = {
        "pipeline": os.environ.get("CI_PIPELINE_ID"),
        "ref": os.environ.get("CI_COMMIT_REF_NAME"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": sorted(files),
    }
    (dest / "index.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_sci(Path(args.sci), out, records)
    shutil.copyfile(args.page, out / "index.html")
    if Path(args.judges).is_file():
        shutil.copyfile(args.judges, out / "judges.html")
    favicon = Path(args.page).parent / "favicon.svg"
    if favicon.is_file():
        shutil.copyfile(favicon, out / "favicon.svg")
    print(f"{len(files)} decisions -> {dest}/ (manifest: index.json)")


if __name__ == "__main__":
    main()
