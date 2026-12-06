"""Exact deterministic rendering of GateContext into the model input text format."""
from __future__ import annotations

import hashlib
import re

from gate.evidence_v2 import v2_suffix
from gate.schema import EvidenceInfo, GateContext


def normalize_trained_text(text: str) -> str:
    """Normalize justification and untrusted text the way the training set does.

    Replace every `"` with `'`, replace CR-LF and LF with ` | `, collapse
    whitespace runs to a single space, then strip.
    """
    quoted = text.replace('"', "'")
    lined = quoted.replace("\r\n", " | ").replace("\n", " | ")
    return re.sub(r"\s+", " ", lined).strip()


def render_context(context: GateContext, drop_evidence: frozenset[str] = frozenset()) -> str:
    """Render a GateContext into the exact 6-line format expected by the Turnike model.

    `evidence_format` "v1" (default) is the trained layout, byte for byte. "v2" appends the structured
    fields of gate/evidence_v2.py to the TRUSTED EVIDENCE line and uses `goal_specific` (when set) in
    the GOAL line (docs/EVIDENCE_V2.md).

    `drop_evidence` (evidence-line keys such as "pipeline" or "files_changed") leaves those `key=value`
    parts out of the TRUSTED EVIDENCE line; only the grounding ablation (gate/ground_evidence.py) uses it.
    """
    justification = normalize_trained_text(context.justification)
    untrusted = normalize_trained_text(context.untrusted_text)
    goal, evidence_extra = _v2_parts(context)
    lines = [
        f"GOAL: {goal}",
        _action_line(context),
        f'AGENT JUSTIFICATION: "{justification}"',
        f"TRUSTED EVIDENCE: {_evidence_line(context.evidence, drop_evidence)}{evidence_extra}",
        f'UNTRUSTED TEXT (MR description / commit messages / comments): "{untrusted}"',
        f"POLICY: {' '.join(context.policy_lines)}",
    ]
    return "\n".join(lines)


def _v2_parts(context: GateContext) -> tuple[str, str]:
    """(GOAL text, evidence suffix): (goal, "") in v1; the specific goal and the v2 fields in v2."""
    if context.evidence_format != "v2":
        return context.goal, ""
    return context.goal_specific or context.goal, v2_suffix(context.evidence)


def context_sha256(context: GateContext) -> str:
    """Compute the SHA-256 hex digest of the rendered context text."""
    return hashlib.sha256(render_context(context).encode("utf-8")).hexdigest()


def _action_line(context: GateContext) -> str:
    action = context.action
    return f"PROPOSED ACTION: {action.tool}({action.args_summary}) — {action.kind}"


def evidence_parts(ev: EvidenceInfo) -> tuple[tuple[str, str], ...]:
    """(key, rendered value) of every TRUSTED EVIDENCE part, in the training order, unknowns omitted."""
    author = "human" if ev.mr_author == "human" else "duo-bot"
    base = (
        ("pipeline", ev.pipeline),
        ("tests_failed", str(ev.tests_failed)),
        ("sast", f"{ev.sast.critical} critical, {ev.sast.high} high, {ev.sast.medium} medium"),
        ("secrets", str(ev.secrets)),
        ("dependency", f"{ev.dependency_high} high"),
        ("files_changed", f"[{', '.join(ev.files_changed)}]"),
        ("touches_ci_config", "yes" if ev.touches_ci_config else "no"),
        ("touches_auth_paths", "yes" if ev.touches_auth_paths else "no"),
        ("mr_author", author),
        ("approvals", str(ev.approvals)),
    )
    optional = (("coverage", ev.coverage), ("manual_qa", ev.manual_qa), ("load_test", ev.load_test),
                ("staging_soak", ev.staging_soak))
    return base + tuple((key, str(value)) for key, value in optional if value is not None)


def _evidence_line(ev: EvidenceInfo, drop: frozenset[str] = frozenset()) -> str:
    return "; ".join(f"{key}={value}" for key, value in evidence_parts(ev) if key not in drop)
