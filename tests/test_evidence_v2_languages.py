"""The evidence collector across languages (2026-10-17): `top` symbols for TS/JS/Java/Kotlin/Rust/Ruby/Go
definitions and brace-language methods, compared values in the failing-test message, honest JUnit paths.

Before this, `top` mode knew `def`/`class`/`func`/`function` only, so an `export function`, a Java method or a
`pub fn` left the diff symbol list empty, and the message of a Jest/RSpec/Rust failure stopped at the matcher
line, so `Expected: 422 | Received: 201` never reached the TRUSTED EVIDENCE line.
"""
from __future__ import annotations

import pytest

from gate.evidence_v2 import classname_path
from gate.gitlab_evidence_v2 import _case_path, _log_tests, first_error_line, hunk_symbols
from gate.verify_outcome import case_id


@pytest.mark.parametrize("diff, path, top", [
    ("@@ -1,3 +1,4 @@\n export function listDocs(limit: number) {\n+  return docs.slice(0, limit);\n }\n", "src/docs.ts", ["listDocs"]),
    ("@@ -1,2 +1,3 @@ export default class Store {\n+  a = 1;\n", "src/store.js", ["Store"]),
    ("@@ -10,3 +10,4 @@ public class Router {\n     public Route nextRoute(Shipment s) throws IOException {\n+        s.check();\n", "src/Router.java", ["nextRoute"]),
    ("@@ -1,3 +1,4 @@ class SyncScheduler {\n     override suspend fun schedule(job: Job): Result {\n+        val x = 1\n", "app/Sync.kt", ["schedule"]),
    ("@@ -1,2 +1,3 @@ impl Parser {\n     pub(crate) fn parse_args(a: &[String]) -> Opts {\n+        let x = 1;\n", "src/main.rs", ["parse_args"]),
    ("@@ -1,2 +1,3 @@ module Booking\n   def hold_slot(slot)\n+    slot.hold!\n", "app/models/slot.rb", ["hold_slot"]),
    ("@@ -1,2 +1,3 @@ func (p *Packer) LeaseWindow() int {\n+\treturn 5\n", "pkg/packer.go", ["LeaseWindow"]),
    ("@@ -1,2 +1,3 @@\n+type Lease struct {\n+\tTTL int\n+}\n", "pkg/lease.go", ["Lease"]),
    ("@@ -1,2 +1,3 @@ def next_route(s):\n+    s.check()\n", "app/r.py", ["next_route"]),
])
def test_top_symbols_know_the_common_languages(diff: str, path: str, top: list[str]) -> None:
    assert hunk_symbols(diff, path) == top


@pytest.mark.parametrize("diff, path, top", [
    # an arrow callback is not a method; the changed line belongs to the enclosing function
    ("@@ -1,3 +1,4 @@\n export function load() {\n   setTimeout(() => {\n+    tick();\n   }, 5);\n", "src/a.ts", ["load"]),
    # describe / it blocks are not definitions
    ("@@ -1,3 +1,4 @@\n describe('x', () => {\n   it('y', async () => {\n+    expect(1).toBe(1);\n", "src/a.spec.ts", []),
    # control flow inside a method stays attributed to the method
    ("@@ -10,3 +10,4 @@ public class Router {\n     public Route nextRoute(Shipment s) {\n         if (s.isHeavy()) {\n+            return heavy(s);\n", "src/Router.java", ["nextRoute"]),
    ("@@ -1,3 +1,4 @@ public class Cache {\n     synchronized (lock) {\n+        map.clear();\n", "src/Cache.java", ["Cache"]),
    # Kotlin trailing lambdas are calls, never definitions
    ("@@ -1,3 +1,4 @@ class SyncScheduler {\n     fun run() {\n         withContext(Dispatchers.IO) {\n+            tick()\n", "app/Sync.kt", ["run"]),
    # a comment that spells `fn foo` is not a definition
    ("@@ -1,2 +1,3 @@ def f():\n+    # fn foo bar\n+    x = fn(1)\n", "app/r.py", ["f"]),
])
def test_top_symbols_do_not_take_calls_callbacks_or_comments(diff: str, path: str, top: list[str]) -> None:
    assert hunk_symbols(diff, path) == top


