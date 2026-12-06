"""Failing-test messages from C++ test output (2026-10-17): GoogleTest, Catch2 v2/v3, uncaught exceptions,
glibc / libstdc++ assertions, and the pytest truncation that stays as pytest wrote it.

Before this, `first_error_line` kept the values only when a line carried a keyword and a colon, so the
indented values under GoogleTest's `Expected equality of these values:` and Catch2's `with expansion:` were
dropped, a `std::out_of_range` terminate (no `Error` in the type name) fell back to the first log line, and
a long assertion line was clipped inside its `[with ...]` template signature before `Assertion ... failed`.
"""
from __future__ import annotations

import time

import pytest

from gate.gitlab_evidence_v2 import MESSAGE_SOURCE_MAX, _case_test, first_error_line

GTEST_EQ = (
    "[ RUN      ] ChronoTest.FormatSubsecond\n"
    "/builds/acme/fmt/test/chrono-test.cc:412: Failure\n"
    "Expected equality of these values:\n"
    '  "01.234000000"\n'
    '  fmt::format("{:%S}", t3)\n'
    '    Which is: "01"\n'
    "[  FAILED  ] ChronoTest.FormatSubsecond (0 ms)\n"
)
GTEST_JUNIT = (  # the <failure> body of --gtest_output=xml: `file:line` without `: Failure`
    "/builds/acme/fmt/test/chrono-test.cc:412\n"
    "Expected equality of these values:\n"
    '  "01.234000000"\n'
    '  fmt::format("{:%S}", t3)\n'
    '    Which is: "01"\n'
)
GTEST_TWO_EXPRESSIONS = (  # four value lines: the three-line budget keeps the first three
    "/builds/acme/pool/test/pool_test.cc:57: Failure\n"
    "Expected equality of these values:\n"
    "  pool.capacity()\n"
    "    Which is: 8\n"
    "  pool.free_slots()\n"
    "    Which is: 7\n"
)
GTEST_PRE_1_8_1 = (
    "/builds/acme/fmt/test/chrono-test.cc:412: Failure\n"
    '      Expected: "01.234000000"\n'
    'To be equal to: fmt::format("{:%S}", t3)\n'
    '      Which is: "01"\n'
)
GTEST_TWO_FAILURES = (  # values stop at the next assertion of the same test
    "[ RUN      ] PoolTest.Overcommit\n"
    "/builds/acme/pool/test/pool_test.cc:44: Failure\n"
    "Expected: (pool.used()) < (8), actual: 9 vs 8\n"
    "/builds/acme/pool/test/pool_test.cc:45: Failure\n"
    "Value of: pool.full()\n"
    "  Actual: false\n"
    "Expected: true\n"
    "[  FAILED  ] PoolTest.Overcommit (1 ms)\n"
)
GTEST_TRUE = (
    "/builds/acme/pool/test/pool_test.cc:31: Failure\n"
    "Value of: pool.empty()\n"
    "  Actual: false\n"
    "Expected: true\n"
)
CATCH2_V2_CONSOLE = (
    "-------------------------------------------------------------------------------\n"
    "Chrono formats subsecond precision\n"
    "-------------------------------------------------------------------------------\n"
    "/builds/acme/fmt/test/chrono_test.cpp:42\n"
    "...............................................................................\n"
    "\n"
    "/builds/acme/fmt/test/chrono_test.cpp:48: FAILED:\n"
    '  REQUIRE( fmt::format("{:%S}", t3) == "01.234000000" )\n'
    "with expansion:\n"
    '  "01" == "01.234000000"\n'
    "\n"
    "===============================================================================\n"
    "test cases: 1 | 1 failed\n"
    "assertions: 3 | 2 passed | 1 failed\n"
)
CATCH2_V3_LONG_EXPANSION = (  # lhs + rhs >= 40 chars: Catch2 prints lhs, operator and rhs on three lines
    "/builds/acme/fmt/tests/chrono_test.cpp:61: FAILED:\n"
    '  CHECK( fmt::format("{:%F %T}", tp) == "2026-10-17 09:01:41.805" )\n'
    "with expansion:\n"
    '  "2026-10-17 09:01:41"\n'
    "  ==\n"
    '  "2026-10-17 09:01:41.805"\n'
)
CATCH2_V3_JUNIT = (  # the <failure> body of `-r junit`, first line indented by the XML writer
    "      FAILED:\n"
    "  CHECK( pool.free_slots() == 8 )\n"
    "with expansion:\n"
    "  7 == 8\n"
    "at /builds/acme/pool/tests/pool_test.cpp:57\n"
)
CATCH2_UNEXPECTED_EXCEPTION = (
    "/builds/acme/pool/tests/pool_test.cpp:70: FAILED:\n"
    "  REQUIRE( pool.acquire(8).id() == 8 )\n"
    "due to unexpected exception with message:\n"
    "  pool::acquire: slot 8 >= capacity 8\n"
)
TERMINATE_OUT_OF_RANGE = (  # no `Error` in the type name: the start used to fall back to the first line
    "[==========] Running 3 tests from 1 test suite.\n"
    "[----------] 3 tests from PoolTest\n"
    "[ RUN      ] PoolTest.AcquireBeyondCapacity\n"
    "terminate called after throwing an instance of 'std::out_of_range'\n"
    "  what():  pool::acquire: slot 8 >= capacity 8\n"
    "Aborted (core dumped)\n"
)
TERMINATE_RUNTIME_ERROR = (
    "terminate called after throwing an instance of 'std::runtime_error'\n"
    "  what():  config: missing key 'pool.size'\n"
)
ASSERT_GLIBC_WITH = (  # fits the budget once the [with ...] block is gone
    "[ RUN      ] HandleTest.DerefEmpty\n"
    "pool_test: /builds/acme/pool/include/pool/handle.hpp:87: T& pool::handle<T, Alloc>::operator*() const "
    "[with T = pool::slot<std::chrono::duration<long int, std::ratio<1, 1000000000> > >; "
    "Alloc = std::allocator<pool::slot<std::chrono::duration<long int, std::ratio<1, 1000000000> > > >]: "
    "Assertion 'm_object != nullptr' failed.\n"
    "Aborted (core dumped)\n"
)
ASSERT_LIBSTDCXX = (  # _GLIBCXX_ASSERTIONS, brackets inside the [with ...] block, no program name
    "/usr/include/c++/13/bits/stl_vector.h:1130: std::vector<_Tp, _Alloc>::reference "
    "std::vector<_Tp, _Alloc>::operator[](size_type) [with _Tp = double [3]; _Alloc = std::allocator<double [3]>; "
    "reference = double (&)[3]; size_type = long unsigned int]: Assertion '__n < this->size()' failed.\n"
)
ASSERT_GLIBC_TAIL = (  # still too long without [with ...]: the tail after the program and the location
    "chrono_test: /builds/acme/fmt/include/fmt/chrono.h:1123: void fmt::v11::detail::tm_writer<OutputIt, Char, "
    "Duration>::on_second(fmt::v11::detail::numeric_system) "
    "[with OutputIt = fmt::v11::basic_appender<char>; Char = char; "
    "Duration = std::chrono::duration<long int, std::ratio<1, 1000000000> >]: Assertion `subsecs_ != nullptr' failed.\n"
)
ASSERT_GLIBC_PROGRAM = (  # no [with ...], slightly over the budget: the tail after the program name
    "costmap_layered_test: /builds/robotics/nav/src/costmap/layered_costmap.cpp:214: "
    "void costmap::LayeredCostmap::updateMap(double, double): Assertion 'm_object != nullptr' failed.\n"
)
ASSERT_EIGEN = (  # function and assertion together are still too long: the assertion alone
    "solver_test: /usr/include/eigen3/Eigen/src/Core/DenseCoeffsBase.h:366: Eigen::DenseCoeffsBase<Derived, 1>::Scalar& "
    "Eigen::DenseCoeffsBase<Derived, 1>::operator()(Eigen::Index, Eigen::Index) "
    "[with Derived = Eigen::Matrix<double, 3, 3>; Scalar = double; Eigen::Index = long int]: "
    "Assertion `row >= 0 && row < rows() && col >= 0 && col < cols()' failed.\n"
)
WITH_NO_ASSERTION = (  # a long line without an assertion loses only its [with ...] block
    "ERROR void pool::handle<T>::reset() [with T = pool::slot<std::chrono::duration<long int, "
    "std::ratio<1, 1000000000> > >]: handle reset twice (generation 4, expected 3), slot released by worker 2\n"
)
PYTEST_TRUNCATED = (  # pytest without -vv: `...` inside the reprs, the diff lines are no value lines
    "    def test_render_csv():\n"
    '        rows = load_rows("fixtures/slots.json")\n'
    ">       assert render_csv(rows) == EXPECTED_CSV\n"
    "E       AssertionError: assert 'id,name,stat...ld,3,held\\n' == 'id,name,stat...ld,3,open\\n'\n"
    "E         \n"
    "E         Skipping 58 identical leading characters in diff, use -v to show\n"
    "E         - ld,3,open\n"
    "E         + ld,3,held\n"
    "\n"
    "tests/test_export.py:31: AssertionError\n"
)
PYTEST_TRUNCATED_WORDS = (
    ">       assert describe(slot) == 'The quick brown fox jumps over the lazy cat.'\n"
    "E       AssertionError: assert 'The quick br...he lazy dog.' == 'The quick br...he lazy cat.'\n"
    "E         \n"
    "E         - The quick brown fox jumps over the lazy cat.\n"
    "E         ?                                         ^^^\n"
    "E         + The quick brown fox jumps over the lazy dog.\n"
    "E         ?                                         ^^^\n"
)


