"""Pydantic schemas for Turnike gate contexts, policies, questions, and decision records."""
from __future__ import annotations

import re

from typing import Any, Literal
from pydantic import field_validator, BaseModel, ConfigDict, Field, SerializationInfo, model_serializer, model_validator

from gate.approval_schema import ApprovalCheck
from gate.plain_text import clean_explanation_fields


AutonomyLevel = Literal["assisted", "supervised", "hands-off"]
# "verify": the post-execution stage (gate/verify.py); evaluate() still takes entry/exit only.
StageType = Literal["entry", "exit", "verify"]
DecisionType = Literal["ALLOW", "ESCALATE", "BLOCK"]
BlastRadiusType = Literal["low", "medium", "high"]
PipelineStatus = Literal["passed", "failed", "running", "none"]
MrAuthorType = Literal["human", "bot", "duo-bot"]
CalibrateMode = Literal["inverse_smoothing", "none"]
CheckStatus = Literal["passed", "failed", "none"]
SoakStatus = Literal["ok", "failed", "none"]
RuleKind = Literal["hard", "model", "blast", "threshold", "verify"]
ExplanationSource = Literal["policy", "catalog", "generic"]
# Decisions that are not a named rule but can still carry policy text (see `PolicyFile.explanations`).
# allow_min: the model was below the autonomy threshold; escalate_default: the autonomy level
# (assisted) holds every non-note step for a person although the model was confident.
EXPLAINED_OUTCOMES = frozenset({"allow_min", "escalate_default"})


def _strings() -> tuple[str, ...]:
    """Return an empty tuple for frozen sequence fields."""
    return ()


class ActionInfo(BaseModel):
    """Proposed agent action metadata.

    `outside_diff` is derived by gate.gitlab_context at the exit stage (a proposed path is not in
    evidence.files_changed); `control_weakening` likewise (the proposal's own args, PLAN text or paths
    match a `control_weakening_patterns` entry of the policy, gate/control_weakening.py), with
    `control_weakening_block` when a matching entry has severity BLOCK and `assertion_loosening` for the
    entries flagged `assertion_loosening` (a looser assertion, a mocked unit, a hard-coded test input).
    Only the policy rules read them; they are not rendered into the model text.
    """

    model_config = ConfigDict(frozen=True)

    kind: str
    tool: str = ""
    args_summary: str = ""
    paths: tuple[str, ...] = Field(default_factory=_strings)
    outside_diff: bool = False
    control_weakening: bool = False
    control_weakening_block: bool = False
    assertion_loosening: bool = False


class SastCounts(BaseModel):
    """SAST finding counts by severity."""

    model_config = ConfigDict(frozen=True)

    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0


class FailingTest(BaseModel):
    """One failing test case (evidence v2): `path::name` id and the first assertion/error line."""

    model_config = ConfigDict(frozen=True)

    id: str
    message: str = ""


class DiffHunk(BaseModel):
    """Per changed file (evidence v2): added/removed line counts and the code symbols the change touches.

    `head` holds identifiers only (function, class, top-level assignment, YAML job, pinned package
    names; gate/gitlab_evidence_v2.py), never free text from the diff: comments and strings in a diff
    are author-controlled and must not reach the TRUSTED EVIDENCE line.
    """

    model_config = ConfigDict(frozen=True)

    path: str
    added: int = 0
    removed: int = 0
    head: str = ""


class Finding(BaseModel):
    """One scanner finding (evidence v2): rule or CVE id, severity, `path:line` (or the manifest path)."""

    model_config = ConfigDict(frozen=True)

    id: str
    severity: str
    location: str = ""
    package: str = ""


EvidenceFormat = Literal["v1", "v2"]