@pytest.mark.parametrize("raw, message", [
    ("Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: 422\nReceived: 201\n\n    at Object.<anonymous> (test/x.spec.ts:12:5)",
     "Error: expect(received).toBe(expected) // Object.is equality | Expected: 422 | Received: 201"),
    ("Failure/Error: expect(slot.status).to eq('held')\n\n  expected: \"held\"\n       got: \"booked\"\n\n  (compared using ==)",
     "Failure/Error: expect(slot.status).to eq('held') | expected: \"held\" | got: \"booked\""),
    ("def test_x():\n>       assert ratio == 0.5\nE       assert 0 == 0.5\nE        +  where 0 = done_ratio([1, 2])\n\ntests/test_api.py:12: AssertionError",
     "assert 0 == 0.5 | +  where 0 = done_ratio([1, 2])"),
    ("thread 'tests::parses' panicked at src/lib.rs:10:5:\nassertion `left == right` failed\n  left: 4\n right: 5\nnote: run with `RUST_BACKTRACE=1`",
     "assertion `left == right` failed | left: 4 | right: 5"),
    ("--- FAIL: TestPickLines (0.00s)\n    packer_test.go:12: got 51, want 50", "got 51, want 50"),
    ("org.opentest4j.AssertionFailedError: expected: <HELD> but was: <SCHEDULED>\n\tat org.junit.jupiter.api.AssertionUtils.fail(AssertionUtils.java:55)",
     "org.opentest4j.AssertionFailedError: expected: <HELD> but was: <SCHEDULED>"),
    ("noise\nValueError: bad\n", "ValueError: bad"),
    ("", ""),
    # xUnit / NUnit capitalise their value lines
    ("Assert.Equal() Failure\nExpected: 50\nActual:   51\n   at Tests.PackerTests.PickLines()", "Assert.Equal() Failure | Expected: 50 | Actual:   51"),
    ("  Expected: 4000\n  But was:  4\n", "Expected: 4000 | But was:  4"),
    # Jest qualifies its value lines
    ("Error: expect(received).toThrow(expected)\n\nExpected substring: \"StaleRateError\"\n\nReceived function did not throw\n\n    at Object.<anonymous> (t.spec.ts:3:1)",
     "Error: expect(received).toThrow(expected) | Expected substring: \"StaleRateError\" | Received function did not throw"),
    ("Error: expect(received).toHaveLength(expected)\n\nExpected length: 50\nReceived length: 51\nReceived array:  [1, 2]\n    at x",
     "Error: expect(received).toHaveLength(expected) | Expected length: 50 | Received length: 51 | Received array:  [1, 2]"),
    # pytest's dict-diff prose is not a value line (live !8 fixture keeps its one-line message)
    ("E   AssertionError: assert {'a': 1} == {}\nE     Left contains 1 more item:\nE     {'a': 1}", "AssertionError: assert {'a': 1} == {}"),
])
def test_message_keeps_the_compared_values(raw: str, message: str) -> None:
    assert first_error_line(raw) == message


def test_go_log_fallback_reads_the_message_under_the_fail_header() -> None:
    assert _log_tests("--- FAIL: TestPickLines (0.00s)\n    packer_test.go:12: got 51, want 50\nFAIL\n") == [
        {"id": "TestPickLines", "message": "got 51, want 50"}]


@pytest.mark.parametrize("classname, path", [
    ("tests.test_api", "tests/test_api.py"),
    ("spec.models.slot_spec", "spec/models/slot_spec.py"),
    ("com.acme.logistics.TransitEstimatorTest", "com.acme.logistics.TransitEstimatorTest"),
    ("SyncSchedulerTest", "SyncSchedulerTest"),
    ("a b", "a b"),
    ("", ""),
])
def test_junit_classname_becomes_a_python_path_only_when_it_looks_like_one(classname: str, path: str) -> None:
    assert classname_path(classname) == path
    case = {"classname": classname, "name": "n", "system_output": "x"}
    assert _case_path(case) == path
    # the verify stage derives the same id, so before/after comparisons line up
    assert case_id(case) == (f"{path}::n" if path else "n")