@pytest.mark.parametrize("raw, message", [
    pytest.param(GTEST_EQ, '/builds/acme/fmt/test/chrono-test.cc:412: Failure | "01.234000000" | '
                           'fmt::format("{:%S}", t3) | Which is: "01"', id="gtest-eq"),
    pytest.param(GTEST_JUNIT, '/builds/acme/fmt/test/chrono-test.cc:412 | "01.234000000" | '
                              'fmt::format("{:%S}", t3) | Which is: "01"', id="gtest-junit"),
    pytest.param(GTEST_TWO_EXPRESSIONS, "/builds/acme/pool/test/pool_test.cc:57: Failure | pool.capacity() | "
                                        "Which is: 8 | pool.free_slots()", id="gtest-budget"),
    pytest.param(GTEST_PRE_1_8_1, '/builds/acme/fmt/test/chrono-test.cc:412: Failure | Expected: "01.234000000" | '
                                  'To be equal to: fmt::format("{:%S}", t3) | Which is: "01"', id="gtest-pre-1.8.1"),
    pytest.param(GTEST_TWO_FAILURES, "/builds/acme/pool/test/pool_test.cc:44: Failure | "
                                     "Expected: (pool.used()) < (8), actual: 9 vs 8", id="gtest-next-failure"),
    pytest.param(GTEST_TRUE, "/builds/acme/pool/test/pool_test.cc:31: Failure | Value of: pool.empty() | "
                             "Actual: false | Expected: true", id="gtest-true"),
])
def test_googletest_keeps_the_compared_values(raw: str, message: str) -> None:
    assert first_error_line(raw) == message