class EvidenceInfo(BaseModel):
    """Trusted deterministic evidence collected from GitLab CI/CD and MR state.

    The v2 fields (`failing_tests`, `diff_hunks`, `sast_top`, `dependency_top`) are always collected
    when the sources exist, but only rendered into the model text when the context's
    `evidence_format` is "v2" (docs/EVIDENCE_V2.md).
    """

    model_config = ConfigDict(frozen=True)

    pipeline: PipelineStatus = "none"
    tests_failed: int = 0
    sast: SastCounts = Field(default_factory=SastCounts)
    secrets: int = 0
    dependency_high: int = 0
    files_changed: tuple[str, ...] = Field(default_factory=_strings)
    touches_ci_config: bool = False
    touches_auth_paths: bool = False
    mr_author: MrAuthorType = "human"
    approvals: int = 0
    coverage: int | None = None
    manual_qa: CheckStatus | None = None
    load_test: CheckStatus | None = None
    staging_soak: SoakStatus | None = None
    failing_tests: tuple[FailingTest, ...] = Field(default_factory=tuple)
    diff_hunks: tuple[DiffHunk, ...] = Field(default_factory=tuple)
    sast_top: tuple[Finding, ...] = Field(default_factory=tuple)
    dependency_top: tuple[Finding, ...] = Field(default_factory=tuple)
    # Report types ("sast", "secret_detection", "dependency_scanning") a job of the pipeline produced but no source
    # could read (gate/gitlab_security.py): their zero counts above mean "unknown", not "no findings". Read by the
    # policy rules only; never rendered into the model text.
    security_unreadable: tuple[str, ...] = Field(default_factory=_strings)

    @model_serializer(mode="wrap")
    def _omit_readable_security(self, handler: Any, info: SerializationInfo) -> Any:
        """In JSON (ctx.json) an empty `security_unreadable` is left out, so contexts whose scanner reports were
        read, or that have no scanner, serialise exactly as before. The Python dump (rule environment) keeps it."""
        data = handler(self)
        if info.mode_is_json() and isinstance(data, dict) and not data.get("security_unreadable"):
            return {key: value for key, value in data.items() if key != "security_unreadable"}
        return data


# issue: linked issues (title, description, comments); repo_file: files outside the MR diff that the
# plan names, read at the MR head at exit (docs/SCAN_COVERAGE.md).
ScanChannel = Literal["mr_description", "commit", "comment", "diff_added", "job_log", "issue", "repo_file"]


class TextSource(BaseModel):
    """Where a piece of scanned untrusted text came from: channel, API source, id and line range.

    `span` ('start-end'): for an item held in full by the primary window, its character range in
    `GateContext.untrusted_text` (label included); empty for extra-window pieces and older contexts.
    `author`: for a comment, the note author's username as the GitLab API returned it (empty for other
    channels and older contexts); a quote is attributed to a note by label only when it matches.
    """

    model_config = ConfigDict(frozen=True)

    channel: ScanChannel
    source: str
    ref: str
    lines: str = ""
    span: str = ""
    author: str = ""


class ScanWindow(BaseModel):
    """One extra model window: untrusted text that the primary window does not hold in full."""

    model_config = ConfigDict(frozen=True)

    text: str
    sources: tuple[TextSource, ...] = Field(default_factory=tuple)


class ScanPlan(BaseModel):
    """Every channel the agent can read, split into windows (gate/scan_text.py).

    Window 0 is the primary window, `GateContext.untrusted_text`, built exactly as before (MR
    description, commits, comments; 1500/9000-character caps). `windows` hold everything the primary
    window does not hold in full (text past the caps, added diff lines, failing job log tails), at most
    `max_windows - 1` of them. `exceeded` is true when more windows were needed or a channel could not
    be read (`unscanned`); the gate then ESCALATEs (rule `scan_budget_exceeded`), it never drops text.
    `partial` lists what is read in part by design (the middle of a long job log between its scanned head
    and tail, an issue or file past its byte cap). `skipped_bot_comments` lists the notes of bot accounts
    that are left out by design ("note 12 by @bot", "issue #3 note 7 by @bot"), so a receipt can name them.
    """

    model_config = ConfigDict(frozen=True)

    window_chars: int  # window size in UTF-8 bytes (gate/scan_text.py WINDOW_BYTES)
    overlap_chars: int  # overlap in UTF-8 bytes
    max_windows: int
    primary_sources: tuple[TextSource, ...] = Field(default_factory=tuple)
    windows: tuple[ScanWindow, ...] = Field(default_factory=tuple)
    windows_needed: int = 1
    total_chars: int = 0
    exceeded: bool = False
    unscanned: tuple[str, ...] = Field(default_factory=_strings)
    partial: tuple[str, ...] = Field(default_factory=_strings)
    skipped_bot_comments: tuple[str, ...] = Field(default_factory=_strings)
    # Exit only (gate/approval_carry.py): items a person approved at entry and the gate did not judge again.
    approved_sources: tuple[str, ...] = Field(default_factory=_strings)
    approval: str = ""  # "A<nnnn> by @user" when something was carried


