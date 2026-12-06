#!/usr/bin/env python3
"""Measure Turnike's GPU energy per decision and write it into sci.json.

Uses NVIDIA's NVML total-energy counter (millijoules since driver load,
Volta and newer, so the RTX 5060 Ti qualifies). It reads the counter before
and after N decisions, then measures idle power for the same length of time
so you can report both the total and the part above idle.

    pip install nvidia-ml-py
    python scripts/measure_energy.py --decide turnike.gate:decide \
        --scenarios eval/scenarios.jsonl --sci sci.json

--decide names your own function as "module:function". It is called once per
line of the scenarios file with the parsed JSON object; its return value is
ignored. This measures the GPU only (not CPU or RAM); the method string written
to sci.json says so, keep that honest in the write-up.
"""
from __future__ import annotations

import argparse
import importlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path


def load_callable(spec: str):
    module, _, fn = spec.partition(":")
    if not fn:
        raise SystemExit("--decide must look like package.module:function")
    return getattr(importlib.import_module(module), fn)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--decide", required=True, help="module:function that makes one Turnike decision")
    ap.add_argument("--scenarios", required=True, help="JSONL file, one scenario per line")
    ap.add_argument("--sci", default="sci.json", help="sci.json to update")
    ap.add_argument("--gpu", type=int, default=0, help="GPU index")
    ap.add_argument("--warmup", type=int, default=5, help="decisions to run before measuring")
    a = ap.parse_args()

    import pynvml  # from the nvidia-ml-py package

    decide = load_callable(a.decide)
    scenarios = [json.loads(line) for line in Path(a.scenarios).read_text(encoding="utf-8").splitlines() if line.strip()]
    if not scenarios:
        raise SystemExit("no scenarios")

    pynvml.nvmlInit()
    try:
        h = pynvml.nvmlDeviceGetHandleByIndex(a.gpu)
        name = pynvml.nvmlDeviceGetName(h)
        name = name.decode() if isinstance(name, bytes) else name

        for s in scenarios[: a.warmup]:
            decide(s)

        e0 = pynvml.nvmlDeviceGetTotalEnergyConsumption(h)
        t0 = time.perf_counter()
        for s in scenarios:
            decide(s)
        t1 = time.perf_counter()
        e1 = pynvml.nvmlDeviceGetTotalEnergyConsumption(h)

        run_s = t1 - t0
        idle_s = min(max(run_s, 5.0), 60.0)
        i0 = pynvml.nvmlDeviceGetTotalEnergyConsumption(h)
        time.sleep(idle_s)
        i1 = pynvml.nvmlDeviceGetTotalEnergyConsumption(h)
    finally:
        pynvml.nvmlShutdown()

    n = len(scenarios)
    total_j = (e1 - e0) / 1000.0
    idle_w = (i1 - i0) / 1000.0 / idle_s
    per = total_j / n
    above_idle = max(0.0, (total_j - idle_w * run_s) / n)

    sci_path = Path(a.sci)
    sci = json.loads(sci_path.read_text(encoding="utf-8")) if sci_path.exists() else {}
    t = sci.setdefault("turnike", {})
    t.update({
        "joule_per_decision": round(per, 3),
        "joule_per_decision_above_idle": round(above_idle, 3),
        "kind": "measured",
        "method": f"NVML GPU energy counter, {name}, N={n} decisions, GPU only",
        "mean_latency_ms": round(run_s / n * 1000, 1),
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    sci_path.write_text(json.dumps(sci, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{n} decisions in {run_s:.1f} s on {name}")
    print(f"{per:.3f} J per decision ({above_idle:.3f} J above an idle draw of {idle_w:.1f} W) -> {sci_path}")


if __name__ == "__main__":
    main()
