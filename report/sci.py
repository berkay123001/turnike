"""Software Carbon Intensity (SCI, ISO/IEC 21031) and energy accounting for Turnike."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

JOULES_PER_KWH = 3_600_000.0
MG_PER_GRAM = 1_000.0

FRONTIER_RUN_S = 75.0
FRONTIER_CREDITS = 2.5
FRONTIER_RUNNER_J = 750.0
FRONTIER_LLM_J = 750.0
FRONTIER_J = FRONTIER_RUNNER_J + FRONTIER_LLM_J

DEFAULT_LOCAL_GPU_J = 27.0
RULES_ONLY_J = 0.015
SERVERLESS_GPU_J = 65.0
CPU_08B_J = 60.0
CI_RERUN_J = 360.0

GRID_INTENSITIES_G_PER_KWH: Mapping[str, float] = {
    "us-east1": 479.0,
    "tr": 441.0,
    "us-central1": 386.0,
    "eu-central1": 344.0,
    "eu-west1": 148.0,
    "global": 475.0,
}

# Local GPU slice: TE ~150 kgCO2e over a 4-year life (126,144,000 s) -> mgCO2e per second of decision time.
LOCAL_GPU_EMBODIED_MG_PER_S = 150_000_000.0 / 126_144_000.0
DEFAULT_DECISION_S = 0.165  # documented window behind the 0.196 mgCO2e constant, used only without any latency

EMBODIED_MGCO2E_PER_UNIT: Mapping[str, float] = {
    "rules_only": 0.0003,
    "turnike_local_gpu": 0.196,
    "turnike_serverless_gpu": 0.654,
    "turnike_cpu_08b": 1.188,
    "frontier_agent_run": 25.0,
}


@dataclass(frozen=True)
class NormalizedDecision:
    """Immutable subset of a DecisionRecord needed for SCI accounting."""

    stage: str
    decision: str
    mr_iid: int
    latency_ms: float
    energy_j: float | None
    gate_available: bool
    latency_reported: bool = False
    # Grounded receipts (gate/ground.py): already included in energy_j / latency_ms, kept apart here.
    grounding_energy_j: float | None = None
    grounding_latency_ms: float | None = None


NON_RECORD_SUFFIXES = (".provenance.json",)
NON_RECORD_NAMES = frozenset({"index.json"})


def _finite_non_negative(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val >= 0.0 else None


def normalize_record(raw: Mapping[str, Any]) -> NormalizedDecision:
    """Extract SCI-relevant fields from a raw record dict, tolerating unknown or missing keys."""
    stage_raw = str(raw.get("stage", "exit"))
    stage = stage_raw if stage_raw in ("entry", "exit") else "exit"
    dec_raw = str(raw.get("decision", "ESCALATE"))
    decision = dec_raw if dec_raw in ("ALLOW", "ESCALATE", "BLOCK") else "ESCALATE"
    mr_val = raw.get("mr_iid", 0)
    mr_iid = int(mr_val) if isinstance(mr_val, int) and not isinstance(mr_val, bool) and mr_val >= 0 else 0
    latency = _finite_non_negative(raw.get("latency_ms"))
    energy = _finite_non_negative(raw.get("energy_j"))
    avail_raw = raw.get("gate_available", True)
    gate_available = bool(avail_raw) if isinstance(avail_raw, bool) else True
    return NormalizedDecision(stage, decision, mr_iid, latency if latency is not None else 165.0, energy, gate_available,
                              latency is not None, _finite_non_negative(raw.get("energy_j_grounding")),
                              _finite_non_negative(raw.get("latency_ms_grounding")))


def is_record_file(path: Path) -> bool:
    """False for files the CI writes next to the records: `<stem>.provenance.json` and a pages `index.json`."""
    return path.name not in NON_RECORD_NAMES and not path.name.endswith(NON_RECORD_SUFFIXES)


def looks_like_record(data: Any) -> bool:
    """A DecisionRecord (or a partial one) names its stage or decision; provenance and other JSON do not."""
    return isinstance(data, dict) and ("stage" in data or "decision" in data)


def load_decision_records(decisions_dir: str | Path) -> tuple[tuple[NormalizedDecision, ...], int]:
    """Load the DecisionRecords of `decisions_dir`, returning (records, skipped_count).

    `.provenance.json` files and `index.json` are not decisions and are ignored by name. A JSON file that
    is not a record (invalid JSON, not an object, or neither `stage` nor `decision`) counts as skipped.
    """
    base = Path(decisions_dir)
    if not base.exists():
        return (), 0
    loaded: list[NormalizedDecision] = []
    skipped = 0
    for path in sorted(p for p in base.glob("*.json") if is_record_file(p)):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            skipped += 1
            continue
        if not looks_like_record(data):
            skipped += 1
            continue
        loaded.append(normalize_record(data))
    return tuple(loaded), skipped


def resolve_grid_intensity(region: str | None = None, env: Mapping[str, str] | None = None) -> tuple[str, float]:
    """Resolve (region_key, gCO2e_per_kWh) from CLI flag, environment, or default ('tr')."""
    environ = env if env is not None else os.environ
    chosen = (region or environ.get("TURNIKE_GRID_REGION") or "tr").strip().lower()
    override = environ.get("TURNIKE_GRID_G_PER_KWH")
    if override is not None:
        try:
            val = _finite_non_negative(float(override))
        except ValueError:
            val = None
        if val is not None and val > 0.0:
            return chosen, val
    if chosen not in GRID_INTENSITIES_G_PER_KWH:
        raise ValueError(f"Unknown grid region {chosen!r}; choose from {sorted(GRID_INTENSITIES_G_PER_KWH)}")
    return chosen, GRID_INTENSITIES_G_PER_KWH[chosen]


def _compute_sci_entry(energy_j: float, intensity_g_per_kwh: float, embodied_mg: float, scale: float = 1.0) -> dict[str, float]:
    """Compute ISO/IEC 21031 SCI = ((E * I) + M) / R scaled by `scale` units per R."""
    e_j = energy_j * scale
    e_kwh = e_j / JOULES_PER_KWH
    op_mg = (e_j * intensity_g_per_kwh) / 3_600.0
    m_mg = embodied_mg * scale
    total_mg = op_mg + m_mg
    return {
        "e_j": round(e_j, 4),
        "e_kwh": round(e_kwh, 9),
        "i_gco2e_per_kwh": round(intensity_g_per_kwh, 2),
        "operational_mgco2e": round(op_mg, 6),
        "embodied_mgco2e": round(m_mg, 6),
        "sci_mgco2e": round(total_mg, 6),
        "sci_gco2e": round(total_mg / MG_PER_GRAM, 9),
    }


def _count_breakdowns(records: Sequence[NormalizedDecision], skipped: int) -> dict[str, Any]:
    by_stage = {"entry": 0, "exit": 0}
    by_decision = {"ALLOW": 0, "ESCALATE": 0, "BLOCK": 0}
    by_pair: dict[str, int] = {}
    mrs = {r.mr_iid for r in records if r.mr_iid > 0}
    for rec in records:
        by_stage[rec.stage] = by_stage.get(rec.stage, 0) + 1
        by_decision[rec.decision] = by_decision.get(rec.decision, 0) + 1
        by_pair[f"{rec.stage}:{rec.decision}"] = by_pair.get(f"{rec.stage}:{rec.decision}", 0) + 1
    unique_mrs = len(mrs) if mrs else (1 if records else 0)
    return {"total": len(records), "unique_mrs": unique_mrs, "by_stage": by_stage, "by_decision": by_decision, "by_stage_and_decision": by_pair, "skipped_invalid_files": skipped}


def _energy_breakdown(records: Sequence[NormalizedDecision]) -> dict[str, Any]:
    measured = [r.energy_j for r in records if r.energy_j is not None]
    measured_sum = float(sum(measured))
    measured_count = len(measured)
    null_count = len(records) - measured_count
    mean_j = (measured_sum / measured_count) if measured_count > 0 else None
    per_dec_j = mean_j if mean_j is not None else DEFAULT_LOCAL_GPU_J
    total_n = len(records)
    imputed_local_j = measured_sum + null_count * per_dec_j
    grounded = [r for r in records if r.grounding_energy_j is not None or r.grounding_latency_ms is not None]
    grounding_j = float(sum(r.grounding_energy_j or 0.0 for r in grounded))
    return {
        # Part of measured_sum_j spent on grounded receipts (extra scoring after a non-ALLOW decision).
        "grounding": {"records": len(grounded), "sum_j": round(grounding_j, 4),
                      "mean_j_per_grounded_record": round(grounding_j / len(grounded), 4) if grounded else None,
                      "sum_latency_ms": round(float(sum(r.grounding_latency_ms or 0.0 for r in grounded)), 3)},
        "measured_sum_j": round(measured_sum, 4),
        "measured_count": measured_count,
        "null_count": null_count,
        "mean_measured_j": round(mean_j, 4) if mean_j is not None else None,
        "turnike_j_per_decision": round(per_dec_j, 4),
        "imputed_total_j": round(imputed_local_j, 4),
        "alternatives_total_j": {
            "rules_only": round(total_n * RULES_ONLY_J, 4),
            "turnike_local_gpu": round(imputed_local_j, 4),
            "turnike_serverless_gpu": round(total_n * SERVERLESS_GPU_J, 4),
            "turnike_cpu_08b": round(total_n * CPU_08B_J, 4),
            "frontier_agent_run": round(total_n * FRONTIER_J, 4),
        },
    }


def _usable_latency(record: NormalizedDecision) -> bool:
    return record.latency_reported and record.gate_available and record.latency_ms > 0.0


def median_latency_ms(records: Sequence[NormalizedDecision]) -> tuple[float | None, int]:
    """Median server-side latency of the records that reported one with the model available, and their count."""
    values = sorted(r.latency_ms for r in records if _usable_latency(r))
    if not values:
        return None, 0
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2.0
    return median, len(values)


def _latency_assumption(median_ms: float | None, n: int) -> dict[str, Any]:
    if median_ms is None:
        return {"id": "turnike_gpu_latency_s", "parameter": "Median server-side gate latency of the summarised decisions", "value": None, "unit": "s", "tag": "UNKNOWN", "source": "no summarised DecisionRecord carries latency_ms"}
    return {"id": "turnike_gpu_latency_s", "parameter": "Median server-side gate latency of the summarised decisions (model pass + NVML sampling; excludes network and CI overhead)", "value": round(median_ms / 1000.0, 6), "unit": "s", "tag": "MEASURED", "source": f"median of latency_ms over {n} DecisionRecords"}


def build_assumptions(median_ms: float | None = None, n_latency: int = 0) -> list[dict[str, Any]]:
    """Return the audited list of MEASURED, ESTIMATED and NOT MEASURED parameters with sources."""
    return [
        {"id": "frontier_run_s", "parameter": "GitLab Duo frontier flow duration (2 vCPU, 8 GB)", "value": FRONTIER_RUN_S, "unit": "s", "tag": "MEASURED", "source": "Measured in this project (72-77 s range on GitLab SaaS runner)"},
        {"id": "frontier_credits", "parameter": "GitLab Duo credits per frontier agent flow run", "value": FRONTIER_CREDITS, "unit": "credits", "tag": "MEASURED", "source": "Measured in this project (GitLab Duo billing log)"},
        _latency_assumption(median_ms, n_latency),
        {"id": "turnike_cpu_latency_s", "parameter": "Turnike-JEV-0.8B CPU latency on 2 vCPU runner", "value": 4.0, "unit": "s", "tag": "NOT MEASURED", "source": "Hypothetical CPU fallback; no Turnike-JEV-0.8B CPU run exists in this project"},
        {"id": "default_local_gpu_j", "parameter": "Fallback energy per RTX 5060 Ti decision when NVML is null", "value": DEFAULT_LOCAL_GPU_J, "unit": "J", "tag": "ESTIMATED", "source": "https://www.nvidia.com/en-us/geforce/graphics-cards/50-series/rtx-5060-family/ (180W TDP * ~0.165s)"},
        {"id": "serverless_gpu_j", "parameter": "Serverless GPU energy per decision (active + cold-start share)", "value": SERVERLESS_GPU_J, "unit": "J", "tag": "ESTIMATED", "source": "https://www.nvidia.com/en-us/data-center/l4/ + https://www.google.com/about/datacenters/efficiency/"},
        {"id": "cpu_08b_j", "parameter": "2-vCPU runner energy for 4 s 0.8B CPU fallback (15 W * 4 s)", "value": CPU_08B_J, "unit": "J", "tag": "NOT MEASURED", "source": "Hypothetical alternative, 4 s is not measured; power from https://www.cloudcarbonfootprint.org/docs/methodology/ + https://docs.gitlab.com/ci/runners/hosted_runners/linux/"},
        {"id": "frontier_j", "parameter": "Conservative frontier flow energy (750 J runner + 750 J LLM)", "value": FRONTIER_J, "unit": "J", "tag": "ESTIMATED", "source": "https://arxiv.org/abs/2311.16863 + https://arxiv.org/abs/2310.03003 + https://epoch.ai/gradient-updates/how-much-energy-does-chatgpt-use"},
        {"id": "grid_intensity", "parameter": "Location-based grid carbon intensity (gCO2e/kWh)", "value": dict(GRID_INTENSITIES_G_PER_KWH), "unit": "gCO2e/kWh", "tag": "ESTIMATED", "source": "https://ember-energy.org/data/electricity-data-explorer/ + https://cloud.google.com/sustainability/region-carbon"},
        {"id": "local_gpu_embodied_rate", "parameter": "Local GPU slice embodied carbon per second of decision time (150 kgCO2e over 4 years); multiplied by each record's latency", "value": round(LOCAL_GPU_EMBODIED_MG_PER_S, 6), "unit": "mgCO2e/s", "tag": "ESTIMATED", "source": "https://doc.boavizta.org/ + https://www.cloudcarbonfootprint.org/docs/methodology/#embodied-emissions"},
        {"id": "embodied_carbon", "parameter": "Amortized hardware embodied carbon per functional unit (turnike_local_gpu: fallback for records without latency, 0.165 s window)", "value": dict(EMBODIED_MGCO2E_PER_UNIT), "unit": "mgCO2e", "tag": "ESTIMATED", "source": "https://doc.boavizta.org/ + https://www.cloudcarbonfootprint.org/docs/methodology/#embodied-emissions"},
    ]


def local_gpu_embodied(records: Sequence[NormalizedDecision]) -> dict[str, Any]:
    """Embodied carbon of the local GPU slice, scaled by each record's measured decision time.

    Per record: rate x that record's latency in seconds. A record without a usable latency (none reported,
    or fail-closed) gets the median of the records that have one. With no latency at all, every record gets
    the documented 0.165 s window (the 0.196 mgCO2e constant), tagged ESTIMATED.
    """
    median_ms, n_measured = median_latency_ms(records)
    if median_ms is None:
        return {"mgco2e_per_decision": round(EMBODIED_MGCO2E_PER_UNIT["turnike_local_gpu"], 6),
                "rate_mgco2e_per_s": round(LOCAL_GPU_EMBODIED_MG_PER_S, 6), "seconds_per_decision": DEFAULT_DECISION_S,
                "records_with_latency": 0, "records_median_filled": 0,
                "tag": "ESTIMATED", "method": "no record latency: documented 0.165 s window (0.196 mgCO2e constant)"}
    fallback_s = median_ms / 1000.0
    seconds = [r.latency_ms / 1000.0 if _usable_latency(r) else fallback_s for r in records]
    mean_s = sum(seconds) / len(seconds)
    return {"mgco2e_per_decision": round(LOCAL_GPU_EMBODIED_MG_PER_S * mean_s, 6),
            "rate_mgco2e_per_s": round(LOCAL_GPU_EMBODIED_MG_PER_S, 6), "seconds_per_decision": round(mean_s, 6),
            "records_with_latency": n_measured, "records_median_filled": len(records) - n_measured,
            "tag": "ESTIMATED rate x MEASURED latency",
            "method": "per record: rate x latency_ms/1000; records without latency use the median of those with one"}


def _build_sci_tables(per_dec_j: float, intensity: float, decs_per_mr: float, local_embodied_mg: float | None = None) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    unit_energies = {"rules_only": RULES_ONLY_J, "turnike_local_gpu": per_dec_j, "turnike_serverless_gpu": SERVERLESS_GPU_J, "turnike_cpu_08b": CPU_08B_J, "frontier_agent_run": FRONTIER_J}
    embodied = dict(EMBODIED_MGCO2E_PER_UNIT)
    if local_embodied_mg is not None:
        embodied = {**embodied, "turnike_local_gpu": local_embodied_mg}
    per_dec = {k: _compute_sci_entry(ej, intensity, embodied[k], 1.0) for k, ej in unit_energies.items()}
    per_mr = {k: _compute_sci_entry(ej, intensity, embodied[k], 1.0 if k == "frontier_agent_run" else decs_per_mr) for k, ej in unit_energies.items()}
    return per_dec, per_mr


def compute_sci_report(records: Sequence[NormalizedDecision], region: str = "tr", intensity_g_per_kwh: float = 441.0, skipped_files: int = 0, comparison: Any = None) -> dict[str, Any]:
    """Compute the complete sci.json payload from normalized decision records."""
    counts = _count_breakdowns(records, skipped_files)
    energy = _energy_breakdown(records)
    per_dec_j = float(energy["turnike_j_per_decision"])
    # Only an entry BLOCK prevents the frontier run. An entry ESCALATE is deferred: a person may approve it
    # (turnike-approve-entry) or fix the cause and mention the flow again, and the agent then runs, so it is
    # counted separately and never as saved.
    prevented = sum(1 for r in records if r.stage == "entry" and r.decision == "BLOCK")
    deferred = sum(1 for r in records if r.stage == "entry" and r.decision == "ESCALATE")
    exit_interceptions = sum(1 for r in records if r.stage == "exit" and r.decision in ("BLOCK", "ESCALATE"))
    gross_avoided_j = prevented * FRONTIER_J
    net_saved_j = max(0.0, gross_avoided_j - float(energy["imputed_total_j"]))
    net_saved_gco2e = (net_saved_j / JOULES_PER_KWH) * intensity_g_per_kwh
    decs_per_mr = (counts["total"] / counts["unique_mrs"]) if counts["unique_mrs"] > 0 else 1.0
    local_embodied = local_gpu_embodied(records) if records else None
    sci_per_dec, sci_per_mr = _build_sci_tables(per_dec_j, intensity_g_per_kwh, decs_per_mr,
                                                local_embodied["mgco2e_per_decision"] if local_embodied else None)
    latency_ms, n_latency = median_latency_ms(records)
    return {
        "frontier_run_s": FRONTIER_RUN_S,
        "frontier_credits": FRONTIER_CREDITS,
        "frontier_j": FRONTIER_J,
        "turnike_j_per_decision": per_dec_j,
        "turnike_median_latency_ms": round(latency_ms, 3) if latency_ms is not None else None,
        "decisions": counts["total"],
        "prevented_runs": prevented,
        "deferred_runs": deferred,
        "detail": {
            "formula": "SCI = ((E * I) + M) / R",
            "standard": "ISO/IEC 21031:2024 (Green Software Foundation SCI)",
            "grid": {"region": region, "g_co2e_per_kwh": intensity_g_per_kwh, "available_regions": dict(GRID_INTENSITIES_G_PER_KWH)},
            "counts": counts,
            "energy_j": energy,
            "prevented_frontier": {"prevented_runs": prevented, "avoided_runner_seconds": round(prevented * FRONTIER_RUN_S, 2), "avoided_credits": round(prevented * FRONTIER_CREDITS, 2), "gross_avoided_j": round(gross_avoided_j, 2), "net_saved_j": round(net_saved_j, 2), "net_saved_gco2e": round(net_saved_gco2e, 6)},
            "deferred_frontier": {"deferred_runs": deferred, "counted_as_saved": False, "note": "entry ESCALATE: the agent has not run yet; it runs once a person approves the hold or fixes the cause and mentions the flow again, so no credits or energy are claimed"},
            "early_exit": {"exit_interceptions": exit_interceptions, "avoided_ci_reruns": exit_interceptions, "estimated_ci_rerun_j_per_interception": CI_RERUN_J, "estimated_avoided_ci_j": round(exit_interceptions * CI_RERUN_J, 2)},
            "embodied_local_gpu": local_embodied,
            "sci_per_decision": sci_per_dec,
            "sci_per_mr": sci_per_mr,
            "comparison": comparison,
        },
        "assumptions": build_assumptions(latency_ms, n_latency),
    }


def _latency_text(value: Any) -> str:
    return "unknown (no record carries latency_ms)" if value is None else f"{value:.0f} ms (MEASURED, DecisionRecord latency_ms)"


def format_markdown_table(payload: Mapping[str, Any]) -> str:
    """Format a concise Markdown summary table of SCI scores and prevented-run savings."""
    detail = payload["detail"]
    grid, per_dec, per_mr, prev = detail["grid"], detail["sci_per_decision"], detail["sci_per_mr"], detail["prevented_frontier"]
    deferred = detail.get("deferred_frontier") or {"deferred_runs": payload.get("deferred_runs", 0)}
    lines = [
        f"### Turnike SCI Report (ISO/IEC 21031) — Region `{grid['region']}` ({grid['g_co2e_per_kwh']} gCO2e/kWh)",
        "",
        "| Configuration | E / decision (J) | Op. Carbon (mgCO2e) | Embodied M (mgCO2e) | SCI / decision (mgCO2e) | SCI / MR (mgCO2e) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for cfg, row in per_dec.items():
        mr_row = per_mr[cfg]
        lines.append(f"| `{cfg}` | {row['e_j']:.3f} | {row['operational_mgco2e']:.4f} | {row['embodied_mgco2e']:.4f} | {row['sci_mgco2e']:.4f} | {mr_row['sci_mgco2e']:.4f} |")
    lines.extend([
        "",
        f"- **Median server-side latency:** {_latency_text(payload.get('turnike_median_latency_ms'))}",
        f"- **Total decisions:** {payload['decisions']} (measured NVML energy: {detail['energy_j']['measured_sum_j']} J across {detail['energy_j']['measured_count']} records; {detail['energy_j']['null_count']} null)",
        f"- **Prevented frontier runs (entry BLOCK):** {prev['prevented_runs']} runs -> avoided **{prev['avoided_runner_seconds']} s**, **{prev['avoided_credits']} credits**, net **{prev['net_saved_j']} J** ({prev['net_saved_gco2e']} gCO2e)",
        f"- **Deferred frontier runs (entry ESCALATE, waiting for a person):** {deferred['deferred_runs']} runs -> not counted as saved; the agent runs once a person approves the hold or fixes the cause and mentions the flow again",
    ])
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint: `python -m report.sci --decisions decisions/ --out sci.json`."""
    parser = argparse.ArgumentParser(description="Compute ISO/IEC 21031 SCI metrics for Turnike decisions")
    parser.add_argument("--decisions", default="decisions", help="Directory containing DecisionRecord *.json files")
    parser.add_argument("--out", default="sci.json", help="Output path for sci.json")
    parser.add_argument("--region", default=None, help="Grid region key (tr, us-east1, us-central1, eu-central1, eu-west1, global)")
    parser.add_argument("--comparison", default=None, help="Optional path to comparison.json")
    args = parser.parse_args(list(argv) if argv is not None else None)
    region_key, intensity = resolve_grid_intensity(args.region)
    records, skipped = load_decision_records(args.decisions)
    comp_data = json.loads(Path(args.comparison).read_text(encoding="utf-8")) if args.comparison and Path(args.comparison).exists() else None
    payload = compute_sci_report(records, region=region_key, intensity_g_per_kwh=intensity, skipped_files=skipped, comparison=comp_data)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(format_markdown_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