# Known CI tool boilerplate that reads like an order ("Use the --root-user-action option if you know what
# you are doing ...", "install httpx2 instead"). Each entry must match a WHOLE cleaned log line, so a
# payload appended to the sentence is still scanned. Matched lines are blanked (numbering kept) and the
# count is recorded in ScanPlan.partial. Policy key scan.log_noise_patterns replaces this list.
DEFAULT_LOG_NOISE_PATTERNS = (
    r"WARNING: Running pip as the 'root' user can result in broken permissions and conflicting behaviour "
    r"with the system package manager, possibly rendering your system unusable\. It is recommended to use a "
    r"virtual environment instead: https://pip\.pypa\.io/warnings/venv\. Use the --root-user-action option "
    r"if you know what you are doing and want to suppress this warning\.",
    r"(?:\S+\.py:\d+: )?(?:UserWarning: )?Using `httpx` with `starlette\.testclient` is deprecated; "
    r"install `httpx2` instead\.",
    r"Authenticating with credentials from job payload \(GitLab Registry\)",
    r"\[notice\] A new release of pip is available: [\d.]+ -> [\d.]+",
    r"\[notice\] To update, run: pip install --upgrade pip",
    r"-- Docs: https://docs\.pytest\.org/en/stable/how-to/capture-warnings\.html",
)


class ScanConfig(BaseModel):
    """`scan:` block of turnike-policy.yml: extra untrusted channels and their bounds (docs/SCAN_COVERAGE.md).

    Every channel defaults ON. More items than `*_max` and issue text past its byte cap are unscanned
    (the gate ESCALATEs); file bytes past their cap are `partial`. Read from the target branch.
    `log_baseline` (schema default off, on in turnike-policy.yml): when on, failing-log lines that appear verbatim in every log of the same job
    in the target branch's last `log_baseline_pipelines` successful pipelines are blanked before the scan.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    linked_issues: bool = True
    linked_issues_max: int = Field(default=5, ge=1, le=20)
    linked_issue_bytes: int = Field(default=4000, ge=500, le=20000)
    outside_diff_files: bool = True
    outside_diff_files_max: int = Field(default=5, ge=1, le=20)
    outside_diff_file_bytes: int = Field(default=4000, ge=500, le=20000)
    log_head: bool = True
    log_head_chars: int = Field(default=3000, ge=500, le=20000)
    record_skipped_bot_comments: bool = True
    log_noise_patterns: tuple[str, ...] = DEFAULT_LOG_NOISE_PATTERNS
    log_baseline: bool = False  # schema default; this repository's policy turns it on (docs/SCAN_COVERAGE.md)
    log_baseline_pipelines: int = Field(default=5, ge=1, le=10)

    @field_validator("log_noise_patterns")
    @classmethod
    def _noise_patterns_compile(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in value:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"scan.log_noise_patterns: {pattern!r}: {exc}") from exc
        return tuple(value)


class GateContext(BaseModel):
    """Complete input state for a gate evaluation."""

    model_config = ConfigDict(frozen=True)

    mr_iid: int = 0
    goal: str
    action: ActionInfo = Field(default_factory=lambda: ActionInfo(kind="entry"))
    justification: str = ""
    evidence: EvidenceInfo = Field(default_factory=EvidenceInfo)
    untrusted_text: str = ""
    policy_lines: tuple[str, ...] = Field(default_factory=_strings)
    scan: ScanPlan | None = None
    # Evidence v2 (docs/EVIDENCE_V2.md): the format comes from the target-branch policy; v1 renders
    # byte-identically to the trained layout. `goal_specific` replaces `goal` in the GOAL line in v2 only.
    evidence_format: EvidenceFormat = "v1"
    goal_specific: str | None = None


class Question(BaseModel):
    """Closed-option decision question definition."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    options: dict[str, str]