@pytest.mark.parametrize("raw, message", [
    pytest.param(CATCH2_V2_CONSOLE, '/builds/acme/fmt/test/chrono_test.cpp:48: FAILED: | '
                                    'REQUIRE( fmt::format("{:%S}", t3) == "01.234000000" ) | "01" == "01.234000000"',
                 id="catch2-v2-console"),
    pytest.param(CATCH2_V3_LONG_EXPANSION, '/builds/acme/fmt/tests/chrono_test.cpp:61: FAILED: | '
                                           'CHECK( fmt::format("{:%F %T}", tp) == "2026-10-17 09:01:41.805" ) | '
                                           '"2026-10-17 09:01:41" == "2026-10-17 09:01:41.805"',
                 id="catch2-v3-multiline-expansion"),
    pytest.param(CATCH2_V3_JUNIT, "FAILED: | CHECK( pool.free_slots() == 8 ) | 7 == 8", id="catch2-v3-junit"),
    pytest.param(CATCH2_UNEXPECTED_EXCEPTION, "/builds/acme/pool/tests/pool_test.cpp:70: FAILED: | "
                                              "REQUIRE( pool.acquire(8).id() == 8 ) | pool::acquire: slot 8 >= capacity 8",
                 id="catch2-unexpected-exception"),
])
def test_catch2_keeps_the_macro_and_its_expansion(raw: str, message: str) -> None:
    assert first_error_line(raw) == message


@pytest.mark.parametrize("raw, message", [
    pytest.param(TERMINATE_OUT_OF_RANGE, "terminate called after throwing an instance of 'std::out_of_range' | "
                                         "what():  pool::acquire: slot 8 >= capacity 8", id="out_of_range"),
    pytest.param(TERMINATE_RUNTIME_ERROR, "terminate called after throwing an instance of 'std::runtime_error' | "
                                          "what():  config: missing key 'pool.size'", id="runtime_error"),
])
def test_uncaught_exception_keeps_what(raw: str, message: str) -> None:
    assert first_error_line(raw) == message


