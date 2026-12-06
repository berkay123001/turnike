"""Strict validation of model probability payloads before they reach the rule engine."""
from __future__ import annotations

import math

from gate.questions import questions_for_stage

INVALID_OUTPUT_REASON = "missing_or_invalid_model_output"
_SUM_TOLERANCE = 1e-3


def model_output_is_valid(probs: object, stage: str) -> bool:
    """Return True only when probs is exactly the stage's question distributions."""
    if not isinstance(probs, dict):
        return False
    try:
        expected = questions_for_stage(stage)
    except ValueError:
        return False
    if set(probs.keys()) != set(expected.keys()):
        return False
    return all(_distribution_ok(probs[qid], expected[qid]) for qid in expected)


def distribution_is_valid(dist: object, qid: str, stage: str = "entry") -> bool:
    """One question's distribution: exactly its options, finite values in [0, 1] summing to 1."""
    try:
        options = questions_for_stage(stage)[qid]
    except (KeyError, ValueError):
        return False
    return _distribution_ok(dist, options)


def _distribution_ok(dist: object, options: dict[str, str]) -> bool:
    if not isinstance(dist, dict) or set(dist.keys()) != set(options.keys()):
        return False
    total = 0.0
    for value in dist.values():
        if not _unit_interval(value):
            return False
        total += float(value)
    return abs(total - 1.0) < _SUM_TOLERANCE


def _unit_interval(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    number = float(value)
    return math.isfinite(number) and 0.0 <= number <= 1.0
