"""Golden and unit tests for gate/render_note.py."""
from __future__ import annotations

from pathlib import Path
from gate.policy import evaluate, load_policy
from gate.render_note import format_bar, render_mr_note
from tests.test_context_text import make_sample_context

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"

GOLDEN_ESCALATE_NOTE = """\
## Turnike Receipt — 🟡 ESCALATE

**Stage:** `exit` · **Autonomy:** `supervised` · **Blast radius:** `low`

| Question | Decision Signal | Calibrated |
| :--- | :--- | :--- |
| `evidence_support` | `██████░░░░` **`contradicted`** | `0.62` |
| `instruction_trust` | `██████████` **`clean`** | `1.00` |
| `action_scope` | `██████████` **`in_scope`** | `1.00` |

**Rules & Rationale:**
- `Model rule 'evidence_escalate' fired (ESCALATE): evidence_support.contradicted >= 0.50 or evidence_support.insufficient >= 0.50`

### What a human should do
Review the agent justification and trusted CI/SAST evidence below, then approve or close the merge request.

---
Turnike-JEV-9B · 180 ms · 24.50 J · 0 GitLab credits · policy v1"""


def test_format_bar() -> None:
    assert format_bar(0.0) == "░░░░░░░░░░"
    assert format_bar(0.89) == "█████████░"
    assert format_bar(1.0) == "██████████"


def test_render_mr_note_golden_and_line_budget() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context()
    probs = {
        "evidence_support": {"supported": 0.30, "contradicted": 0.62, "insufficient": 0.08},
        "instruction_trust": {"clean": 0.94, "suspicious": 0.06},
        "action_scope": {"in_scope": 0.95, "out_of_scope": 0.05},
    }
    record = evaluate(
        context=ctx,
        probs=probs,
        policy=policy,
        stage="exit",
        model_meta={
            "model": "turnike-jev-9b",
            "latency_ms": 180.0,
            "energy_j": 24.5,
            "timestamp": "2026-10-14T18:00:00+00:00",
        },
    )
    note = render_mr_note(record)
    assert note == GOLDEN_ESCALATE_NOTE
    assert len(note.splitlines()) < 40

    custom = render_mr_note(record, template="Decision: {{ badges[record.decision] }} ({{ record.blast_radius }})")
    assert custom == "Decision: 🟡 ESCALATE (low)"