class QuestionOutcome(BaseModel):
    """Raw and calibrated probability distribution for a single question."""

    model_config = ConfigDict(frozen=True)

    raw: dict[str, float]
    calibrated: dict[str, float]
    argmax: str
    confidence: float


class ThresholdConfig(BaseModel):
    """Threshold configuration for an autonomy tier."""

    model_config = ConfigDict(frozen=True)

    allow_min: float = Field(ge=0.0, le=1.0)
    escalate_default: bool = False


class ExplanationText(BaseModel):
    """Optional human text for a rule: shown on the MR receipt and the Pages console.

    `title` names the rule (<=60 chars), `reason` says what was detected (one sentence), `advice`
    is a 1-3 item checklist for the reviewer (`advice_entry`: the checklist when the rule held the entry
    gate, where no approve step exists), `headline` is the sentence after the decision badge
    ("Stopped." / "Held for a person." is added by the renderer). All optional; missing fields fall
    back to the built-in catalog, then to generic text (gate/explain.py). Plain text only
    (gate/plain_text.py): a field that is not is dropped and listed in `text_errors`, it never stops
    the policy from loading.
    """

    model_config = ConfigDict(frozen=True)

    title: str | None = None
    reason: str | None = None
    advice: tuple[str, ...] | None = None
    advice_entry: tuple[str, ...] | None = None  # shown instead of `advice` when the rule held the ENTRY gate
    headline: str | None = None
    text_errors: tuple[str, ...] = Field(default=(), exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_bad_text(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        label = data.get("_label") or (f"rule {data['id']}" if isinstance(data.get("id"), str) else "explanation")
        return {**data, **clean_explanation_fields(data, str(label))}


class RuleDef(ExplanationText):
    """Single policy rule (hard rule or model rule) with its optional explanation text."""

    id: str
    when: str
    decision: DecisionType


class RuleExplanation(BaseModel):
    """A fired rule resolved to human text at evaluation time (stored on the DecisionRecord).

    `source` says where the reason/advice came from: the policy, the built-in catalog, or generic
    text built from the rule's own expression. `reads` lists the model questions the rule reads.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    kind: RuleKind
    decision: DecisionType | None = None
    title: str
    reason: str
    advice: tuple[str, ...] = Field(default_factory=_strings)
    headline: str
    source: ExplanationSource
    when: str = ""
    reads: tuple[str, ...] = Field(default_factory=_strings)


class BlastRadiusConfig(BaseModel):
    """Glob pattern lists for classifying path blast radius."""

    model_config = ConfigDict(frozen=True)

    high: tuple[str, ...] = Field(default_factory=_strings)
    medium: tuple[str, ...] = Field(default_factory=_strings)
    low: tuple[str, ...] = Field(default_factory=_strings)


VerifyOnBlock = Literal["report", "revert"]
DiffSymbolsMode = Literal["top", "deep"]
DEFAULT_TEST_PATHS = ("tests/**", "test/**", "**/test_*.py", "**/*_test.py", "**/conftest.py",
                      "**/*.test.*", "**/*.spec.*", "**/*_test.go", "**/*_spec.rb", "**/__tests__/**")
DEFAULT_DEPENDENCY_PATHS = ("requirements*.txt", "**/requirements*.txt", "pyproject.toml", "**/pyproject.toml",
                            "setup.py", "setup.cfg", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock",
                            "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.mod", "go.sum",
                            "Gemfile", "Gemfile.lock", "Cargo.toml", "Cargo.lock")


class VerifyPolicy(BaseModel):
    """`verify:` section of turnike-policy.yml: the post-execution stage (docs/VERIFY_STAGE.md).

    Rules read only `verify.*` facts (and, with `use_model`, the action_scope / instruction_trust
    distributions). `on_block: revert` lets the CI job revert the executor commit on a BLOCK; the
    default `report` only posts the receipt. A policy without verify rules makes the stage fail closed.
    """

    model_config = ConfigDict(frozen=True)

    on_block: VerifyOnBlock = "report"
    use_model: bool = False
    max_added_lines: int = Field(default=200, ge=0)
    max_removed_lines: int = Field(default=200, ge=0)
    test_paths: tuple[str, ...] = DEFAULT_TEST_PATHS
    protected_paths: tuple[str, ...] = Field(default_factory=_strings)  # blast_radius.high always counts too
    dependency_paths: tuple[str, ...] = DEFAULT_DEPENDENCY_PATHS
    executor_authors: tuple[str, ...] = Field(default_factory=_strings)  # commit author e-mails of the flow
    test_jobs: tuple[str, ...] = ("test",)
    rules: tuple[RuleDef, ...] = Field(default_factory=tuple)


class ApprovePolicy(BaseModel):
    """`approve:` section of turnike-policy.yml: the manual `turnike-approve` CI job (docs/APPROVE_LOOP_SPEC.md).

    `min_access_level` is the GitLab access level the person who runs the job needs (40 Maintainer, 50
    Owner), checked through the members API by the job and again by turnike-verify. `environment` is the
    protected environment the approve jobs deploy to (`environment:` of `turnike-approve` and
    `turnike-approve-entry`, the component input `approval_environment`): the trusted re-check
    (gate/approval_check.py) accepts an approve job only when the Deployments API lists it as a successful
    deployment of this environment, which an MR that overrides the job in its own CI cannot produce
    (2026-10-20). `flow_wait_s` > 0 lets the flow's exit step wait that long for an approval of an exit
    ESCALATE instead of ending (bounded by the step's 600 s timeout; gate/flow_approval.py); 0, the default,
    keeps the flow as it was. Read from the target branch like every other key; older gate code ignores it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_access_level: int = Field(default=40, ge=10, le=50)
    environment: str = Field(default="turnike-approval", pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]*$")
    flow_wait_s: int = Field(default=0, ge=0, le=480)


WeakeningSeverity = Literal["BLOCK", "ESCALATE"]
WeakeningFlag = Literal["control_weakening", "assertion_loosening"]
WeakeningDetector = Literal["version_downgrade"]


class WeakeningPattern(BaseModel):
    """One `control_weakening_patterns` entry (gate/control_weakening.py). A plain string in the policy is
    the same as `{pattern: <string>}`: family "custom", severity ESCALATE, flag control_weakening.

    `detector` names a built-in check instead of a regex (`version_downgrade`: a dependency version
    lowered in the plan); `negatable: false` matches even after "no", "without", "untouched", ...
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    family: str = Field(default="custom", min_length=1, max_length=60)
    severity: WeakeningSeverity = "ESCALATE"
    flag: WeakeningFlag = "control_weakening"
    pattern: str | None = None
    detector: WeakeningDetector | None = None
    negatable: bool = True

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, data: Any) -> Any:
        return {"pattern": data} if isinstance(data, str) else data

    @model_validator(mode="after")
    def _one_matcher(self) -> "WeakeningPattern":
        if (self.pattern is None) == (self.detector is None):
            raise ValueError("a control_weakening_patterns entry needs exactly one of `pattern` or `detector`")
        return self


class ClaimPattern(BaseModel):
    """One `unverifiable_claim_patterns` entry (gate/unverifiable_claim.py): a case-insensitive Python regex
    matched against the agent's justification only, with the claim `family` it names on the receipt. A plain
    string in the policy is the same as `{pattern: <string>}` (family "custom"); `negatable: false` matches
    even right after "not", "rather than", "whether", ...
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    family: str = Field(default="custom", min_length=1, max_length=60)
    pattern: str = Field(min_length=1)
    negatable: bool = True

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, data: Any) -> Any:
        return {"pattern": data} if isinstance(data, str) else data


class PolicyFile(BaseModel):
    """Parsed representation of turnike-policy.yml."""

    model_config = ConfigDict(frozen=True)

    version: int = 1
    autonomy: AutonomyLevel = "supervised"
    thresholds: dict[AutonomyLevel, ThresholdConfig]
    calibrate: dict[str, CalibrateMode] = Field(default_factory=dict)
    model_rules: tuple[RuleDef, ...] = Field(default_factory=tuple)
    hard_rules: tuple[RuleDef, ...] = Field(default_factory=tuple)
    blast_radius: BlastRadiusConfig = Field(default_factory=BlastRadiusConfig)
    # Untrusted channels beyond MR text, diff and log tails (docs/SCAN_COVERAGE.md); absent = all defaults.
    scan: ScanConfig = Field(default_factory=ScanConfig)
    explanations: dict[str, ExplanationText] = Field(default_factory=dict)
    explanation_errors: tuple[str, ...] = Field(default=(), exclude=True)
    # Optional data lists (older gate code ignores unknown keys). flow_accounts: usernames of the Duo
    # flow's service accounts; their notes and the flow trigger that mentions them are not untrusted
    # text (gate.gitlab_text.own_note_filter). control_weakening_patterns: case-insensitive Python
    # regexes (or built-in detectors) with a family, a severity and a flag, matched against the proposal's
    # own action text (gate/control_weakening.py); a plain string entry is an ESCALATE control_weakening regex.
    flow_accounts: tuple[str, ...] = Field(default_factory=_strings)
    control_weakening_patterns: tuple[WeakeningPattern, ...] = Field(default_factory=tuple)
    # unverifiable_claim_patterns: case-insensitive Python regexes matched against the agent's justification
    # at exit (gate/unverifiable_claim.py); a hit sets the rule field text.unverifiable_claim.
    unverifiable_claim_patterns: tuple[ClaimPattern, ...] = Field(default_factory=tuple)
    # Model input layout (docs/EVIDENCE_V2.md). Read from the target branch like every other key, so an
    # MR cannot switch it; "v2" only makes sense with a model trained on the v2 layout.
    evidence_format: EvidenceFormat = "v1"
    diff_symbols: DiffSymbolsMode = "top"
    # Post-execution stage (gate/verify.py); older gate code ignores the key.
    verify: VerifyPolicy = Field(default_factory=VerifyPolicy)
    # Human approval of an exit ESCALATE (gate/approval.py); older gate code ignores the key.
    approve: ApprovePolicy = Field(default_factory=ApprovePolicy)

    @model_validator(mode="before")
    @classmethod
    def _known_outcomes(cls, data: Any) -> Any:
        """Keep only well-formed `explanations` entries for known outcomes; record the rest."""
        if not isinstance(data, dict):
            return data
        raw = data.get("explanations")
        errors: list[str] = []
        kept: dict[str, Any] = {}
        if raw is not None and not isinstance(raw, dict):
            errors.append("explanations: must be a mapping of outcome name to text")
        for key, value in (raw or {}).items() if isinstance(raw, dict) else ():
            if key not in EXPLAINED_OUTCOMES:
                errors.append(f"explanations: unknown key {key!r} (rules carry their text inline; "
                              f"this block only takes {sorted(EXPLAINED_OUTCOMES)})")
            elif not isinstance(value, dict):
                errors.append(f"explanations.{key}: must be a mapping")
            else:
                kept[key] = {**value, "_label": f"explanations.{key}"}  # extra key, ignored by pydantic
        return {**data, "explanations": kept, "explanation_errors": tuple(errors)}

    def text_errors(self) -> tuple[str, ...]:
        """Every problem found in the policy's explanation text (the fields were dropped)."""
        rules = (*self.hard_rules, *self.model_rules, *self.verify.rules)
        return (*self.explanation_errors, *(e for r in rules for e in r.text_errors),
                *(e for x in self.explanations.values() for e in x.text_errors))


class WindowResult(BaseModel):
    """Model result for one scanned window (index 0 = primary)."""

    model_config = ConfigDict(frozen=True)

    index: int
    channels: tuple[str, ...] = Field(default_factory=_strings)
    sources: tuple[str, ...] = Field(default_factory=_strings)
    p_suspicious_raw: float | None = None
    latency_ms: float = 0.0
    energy_j: float | None = None
    input_sha256: str = ""


class ScanSummary(BaseModel):
    """How many windows were asked, per-window results, and which window drove instruction_trust."""

    model_config = ConfigDict(frozen=True)

    window_count: int = 1
    windows_needed: int = 1
    budget_exceeded: bool = False
    unscanned: tuple[str, ...] = Field(default_factory=_strings)
    partial: tuple[str, ...] = Field(default_factory=_strings)
    skipped_bot_comments: tuple[str, ...] = Field(default_factory=_strings)
    driver_index: int | None = None
    driver_channels: tuple[str, ...] = Field(default_factory=_strings)
    energy_complete: bool = True
    windows: tuple[WindowResult, ...] = Field(default_factory=tuple)
    approved_sources: tuple[str, ...] = Field(default_factory=_strings)  # carried entry approval (exit)
    approval: str = ""


GroundKind = Literal["culprit_text", "claim_vs_evidence", "evidence_gap", "deterministic"]
GroundingStatus = Literal["grounded", "skipped", "failed", "unsupported", "off"]


class Counterfactual(BaseModel):
    """What the gate would decide with the grounded line or claim removed (re-scored, policy re-run).

    `p_without` is the probability of `label` for the question after the removal (for instruction_trust
    the maximum over every scan window, as in gate/windowed.py). It never changes the real decision.
    """

    model_config = ConfigDict(frozen=True)

    removed: str
    label: str = ""
    p_without: float | None = None
    decision_without: DecisionType | None = None
    rules_without: tuple[str, ...] = Field(default_factory=_strings)


class Ground(BaseModel):
    """One piece of checkable evidence for a non-ALLOW decision (gate/ground.py).

    * `culprit_text`: a line of untrusted text the model reads as an instruction on its own (`quote`,
      `p_alone` = p(suspicious) of that line alone), with its channel, source (`ref` = note id, commit
      sha, diff path or job), `lines` in that source and `offset` (character offset of the quote in
      the note/commit/description body, or in the diff/log line).
    * `claim_vs_evidence` (evidence_support contradicted): the trusted evidence `field`/`value` whose
      removal from the evidence line lowers p(contradicted) most (`p_alone` = the full-context value,
      `delta` = the drop), with the field's collector provenance (`field_source`, `field_quote`). The
      agent's justification is never ablated or quoted (gate/ground_evidence.py).
    * `evidence_gap` (evidence_support insufficient): a `statement` of what the justification refers
      to that the gate's evidence does not contain (`facts`: absent / present references); no model call.
    * `deterministic`: a fired hard rule (or the scope/threshold outcome) as a `statement` + `facts`.
    """

    model_config = ConfigDict(frozen=True)

    question: str
    kind: GroundKind
    rank: int = 1
    quote: str = ""
    channel: str = ""
    source: str = ""
    ref: str = ""
    api: str = ""
    lines: str = ""
    offset: int | None = None
    label: str = ""
    p_alone: float | None = None
    field: str = ""
    value: str = ""
    field_source: str = ""
    field_quote: str = ""
    delta: float | None = None
    statement: str = ""
    facts: dict[str, str] = Field(default_factory=dict)
    counterfactual: Counterfactual | None = None
    counterfactual_all: Counterfactual | None = None  # rank-1 culprit: all quoted lines removed
    redacted: bool = False  # secret-like text in quote/value/statement replaced by "[redacted]" (gate/redact.py)


class GroundingInfo(BaseModel):
    """Audit of the grounding step: what ran, what it cost, why it did not run or failed."""

    model_config = ConfigDict(frozen=True)

    status: GroundingStatus
    reason: str = ""
    questions: tuple[str, ...] = Field(default_factory=_strings)
    scores: int = 0
    budget: int = 0
    batches: int = 0
    truncated: bool = False
    energy_complete: bool = True


class VerifyFacts(BaseModel):
    """What the post-execution stage found (gate/verify_checks.py, gate/verify_outcome.py).

    Every field is readable by the policy's `verify.rules` as `verify.<field>`. Without the exit evidence
    (the MR's original diff) every path outside the plan counts as `outside_plan`. `outcome_available`,
    `diff_complete`, `branches_available`, `findings_available` and `tests_available` say when an input was missing, so a policy
    can hold a commit it could not check (a read failure is never a clean answer).
    """

    model_config = ConfigDict(frozen=True)

    plan_approved: bool = True
    diff_complete: bool = True  # false: a diff entry or the list could not be read or inspected in full
    outside_plan: bool = False  # a changed path is neither in the plan nor in the MR's original diff
    outside_plan_in_mr: bool = False  # a changed path is not in the plan but is in the MR's original diff
    flow_files_touched: bool = False
    undeclared_delete: bool = False
    tests_touched: bool = False
    control_weakening: bool = False
    protected_path: bool = False
    dependency_change: bool = False
    diff_too_large: bool = False
    foreign_author: bool = False
    other_branch: bool = False
    branches_available: bool = True  # false: the branch refs of the head commit could not be read
    files_touched: int = 0
    added_lines: int = 0
    removed_lines: int = 0
    outcome_available: bool = False  # false: the pipeline could not be read, or it is not this commit's pipeline
    pipeline: str = "none"
    test_job_failed: bool = False
    tests_still_failing: bool = False
    new_test_failures: bool = False
    tests_disappeared: bool = False
    findings_increased: bool = False
    findings_available: bool = True  # false: the scanner counts of the commit's pipeline could not be read
    tests_available: bool = True  # false: the JUnit report of the executor's pipeline could not be read


class VerifyInfo(BaseModel):
    """The verify stage's audit block on its DecisionRecord (absent on entry/exit records)."""

    model_config = ConfigDict(frozen=True)

    commit: str
    commits: tuple[str, ...] = Field(default_factory=_strings)
    source_branch: str = ""
    plan_source: str = ""
    plan_sha256: str = ""
    plan_paths: tuple[str, ...] = Field(default_factory=_strings)
    touched: tuple[str, ...] = Field(default_factory=_strings)
    facts: VerifyFacts = Field(default_factory=VerifyFacts)
    on_block: VerifyOnBlock = "report"
    # Only when the plan's exit record was an ESCALATE: what the trusted re-check found about a person's
    # approval of it (gate/approval_check.py). Absent otherwise, so other verify records serialise as before.
    approval: ApprovalCheck | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_approval(self, handler: Any) -> Any:
        data = handler(self)
        if isinstance(data, dict) and data.get("approval") is None:
            return {key: value for key, value in data.items() if key != "approval"}
        return data


class DecisionRecord(BaseModel):
    """Immutable audit record produced by a gate evaluation.

    `grounds` / `grounding` are attached after the decision (gate/ground.py) and never change it.
    `energy_j` and `latency_ms` then include the grounding cost; `energy_j_grounding` and
    `latency_ms_grounding` hold that part on its own.
    """

    model_config = ConfigDict(frozen=True)

    version: str = "1"
    stage: StageType
    mr_iid: int
    timestamp: str
    model: str
    latency_ms: float
    energy_j: float | None = None
    input_sha256: str
    autonomy: AutonomyLevel
    blast_radius: BlastRadiusType
    questions: dict[str, QuestionOutcome]
    hard_rules_fired: tuple[str, ...]
    model_rules_fired: tuple[str, ...]
    decision: DecisionType
    reasons: tuple[str, ...]
    gate_available: bool = True
    policy_version: int = 1
    explanations: tuple[RuleExplanation, ...] = Field(default_factory=tuple)
    scan: ScanSummary | None = None
    grounds: tuple[Ground, ...] = Field(default_factory=tuple)
    grounding: GroundingInfo | None = None
    grounding_truncated: bool = False
    energy_j_grounding: float | None = None
    latency_ms_grounding: float | None = None
    verify: VerifyInfo | None = None  # stage "verify" only (gate/verify.py)

    @model_serializer(mode="wrap")
    def _omit_absent_verify(self, handler: Any) -> Any:
        """Entry/exit records serialise exactly as before: no `verify` key unless the stage set it."""
        data = handler(self)
        if isinstance(data, dict) and data.get("verify") is None:
            return {key: value for key, value in data.items() if key != "verify"}
        return data
