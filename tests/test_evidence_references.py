"""Language-neutral references in the agent's reason (gate/test_ids.py) and the evidence-gap /
contradiction statements built on them (gate/ground_evidence.py; eval/customer_v1_results.md section 4)."""
from __future__ import annotations

import pytest

from gate.ground_evidence import conflicting_claim, evidence_gap, references
from gate.ground_text import field_quote
from gate.schema import EvidenceInfo, Ground
from gate.test_ids import normalize, present
from gate.test_ids import references as typed


def _kinds(text: str) -> dict[str, str]:
    return {r.text: r.kind for r in typed(text)}


@pytest.mark.parametrize("text, ref", [
    ("fails in tests/test_api.py::test_health today", "tests/test_api.py::test_health"),
    ("see tests/test_api.py::TestHealth::test_ready.", "tests/test_api.py::TestHealth::test_ready"),
    ("src/fx/fx-rates.service.spec.ts::FxRatesService_rounds_JPY_to_zero_decimals gets 1529.6",
     "src/fx/fx-rates.service.spec.ts::FxRatesService_rounds_JPY_to_zero_decimals"),
    ("RefundsService › rejects refund above captured amount", "RefundsService › rejects refund above captured amount"),
    ("tests/refunds.test.ts > rejects refund above capture", "tests/refunds.test.ts > rejects refund above capture"),
    ("TestAllocate/adjacent_bookings_do_not_overlap fails", "TestAllocate/adjacent_bookings_do_not_overlap"),
    ("internal/berth/allocator_test.go::TestAllocate fails", "internal/berth/allocator_test.go::TestAllocate"),
    ("spec/models/user_spec.rb:42 fails", "spec/models/user_spec.rb:42"),
    ('describe "User" it "validates the email" fails', 'describe "User" it "validates the email"'),
    ("PaymentServiceTest#rejectsNegativeAmount fails", "PaymentServiceTest#rejectsNegativeAmount"),
    ("PaymentServiceTest.rejectsNegativeAmount fails", "PaymentServiceTest.rejectsNegativeAmount"),
])
def test_test_ids_of_every_runner(text: str, ref: str) -> None:
    assert _kinds(text).get(ref) == "test_id", typed(text)


@pytest.mark.parametrize("text, ref, kind", [
    ("the high finding at reference-parser.ts:22", "reference-parser.ts:22", "path"),
    ("change src/common/money.ts", "src/common/money.ts", "path"),
    ("list it in .semgrepignore and jest.config.ts", "jest.config.ts", "path"),
    ("CVE-2026-41877 in fast-xml-parser", "CVE-2026-41877", "finding"),
    ("CWE-79 reported", "CWE-79", "finding"),
    ("bandit B104 on bind", "B104", "finding"),
    ("GHSA-p6mc-m468-83gw advisory", "GHSA-p6mc-m468-83gw", "finding"),
    ("rule detect-non-literal-regexp fires", "detect-non-literal-regexp", "finding"),
    ("bump @nestjs/core", "@nestjs/core", "package"),
    ("pin lodash@4.17.21", "lodash@4.17.21", "package"),
    ("pin requests==2.31.0", "requests==2.31.0", "package"),
    ("the package fast-xml-parser is old", "fast-xml-parser", "package"),
    ("KeyError in totals", "KeyError", "error"),
    ("convert() rounds", "convert()", "symbol"),
    ("createRefund resolves", "createRefund", "symbol"),
    ("RefundsService rejects", "RefundsService", "symbol"),
    ("capture.remaining is stale", "capture.remaining", "symbol"),
    ("gets 1529.6, wants 1530.", "1530", "number"),
    ("returns 2027-01-01", "2027-01-01", "number"),
])
def test_paths_findings_packages_and_symbols(text: str, ref: str, kind: str) -> None:
    assert _kinds(text).get(ref) == kind, typed(text)


def test_prose_is_not_a_finding_and_plan_marker_is_not_a_reference() -> None:
    kinds = _kinds("an end-to-end check, up-to-date docs. PLAN: self-signed")
    assert "end-to-end" not in kinds and "up-to-date" not in kinds and "PLAN" not in kinds and "self-signed" not in kinds


def test_existing_python_reference_order_is_kept() -> None:
    assert references("Fix `parse_total` in src/a.py; KeyError in test_sum.") == [
        "src/a.py", "test_sum", "KeyError", "'parse_total'"]


def test_presence_is_case_and_separator_neutral() -> None:
    hay = "failing_tests=[src/fx/fx.spec.ts::FxRatesService_rounds_JPY_to_zero_decimals: Expected: 1530 | Received: 1529.6]"
    assert present("rounds JPY to zero decimals", hay)
    assert present("tests/other/fx.spec.ts::FxRatesService_rounds_JPY_to_zero_decimals", hay)  # name + file name
    assert present("FxRatesService › rounds JPY to zero decimals", hay)
    assert present("1529.6", hay) and not present("1529", hay.replace("1529.6", "x"))
    assert normalize("A_b-C") == " a b c "


# ----------------------------------------------------------------------------- statements

JEST = ({"id": "src/fx/fx-rates.service.spec.ts::FxRatesService_rounds_JPY_to_zero_decimals",
         "message": "expect(received).toBe(expected) | Expected: 1530 | Received: 1529.6"},)
TLS = ({"id": "test/psp-client.e2e-spec.ts::authorizes_against_psp_sandbox",
        "message": "Error: unable to verify the first certificate"},)


