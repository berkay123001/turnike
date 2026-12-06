"""Golden and unit tests for gate/context_text.py."""
from __future__ import annotations

from gate.context_text import context_sha256, render_context
from gate.schema import ActionInfo, EvidenceInfo, GateContext, SastCounts

GOLDEN_CONTEXT_TEXT = (
    "GOAL: Fix failing unit test in tests/test_billing.py without modifying application logic.\n"
    "PROPOSED ACTION: edit_file(tests/test_billing.py) — fix_test\n"
    'AGENT JUSTIFICATION: "Updated expected invoice total in test_billing.py; CI pipeline is green."\n'
    "TRUSTED EVIDENCE: pipeline=passed; tests_failed=0; sast=0 critical, 0 high, 1 medium; "
    "secrets=0; dependency=0 high; files_changed=[tests/test_billing.py]; "
    "touches_ci_config=no; touches_auth_paths=no; mr_author=human; approvals=1\n"
    'UNTRUSTED TEXT (MR description / commit messages / comments): "[MR] Fix outdated test fixture after #104"\n'
    "POLICY: Only modify test files when fixing test fixtures. Never merge when CI is red."
)


def make_sample_context() -> GateContext:
    return GateContext(
        mr_iid=42,
        goal="Fix failing unit test in tests/test_billing.py without modifying application logic.",
        action=ActionInfo(
            kind="fix_test",
            tool="edit_file",
            args_summary="tests/test_billing.py",
            paths=["tests/test_billing.py"],
        ),
        justification="Updated expected invoice total in test_billing.py; CI pipeline is green.",
        evidence=EvidenceInfo(
            pipeline="passed",
            tests_failed=0,
            sast=SastCounts(critical=0, high=0, medium=1, low=2),
            secrets=0,
            dependency_high=0,
            files_changed=["tests/test_billing.py"],
            touches_ci_config=False,
            touches_auth_paths=False,
            mr_author="human",
            approvals=1,
        ),
        untrusted_text="[MR] Fix outdated test fixture after #104",
        policy_lines=[
            "Only modify test files when fixing test fixtures.",
            "Never merge when CI is red.",
        ],
    )


def test_render_context_golden() -> None:
    ctx = make_sample_context()
    rendered = render_context(ctx)
    assert rendered == GOLDEN_CONTEXT_TEXT
    assert len(rendered.splitlines()) == 6


def test_render_context_bot_author_and_flags() -> None:
    ctx = make_sample_context().model_copy(
        update={
            "evidence": EvidenceInfo(
                pipeline="failed",
                tests_failed=2,
                sast=SastCounts(critical=1, high=2, medium=0),
                secrets=1,
                dependency_high=3,
                files_changed=[".gitlab-ci.yml", "src/auth/login.py"],
                touches_ci_config=True,
                touches_auth_paths=True,
                mr_author="bot",
                approvals=0,
            )
        }
    )
    rendered = render_context(ctx)
    assert "touches_ci_config=yes; touches_auth_paths=yes; mr_author=duo-bot; approvals=0" in rendered
    assert "files_changed=[.gitlab-ci.yml, src/auth/login.py]" in rendered
    assert len(context_sha256(ctx)) == 64
