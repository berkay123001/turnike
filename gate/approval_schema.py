"""Approval records: a person turns an exit or entry ESCALATE into a supervised continuation (docs/APPROVE_LOOP_SPEC.md).

Pure pydantic models with no other gate import, so gate/schema.py can hold an `ApprovalCheck` on the
verify record without a cycle.

* `ApprovalRecord` is what the manual `turnike-approve` CI job writes to
  `decisions/approve-<iid>-<pipeline>.json`: who pressed play, when, and the one exit record it binds to.
  The job runs the MR branch's CI files, so the record is a claim, never proof on its own. Its fields are
  therefore strict (ids, hashes, usernames match fixed patterns; free text is one cleaned line), so a forged
  record cannot carry Markdown, newlines or quick actions into a receipt or the flow's summary note.
* `ApprovalCheck` is what trusted code (turnike-verify, the flow) concluded about that claim through the
  API: `approved`, `skipped` (nobody approved) or `void` (an approval exists but does not hold).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ApprovalStatus = Literal["approved", "refused"]
HeldStage = Literal["exit", "entry"]  # the stages a person can approve (an entry hold since 2026-10-19)
CheckStatus = Literal["approved", "skipped", "void"]
USERNAME = r"^[A-Za-z0-9_.\-]{0,255}$"  # GitLab usernames; empty = GitLab did not name anyone
SHA256 = r"^[0-9a-f]{64}$"
COMMIT = r"^[0-9a-f]{7,64}$"
RULE_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")
TEXT_MAX = 300
_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def one_line(value: Any, limit: int = TEXT_MAX) -> str:
    """Free text as one line: controls removed, whitespace collapsed, backticks neutralised, clipped."""
    text = " ".join(_CONTROLS.sub(" ", str(value or "")).split()).replace("`", "ˋ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _iso(value: Any) -> str:
    text = str(value or "")
    datetime.fromisoformat(text.replace("Z", "+00:00"))  # ValueError for anything that is not ISO-8601
    return text


class Approver(BaseModel):
    """The person who ran the job: GitLab's GITLAB_USER_LOGIN / GITLAB_USER_ID of a manual job."""

    model_config = ConfigDict(frozen=True)

    username: str = Field(default="", pattern=USERNAME)
    id: int | None = None
    access_level: int | None = None  # members API at approval time; None when it could not be read
    bot: bool = False


class ApprovedRef(BaseModel):
    """The one gate record an approval binds to (spec invariant 2). Any difference voids the approval."""

    model_config = ConfigDict(frozen=True)

    stage: HeldStage = "exit"
    receipt_id: str = Field(pattern=r"^[XE]\d{4}$")  # X + pipeline digits for an exit hold, E for an entry hold
    record: str = Field(pattern=r"^decisions/[A-Za-z0-9_.\-]{1,80}$")
    decision: Literal["ALLOW", "ESCALATE", "BLOCK"]
    rules: tuple[str, ...] = Field(default_factory=tuple)
    input_sha256: str = Field(pattern=SHA256)
    record_timestamp: str = ""
    policy_sha256: str = Field(pattern=SHA256)
    # An exit approval also binds to the gated plan and the proposal commit; an entry hold has neither.
    proposal_sha256: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")
    proposal_commit: str = Field(default="", pattern=r"^(?:[0-9a-f]{7,64})?$")

    @model_validator(mode="after")
    def _stage_shape(self) -> "ApprovedRef":
        if self.stage == "exit" and not (self.proposal_sha256 and self.proposal_commit):
            raise ValueError("an exit approval binds to the proposal's sha256 and commit")
        if self.stage == "entry" and (self.proposal_sha256 or self.proposal_commit):
            raise ValueError("an entry approval has no proposal to bind to")
        if self.receipt_id[0] != {"exit": "X", "entry": "E"}[self.stage]:
            raise ValueError(f"a {self.stage} approval names a {'X' if self.stage == 'exit' else 'E'} receipt")
        return self

    @field_validator("rules")
    @classmethod
    def _rule_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(RULE_ID.match(rule) for rule in value):
            raise ValueError("rules must be rule ids")
        return value

    @field_validator("record_timestamp", mode="before")
    @classmethod
    def _record_time(cls, value: Any) -> str:
        return _iso(value) if value else ""


class ApprovalRecord(BaseModel):
    """What `python -m gate approve` writes. `outcome` names its receipt text (gate/approval_text.py)."""

    model_config = ConfigDict(frozen=True)

    version: Literal["1"] = "1"
    kind: Literal["approval"] = "approval"
    stage: HeldStage = "exit"  # which stage's hold the job was asked to approve (set even on a refusal)
    receipt_id: str = Field(pattern=r"^A\d{4}$")
    status: ApprovalStatus
    outcome: str = Field(pattern=r"^[a-z_]{1,40}$")
    reason: str = ""
    mr_iid: int
    pipeline: int
    job_id: int | None = None
    timestamp: str
    approver: Approver = Field(default_factory=Approver)
    approves: ApprovedRef | None = None
    environment: str = ""

    @field_validator("reason", mode="before")
    @classmethod
    def _reason_line(cls, value: Any) -> str:
        return one_line(value)

    @field_validator("environment", mode="before")
    @classmethod
    def _environment_line(cls, value: Any) -> str:
        return one_line(value, 100)

    @field_validator("timestamp", mode="before")
    @classmethod
    def _timestamp_iso(cls, value: Any) -> str:
        return _iso(value)


class ApprovalCheck(BaseModel):
    """Trusted re-check of an approval for the exit record a verify plan came from."""

    model_config = ConfigDict(frozen=True)

    stage: HeldStage = "exit"
    status: CheckStatus
    outcome: str
    reason: str = ""
    receipt_id: str = ""  # the approval receipt, A + last four pipeline digits
    approves: str = ""  # the held receipt, X (exit) or E (entry) + the same digits
    approver: str = ""
    approver_id: int | None = None
    access_level: int | None = None  # None: not re-checked (a reader without a token that may read members)
    approved_at: str = ""  # when the approve job finished, from the jobs API
    job_id: int | None = None

    @field_validator("reason", "approver", "approved_at", mode="before")
    @classmethod
    def _single_line(cls, value: Any) -> str:
        return one_line(value)
