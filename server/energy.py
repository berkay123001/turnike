"""NVML-based GPU power and energy sampling with graceful fallback when unavailable.

NVML is initialised once per process and the device handle is cached (security review L4: calling
nvmlInit on every reading leaked init references and cost time inside the inference lock). A failed
initialisation is cached as well, so a machine without NVML does not retry on every request.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

_HANDLES: dict[int, Any] = {}
_NVML_LOCK = threading.Lock()
_UNAVAILABLE = object()


def _nvml_handle(device_index: int) -> tuple[Any, Any] | None:
    """(pynvml module, cached device handle), or None when NVML is unavailable."""
    with _NVML_LOCK:
        cached = _HANDLES.get(device_index)
        if cached is None:
            try:
                import pynvml  # type: ignore[import-not-found]

                pynvml.nvmlInit()
                cached = (pynvml, pynvml.nvmlDeviceGetHandleByIndex(device_index))
            except Exception:
                cached = _UNAVAILABLE
            _HANDLES[device_index] = cached
    return None if cached is _UNAVAILABLE else cached


def read_gpu_power_watts(device_index: int = 0) -> float | None:
    """Read instantaneous GPU power draw in Watts via pynvml, or return None if unavailable."""
    found = _nvml_handle(device_index)
    if found is None:
        return None
    pynvml, handle = found
    try:
        return float(pynvml.nvmlDeviceGetPowerUsage(handle)) / 1000.0
    except Exception:
        return None


class EnergySampler:
    """Samples GPU power draw at start and end of an operation to compute energy in Joules."""

    def __init__(
        self,
        power_reader: Callable[[], float | None] = read_gpu_power_watts,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        """Initialize with injectable power reader and monotonic clock."""
        self._power_reader = power_reader
        self._clock = clock

    def measure(self, fn: Callable[[], object]) -> tuple[object, float, float | None]:
        """Run `fn()`, returning (result, latency_ms, energy_j).

        `energy_j` is `mean_power_w * latency_s` if both power readings succeed, else None.
        """
        p_start = self._power_reader()
        t0 = self._clock()
        result = fn()
        latency_s = max(0.0, self._clock() - t0)
        p_end = self._power_reader()
        latency_ms = latency_s * 1000.0
        if p_start is None or p_end is None:
            return result, latency_ms, None
        mean_power_w = (p_start + p_end) / 2.0
        energy_j = mean_power_w * latency_s
        return result, latency_ms, energy_j