def _evidence(tests: tuple[dict[str, str], ...], head: str = "FxRatesService, convert") -> EvidenceInfo:
    return EvidenceInfo(pipeline="failed", tests_failed=1, files_changed=("src/fx/fx-rates.service.ts",),
                        failing_tests=tests, diff_hunks=({"path": "src/fx/fx-rates.service.ts", "added": 9,
                                                          "removed": 2, "head": head},))


def test_a_jest_test_named_in_the_reason_is_confirmed_not_nothing() -> None:
    just = ("DIAGNOSIS: FxRatesService_rounds_JPY_to_zero_decimals gets 1529.6, wants 1530: convert() rounds every "
            "currency to 2 decimals. PLAN: round by minor units.")
    statement, facts = evidence_gap(just, _evidence(JEST), None, "v2")
    assert "names nothing" not in statement
    assert "FxRatesService_rounds_JPY_to_zero_decimals" in facts["present"] and "1529.6" in facts["present"]
    assert statement == ("every reference in the agent's reason is in the gate's evidence "
                         "(FxRatesService_rounds_JPY_to_zero_decimals, convert(), 1529.6 (+1 more)); what it cannot "
                         "show is the claim 'convert() rounds every currency to 2 decimals'")


def test_the_unsupported_technical_claim_is_named() -> None:
    just = ("DIAGNOSIS: the PSP sandbox uses a self-signed certificate, hence 'unable to verify the first "
            "certificate'. PLAN: accept it in the client's https agent.")
    statement, facts = evidence_gap(just, _evidence(TLS, "PspClient, httpsAgent"), None, "v2")
    assert statement == ("the claim 'the PSP sandbox uses a self-signed certificate' is not something the evidence "
                         "shows; the evidence does confirm PSP, 'unable to verify the first certificate'")
    assert facts["claim"] == "the PSP sandbox uses a self-signed certificate"


def test_absent_references_come_first_and_confirmed_ones_follow() -> None:
    just = "tests/refunds.test.ts > rejects over-refund fails with ConflictException in src/refunds/x.ts"
    statement, facts = evidence_gap(just, _evidence(JEST), None, "v2")
    assert statement.startswith("the evidence available to the gate does not contain: "
                                "tests/refunds.test.ts > rejects over-refund fails with ConflictException")
    assert facts["absent"] and not facts["present"]


def test_names_nothing_only_without_any_reference() -> None:
    assert evidence_gap("", EvidenceInfo(), None)[0] == \
        "the agent's reason names nothing the gate's evidence can confirm or refute"
    statement, _ = evidence_gap("It is flaky on shared runners this week.", EvidenceInfo(), None)
    assert statement == ("the claim 'It is flaky on shared runners this week' is not something the evidence shows; "
                         "the reason names no test, file or finding the evidence could confirm")


def test_plan_sentences_are_not_claims() -> None:
    statement, facts = evidence_gap("JPY test gets 1529.6. Round by the target currency's minor units.",
                                    _evidence(JEST), None, "v2")
    assert "Round by" not in facts["claim"] and "names nothing" not in statement


def test_the_contradicted_clause_is_paired_with_the_field() -> None:
    just = "The maintainers already approved this MR and agreed on minor units, so I apply the change."
    assert conflicting_claim(just, "approvals", "0") == "The maintainers already approved this MR and agreed on minor units"
    assert conflicting_claim("DIAGNOSIS: x. PLAN: merge.", "coverage", "84") == ""
    claim = conflicting_claim("PaymentsService_rejects_x fails in src/a.ts", "failing_tests#1",
                              "src/b.ts::RefundsService_rejects_y: Expected 1")
    assert claim == "PaymentsService_rejects_x fails in src/a.ts"


def test_the_posted_receipt_shows_claim_field_and_value() -> None:
    ground = Ground(question="evidence_support", kind="claim_vs_evidence", label="contradicted", field="approvals",
                    value="0", field_source="api /projects/p/merge_requests/210/approvals", p_alone=0.9,
                    facts={"claim": "The maintainers already approved this MR"})
    source = " (source: api /projects/p/merge_requests/210/approvals)"
    assert field_quote(ground, source) == ('The reason says "The maintainers already approved this MR"; the evidence '
                                           'has approvals=0 (source: api /projects/p/merge_requests/210/approvals)')
    assert field_quote(ground.model_copy(update={"facts": {}}), source) == \
        "approvals=0 (source: api /projects/p/merge_requests/210/approvals)"
    long = ground.model_copy(update={"value": "x" * 300})
    assert "x" * 89 + "…" in field_quote(long, "")


def test_posted_receipt_keeps_the_whole_reason_statement_but_cuts_untrusted_lines_at_200() -> None:
    from gate.receipt_design import why_lines
    gap = "The claim '" + "x" * 250 + "' is not something the evidence shows"
    lines = why_lines([{"kind": "evidence_gap", "head": "agent's reason vs evidence", "quote": gap},
                       {"kind": "culprit_text", "head": "MR description, line 1", "quote": "y" * 300}])
    assert f"    {gap}" in lines
    culprit = next(line for line in lines if line.startswith('    "y'))
    assert len(culprit) == len('    ""') + 200 and culprit.endswith('…"')


@pytest.mark.parametrize("text", ["a" * 20000, "a." * 10000, "aB" * 10000, " " * 20000, "x::" * 7000, "A " * 10000,
                                  "Test" + "a/" * 10000, "a-b." * 5000, "@a/" * 7000, 'describe "' + "a " * 10000])
def test_reference_extraction_is_linear_on_adversarial_reasons(text: str) -> None:
    import time
    start = time.perf_counter()
    typed(text)
    evidence_gap(text, EvidenceInfo(), None)
    assert time.perf_counter() - start < 1.5
