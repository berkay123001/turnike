"""Build a static HTML report from decisions/*.json, sci.json, and optional comparison.json."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence
import jinja2

from gate.schema import DecisionRecord

DEFAULT_TEMPLATE_PATH = Path(__file__).parent / "templates" / "report.html.j2"


def load_decisions(decisions_dir: str | Path) -> list[DecisionRecord]:
    """Load and validate all DecisionRecord JSON files in `decisions_dir`, newest first."""
    base = Path(decisions_dir)
    if not base.exists():
        return []
    records: list[DecisionRecord] = []
    for path in sorted(base.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        records.append(DecisionRecord.model_validate(data))
    return sorted(records, key=lambda r: r.timestamp, reverse=True)


def compute_summary(
    records: list[DecisionRecord],
    sci_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the four top-level stat tile metrics from decision records and sci.json.

    Missing sci.json does not invent frontier joules or a per-decision default.
    """
    sci = sci_data or {}
    total = int(sci.get("decisions", len(records))) if sci_data is not None else len(records)
    prevented_runs = _prevented_runs(records, sci if sci_data is not None else None)
    credits_saved, joules_saved, turnike_total_j = _savings(records, sci if sci_data is not None else None, prevented_runs)
    return {
        "decisions": total,
        "blocked": sum(1 for record in records if record.decision == "BLOCK"),
        "escalated": sum(1 for record in records if record.decision == "ESCALATE"),
        "allowed": sum(1 for record in records if record.decision == "ALLOW"),
        "prevented_runs": prevented_runs,
        "credits_saved": credits_saved,
        "joules_saved": joules_saved,
        "turnike_total_j": turnike_total_j,
        "frontier_run_s": float(sci["frontier_run_s"]) if sci_data and "frontier_run_s" in sci else "n/a",
    }


def _prevented_runs(records: list[DecisionRecord], sci: dict[str, Any] | None) -> int:
    if sci is not None and "prevented_runs" in sci:
        return int(sci["prevented_runs"])
    return sum(1 for record in records if record.stage == "entry" and record.decision == "BLOCK")


def _measured_joules(records: list[DecisionRecord]) -> float | None:
    measured = [record.energy_j for record in records if record.energy_j is not None]
    if not measured:
        return None
    return float(sum(measured))


def _savings(
    records: list[DecisionRecord],
    sci: dict[str, Any] | None,
    prevented_runs: int,
) -> tuple[Any, Any, Any]:
    """Return credits saved, joules saved, and Turnike joules. Missing inputs are n/a."""
    if sci is None or "frontier_credits" not in sci or "frontier_j" not in sci:
        return "n/a", "n/a", "n/a"
    credits = round(prevented_runs * float(sci["frontier_credits"]), 2)
    spent = _measured_joules(records)
    if spent is None and "turnike_j_per_decision" in sci:
        decisions = int(sci.get("decisions", len(records)))
        spent = decisions * float(sci["turnike_j_per_decision"])
    if spent is None:
        return credits, "n/a", "n/a"
    saved = round(max(0.0, prevented_runs * float(sci["frontier_j"]) - spent), 1)
    return credits, saved, round(spent, 2)


def build_report(
    decisions_dir: str | Path = "decisions",
    sci_path: str | Path = "sci.json",
    comparison_path: str | Path = "comparison.json",
    out_path: str | Path = "public/index.html",
    template_path: str | Path = DEFAULT_TEMPLATE_PATH,
) -> Path:
    """Render decisions/*.json, sci.json, and optional comparison.json into public/index.html."""
    records = load_decisions(decisions_dir)
    sci_file = Path(sci_path)
    sci_data: dict[str, Any] | None = (
        json.loads(sci_file.read_text(encoding="utf-8")) if sci_file.exists() else None
    )
    comp_file = Path(comparison_path)
    comparison_rows: list[dict[str, Any]] = []
    if comp_file.exists():
        loaded_comp = json.loads(comp_file.read_text(encoding="utf-8"))
        if isinstance(loaded_comp, list):
            comparison_rows = loaded_comp
        elif isinstance(loaded_comp, dict) and isinstance(loaded_comp.get("rows"), list):
            comparison_rows = loaded_comp["rows"]

    summary = compute_summary(records, sci_data)
    tpl_file = Path(template_path)
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(tpl_file.parent)),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    template = env.get_template(tpl_file.name)
    html = template.render(
        summary=summary,
        records=records,
        sci=sci_data,
        comparison=comparison_rows,
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for building the static HTML report."""
    parser = argparse.ArgumentParser(description="Build Turnike static HTML report")
    parser.add_argument("--decisions-dir", default="decisions")
    parser.add_argument("--sci", default="sci.json")
    parser.add_argument("--comparison", default="comparison.json")
    parser.add_argument("--out", default="public/index.html")
    parser.add_argument("--template", default=str(DEFAULT_TEMPLATE_PATH))
    args = parser.parse_args(list(argv) if argv is not None else None)
    build_report(
        decisions_dir=args.decisions_dir,
        sci_path=args.sci,
        comparison_path=args.comparison,
        out_path=args.out,
        template_path=args.template,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