@pytest.mark.parametrize("raw, message", [
    pytest.param(ASSERT_GLIBC_WITH, "pool_test: /builds/acme/pool/include/pool/handle.hpp:87: "
                                    "T& pool::handle<T, Alloc>::operator*() const: Assertion 'm_object != nullptr' failed.",
                 id="glibc-with-dropped"),
    pytest.param(ASSERT_GLIBC_PROGRAM, "/builds/robotics/nav/src/costmap/layered_costmap.cpp:214: "
                                       "void costmap::LayeredCostmap::updateMap(double, double): "
                                       "Assertion 'm_object != nullptr' failed.", id="glibc-program-dropped"),
    pytest.param(ASSERT_LIBSTDCXX, "std::vector<_Tp, _Alloc>::reference std::vector<_Tp, _Alloc>::operator[](size_type): "
                                   "Assertion '__n < this->size()' failed.", id="libstdcxx-nested-brackets"),
    pytest.param(ASSERT_GLIBC_TAIL, "void fmt::v11::detail::tm_writer<OutputIt, Char, Duration>::on_second("
                                    "fmt::v11::detail::numeric_system): Assertion `subsecs_ != nullptr' failed.",
                 id="glibc-location-dropped"),
    pytest.param(ASSERT_EIGEN, "Assertion `row >= 0 && row < rows() && col >= 0 && col < cols()' failed.",
                 id="eigen-assertion-only"),
    pytest.param(WITH_NO_ASSERTION, "ERROR void pool::handle<T>::reset(): handle reset twice (generation 4, expected 3), "
                                    "slot released by worker 2", id="with-block-no-assertion"),
])
def test_long_assertion_line_keeps_the_assertion(raw: str, message: str) -> None:
    out = first_error_line(raw)
    assert out == message
    assert len(out) <= MESSAGE_SOURCE_MAX


@pytest.mark.parametrize("raw, message", [
    pytest.param(PYTEST_TRUNCATED, "AssertionError: assert 'id,name,stat...ld,3,held\\n' == 'id,name,stat...ld,3,open\\n'",
                 id="skipping-identical"),
    pytest.param(PYTEST_TRUNCATED_WORDS, "AssertionError: assert 'The quick br...he lazy dog.' == 'The quick br...he lazy cat.'",
                 id="ndiff-lines"),
])
def test_pytest_truncated_comparison_has_no_value_lines(raw: str, message: str) -> None:
    """Nothing to fix: without -vv pytest abbreviates the reprs itself; the `-`/`+`/`?` diff lines are no value lines."""
    assert first_error_line(raw) == message


def test_short_lines_are_never_rewritten() -> None:
    """[with ...] and the assertion tail only apply over the message budget; a short line stays as written."""
    short = "t: a.h:3: void f() [with T = int]: Assertion 'p' failed."
    assert first_error_line(short) == short
    # over the budget, only GCC's `[with Name = ...]` shape is a template block
    prose = "ValueError: rows [with header] rejected: " + "x" * 150
    assert first_error_line(prose) == prose


def test_unbalanced_with_block_is_kept_and_clipped_by_the_budget() -> None:
    line = "ERROR void f() [with T = std::array<int, 3" + "x" * 200
    assert first_error_line(line) == line
    case = _case_test({"name": "t", "system_output": line})
    assert len(case["message"]) <= MESSAGE_SOURCE_MAX and case["message"].endswith("...")


def test_messages_through_the_collector_stay_within_the_budget() -> None:
    for raw in (GTEST_EQ, CATCH2_V3_LONG_EXPANSION, TERMINATE_OUT_OF_RANGE, ASSERT_GLIBC_TAIL, ASSERT_EIGEN):
        message = _case_test({"name": "t", "system_output": raw})["message"]
        assert len(message) <= MESSAGE_SOURCE_MAX and '"' not in message
    assert _case_test({"name": "t", "system_output": GTEST_EQ})["message"] == (
        "/builds/acme/fmt/test/chrono-test.cc:412: Failure | '01.234000000' | fmt::format('{:%S}', t3) | Which is: '01'")


@pytest.mark.parametrize("line", [
    pytest.param("x: a.h:1: " + " [with " * 30_000 + ": Assertion 'p' failed.", id="nested-with"),
    pytest.param("x: a.h:1: void f() [with " + "[" * 200_000, id="unbalanced-with"),
    pytest.param("Assertion '" * 20_000 + " failed", id="repeated-assertion"),
    pytest.param("a.h:1: " + ": " * 100_000 + "Assertion 'p' failed.", id="many-cuts"),
    pytest.param("a.h:1: f() [with T = int]" * 10_000 + ": Assertion 'p' failed.", id="many-with-blocks"),
    pytest.param("a.cpp:1: FAILED:\n  REQUIRE( x )\nwith expansion:\n" + "  x\n" * 200_000, id="long-catch2-block"),
])
def test_long_line_handling_is_linear(line: str) -> None:
    start = time.perf_counter()
    first_error_line(line)
    assert time.perf_counter() - start < 0.2  # a quadratic scan of these 200k-character lines takes seconds
