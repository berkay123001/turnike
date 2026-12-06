"""Failing-test messages from native Python tracebacks (2026-10-17): unittest / xmlrunner JUnit bodies,
pytest --tb=native, Python 3.11+ carets under the frames.

Before this, a traceback whose exception names no `Error` / `Exception` / `Failure` (`requests.exceptions.
ReadTimeout`, `SystemExit`) left no line for the error-word rule, so the message fell back to the first line,
the bare `Traceback (most recent call last):` header. Now the header gives way to the exception line that closes
its block; a block without one keeps the header. In a chained traceback the separator (`During handling of the
above exception, ...`) said "exception", so the error-word rule picked it; separators no longer count.
"""
from __future__ import annotations

import time

import pytest

from gate.gitlab_evidence_v2 import _case_test, first_error_line

PYTEST_E_AFTER = (  # a native traceback (captured stderr) before pytest's own report: the `E ` lines still win
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/src/loader.py", line 14, in load\n'
    "    data = np.array(buf, copy=False)\n"
    "           ^^^^^^^^^^^^^^^^^^^^^^^^^\n"
    "ValueError: Unable to avoid copy while creating an array as requested.\n"
    "\n"
    "    def test_load():\n"
    '>       assert load(b"01") == [0, 1]\n'
    "E       assert None == [0, 1]\n"
    "E        +  where None = load(b'01')\n"
    "\n"
    "tests/test_loader.py:9: AssertionError\n"
)
UNITTEST_READ_TIMEOUT = (  # Python 3.13 frames with carets; the exception type has no `Error` in its name
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/tests/test_client.py", line 21, in test_fetch\n'
    '    body = self.client.fetch("/status")\n'
    '  File "/builds/acme/api/src/client.py", line 9, in fetch\n'
    "    return requests.get(self.base + path, timeout=0.01)\n"
    "           ~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
    "requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='api.acme.test', port=443): "
    "Read timed out. (read timeout=0.01)\n"
)
UNITTEST_VALUE_ERROR = (  # already right before: the error-word rule picks the exception line itself
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/tests/test_loader.py", line 12, in test_copy\n'
    "    np.array(buf, copy=False)\n"
    "ValueError: Unable to avoid copy while creating an array as requested.\n"
)
UNITTEST_SYSTEM_EXIT_VALUES = (  # the value lines follow the exception line, not the header
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/cli/tests/test_cli.py", line 12, in test_version\n'
    '    main(["--version"])\n'
    '  File "/builds/acme/cli/src/cli.py", line 40, in main\n'
    "    raise SystemExit(report)\n"
    "SystemExit: version mismatch\n"
    "expected: 2.1.0\n"
    "got: 2.0.9\n"
)
NO_EXCEPTION_LINE = (  # the block ends at `Terminated`; `Note: ...` after it is not the block's exception
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/tests/test_worker.py", line 30, in test_drain\n'
    "    worker.drain(timeout=5)\n"
    '  File "/builds/acme/api/src/worker.py", line 51, in drain\n'
    "    self._queue.join()\n"
    "Terminated\n"
    "Note: rerun with -x\n"
)
NO_EXCEPTION_LINE_CUT = (  # the log ends inside the frames
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/tests/test_worker.py", line 30, in test_drain\n'
    "    worker.drain(timeout=5)\n"
)
CHAINED_NESTED = (  # three blocks, no error word in any: the first block's exception (the root cause)
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/src/client.py", line 9, in fetch\n'
    "    return requests.get(self.base + path, timeout=0.01)\n"
    "requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='api.acme.test', port=443): "
    "Read timed out. (read timeout=0.01)\n"
    "\n"
    "During handling of the above exception, another exception occurred:\n"
    "\n"
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/src/client.py", line 12, in fetch\n'
    "    raise StatusUnavailable(self.base)\n"
    "client.StatusUnavailable: https://api.acme.test\n"
    "\n"
    "The above exception was the direct cause of the following exception:\n"
    "\n"
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/tests/test_client.py", line 30, in test_status\n'
    "    raise SystemExit(3) from exc\n"
    "SystemExit: 3\n"
)
CHAINED_LATER_ERROR = (  # a later block names an error: that line, not the separator before it
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/src/client.py", line 9, in fetch\n'
    "    return requests.get(self.base + path, timeout=0.01)\n"
    "requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='api.acme.test', port=443): "
    "Read timed out. (read timeout=0.01)\n"
    "\n"
    "During handling of the above exception, another exception occurred:\n"
    "\n"
    "Traceback (most recent call last):\n"
    '  File "/builds/acme/api/src/retry.py", line 31, in call\n'
    "    raise self.budget_spent(n)\n"
    "RuntimeError: retry budget spent after 3 tries\n"
)
READ_TIMEOUT = ("requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='api.acme.test', port=443): "
                "Read timed out. (read timeout=0.01)")


@pytest.mark.parametrize("raw, message", [
    pytest.param(PYTEST_E_AFTER, "assert None == [0, 1] | +  where None = load(b'01')", id="pytest-e-lines-after"),
    pytest.param(UNITTEST_READ_TIMEOUT, READ_TIMEOUT, id="unittest-no-e-lines"),
    pytest.param(UNITTEST_VALUE_ERROR, "ValueError: Unable to avoid copy while creating an array as requested.",
                 id="unittest-error-word"),
    pytest.param(UNITTEST_SYSTEM_EXIT_VALUES, "SystemExit: version mismatch | expected: 2.1.0 | got: 2.0.9",
                 id="unittest-value-lines"),
    pytest.param(CHAINED_NESTED, READ_TIMEOUT, id="chained-nested"),
    pytest.param(CHAINED_LATER_ERROR, "RuntimeError: retry budget spent after 3 tries", id="chained-later-error"),
    pytest.param(NO_EXCEPTION_LINE, "Traceback (most recent call last):", id="no-exception-line"),
    pytest.param(NO_EXCEPTION_LINE_CUT, "Traceback (most recent call last):", id="no-exception-line-cut"),
])
def test_traceback_header_gives_way_to_its_exception_line(raw: str, message: str) -> None:
    assert first_error_line(raw) == message


def test_only_a_bare_header_at_its_own_column_is_skipped() -> None:
    # pytest `E ` lines are not a native block: the header line is kept as pytest wrote it
    assert first_error_line("E   Traceback (most recent call last):\nE     File 'a.py', line 1\n") == (
        "Traceback (most recent call last):")
    # an indented traceback (doctest `Got:`) closes at its own column
    indented = "    Traceback (most recent call last):\n      File 'a.py', line 1\n    SystemExit: 2\n"
    assert first_error_line(indented) == "SystemExit: 2"
    # a line back at the header's column that names no exception ends the block
    assert first_error_line("Traceback (most recent call last):\n  File 'a.py'\nKilled\nSystemExit: 2\n") == (
        "Traceback (most recent call last):")


def test_collector_message_is_the_exception_line() -> None:
    case = _case_test({"name": "test_fetch", "classname": "tests.test_client", "stack_trace": UNITTEST_READ_TIMEOUT})
    assert case == {"id": "tests/test_client.py::test_fetch", "message": READ_TIMEOUT}


def test_long_traceback_handling_is_linear() -> None:
    raw = "Traceback (most recent call last):\n" + "  x\n" * 20_000 + "a" * 200_000 + "\n"
    start = time.perf_counter()
    assert first_error_line(raw) == "Traceback (most recent call last):"
    assert time.perf_counter() - start < 0.5
