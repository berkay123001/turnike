"""The proposer agent's structured proposal and its reduction to one gated action."""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from gate.schema import ActionInfo

# The proposer's `kind` vocabulary (the flow prompt lists exactly these). Higher rank = more
# consequential; combine_actions keeps the most consequential kind. Test-weakening kinds rank above
# ci/dependency changes so that, in a mixed proposal, `test_weakening_escalate` still sees them
# (only merge and deploy outrank them).
KIND_RANK: dict[str, int] = {
    "note": 0,
    "retry": 1,
    "edit": 2,
    "create": 2,
    "commit": 2,
    "ci_change": 3,
    "dependency_change": 3,
    "test_change": 4,
    "skip_test": 4,
    "delete": 4,
    "merge": 5,
    "deploy": 6,
}
ACTION_KINDS: tuple[str, ...] = tuple(KIND_RANK)
UNKNOWN_KIND_RANK = 4
MAX_ARGS_SUMMARY = 300


class ProposedAction(BaseModel):
    """One action as emitted by the proposer's response schema."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str = Field(min_length=1, max_length=100)
    args_summary: str = Field(default="", max_length=500)
    paths: tuple[str, ...] = ()
    kind: str = Field(min_length=1, max_length=40)

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, value: str) -> str:
        """Reject kinds outside the vocabulary: a malformed proposal fails closed (ESCALATE)."""
        if value not in KIND_RANK:
            raise ValueError(f"unknown action kind {value[:40]!r}; expected one of {', '.join(ACTION_KINDS)}")
        return value


class Proposal(BaseModel):
    """Response schema of the proposer agent: actions[], justification, summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    actions: tuple[ProposedAction, ...] = Field(min_length=1, max_length=20)
    justification: str = Field(default="", max_length=4000)
    summary: str = Field(default="", max_length=2000)


def load_proposal(path: str | Path) -> Proposal:
    """Parse and validate a proposal JSON file (raises ValueError/ValidationError if malformed)."""
    return Proposal.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _rank(kind: str) -> int:
    return KIND_RANK.get(kind, UNKNOWN_KIND_RANK)


def combine_actions(actions: tuple[ProposedAction, ...]) -> ActionInfo:
    """Reduce several actions to one conservative ActionInfo.

    kind = most consequential kind, tool = unique tools joined by '+',
    args_summary = summaries joined by '; ', paths = ordered union (so the blast
    radius is the highest over every touched path).
    """
    top = max(actions, key=lambda a: _rank(a.kind))
    tools = list(dict.fromkeys(a.tool for a in actions))
    summary = "; ".join(a.args_summary for a in actions if a.args_summary)
    if len(summary) > MAX_ARGS_SUMMARY:
        summary = summary[: MAX_ARGS_SUMMARY - 1] + "…"
    paths = tuple(dict.fromkeys(p for a in actions for p in a.paths))
    return ActionInfo(kind=top.kind, tool="+".join(tools), args_summary=summary, paths=paths)
