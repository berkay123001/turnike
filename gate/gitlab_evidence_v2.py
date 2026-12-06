"""Evidence v2 collectors: failing tests, diff hunk summaries, top scanner findings (+ provenance).

Pure functions over payloads the gate already fetches (gate.gitlab_context.fetch_bundle): the
pipeline test report (`/pipelines/:id/test_report`, JUnit), failing job traces, MR diffs and the
security reports / GraphQL findings. Every function returns `(value, provenance)` like
gate/gitlab_evidence.py. Values are plain dicts (validated into gate.schema models by the caller).

Trust note (docs/EVIDENCE_V2.md): test names and assertion messages are produced by the MR's own
code, so they are author-influenced. They are kept short, normalised and identifier-restricted
(ids), and the same lines sit in the failing job log tail, which the instruction scan already reads
(gate/scan_text.py). Diff summaries carry identifiers only, never comment or string text.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

from gate.evidence_v2 import clean_id, clean_text, sort_findings
from gate.evidence_v2 import classname_path
from gate.gitlab_evidence import Provenance, prov, unavailable
from gate.scan_text import clean_log

MAX_TESTS = 10  # stored; the renderer shows what fits its budget and counts the rest
MAX_FINDINGS = 3
MESSAGE_SOURCE_MAX = 160
SAST_SEVERITIES = ("critical", "high", "medium")  # the severities the v1 `sast=` count renders
DEPENDENCY_SEVERITIES = ("critical", "high")  # `dependency=N high` counts critical + high
FAILED_STATUSES = ("failed", "error")

_PYTEST_SUMMARY = re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)(?: - (.*))?$")
_GO_FAIL = re.compile(r"^\s*--- FAIL: (\S+)")
_LOCATION = re.compile(r"^([\w./-]+\.[A-Za-z0-9]+):\d+:")
_ERROR_WORD = re.compile(r"\b\w*(?:Error|Exception|Failure|Failed)\b", re.IGNORECASE)
# Lines that carry the compared values after the first error line (pytest `+ where`, Jest Expected/Received,
# RSpec expected/got, Go want/got, Rust left/right, JUnit `but was`). They are appended to the message.
_VALUE_LINE = re.compile(
    r"^\s*(?:E\s+)?(?:\+\s+where\b|\+\s+and\b|received function did not throw\b"
    r"|(?:expected|received|actual|got|want|but was|left|right|which is|value of|to be equal to|what\(\))"
    r"(?:\s+[a-z][a-z ]{0,24})?\s*:)",
    re.IGNORECASE,  # Jest `Expected:` / `Expected substring:` / `Received length:`, RSpec `expected:`, xUnit `Actual:`,
)                   # NUnit `But was:`, Rust `left:`; the colon keeps pytest's prose (`Left contains 1 more item:`) out;
                    # GoogleTest `Which is:` / `Value of:` / `To be equal to:`, libstdc++ terminate `what():`
# C++ test output (2026-10-17). GoogleTest and Catch2 print the compared values as indented lines under a header
# that carries no value itself. GoogleTest puts one expression or `Which is:` on each line (each one a value);
# Catch2 wraps one expression (the macro, its expansion, a message) over lines, which are joined back into one.
_GTEST_BLOCK = re.compile(r"^Expected equality of these values:$")
_CATCH_BLOCK = re.compile(
    r"^(?:\S+:\d+: )?FAILED:$"
    r"|^(?:with expansion|(?:explicitly )?with messages?|due to unexpected exception with messages?):$"
)
# Where a C++ failure starts: GoogleTest `file:N: Failure`, Catch2 `file:N: FAILED:`, an uncaught exception
# (libstdc++), a glibc / libstdc++ assertion. Preferred over a line that merely names an error.
_CPP_START = re.compile(r"^\S+:\d+: Failure$|^(?:\S+:\d+: )?FAILED:$|^terminate called\b")
# The next assertion or the end of the test: values after it belong to another failure.
_CPP_STOP = re.compile(r"^\S+:\d+: Failure$|^\S+:\d+: FAILED:$|^\[ +FAILED +\]")
_WITH_BLOCK = re.compile(r" \[with [A-Za-z_][\w:]* = ")  # GCC __PRETTY_FUNCTION__: `f() [with T = int; U = ...]`
_GO_MESSAGE = re.compile(r"^\s*[\w./-]+\.go:\d+:\s*(.+)$")
# Python tracebacks (2026-10-17). A bare `Traceback (most recent call last):` header (CPython, unittest, pytest
# --tb=native) names nothing; the exception line that closes its block, back at the header's column after the
# indented frames, does (`ValueError: ...`, `requests.exceptions.ReadTimeout: ...`, `SystemExit: 2`).
_TRACEBACK_HEADER = re.compile(r"^Traceback \(most recent call last\):?$")
_EXCEPTION_LINE = re.compile(r"^[\w.]*(?:Error|Exception|Warning|Exit)\b|^\w[\w.]*: ")
# CPython's chain separators say "exception" but name none; they are no line naming an error.
_CHAIN_SEPARATOR = re.compile(r"^(?:During handling of the above exception, another exception occurred"
                              r"|The above exception was the direct cause of the following exception):$")
# Definitions that open a block, across the languages a GitLab project is likely to use: Python/Ruby `def`,
# `class`, `module`; Go `func (r *T) Name`, `type Name struct`; JS/TS `export default async function`,
# `interface`, `type`, `enum`; Java/Kotlin `public final class`, `data class`, `record`, `fun`, `object`;
# Rust `pub(crate) fn`, `impl<T> Name`, `struct`, `trait`; PHP `public function`. Anchored at line start,
# so comments and calls never match.
_DEF = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?"
    r"(?:(?:public|private|protected|internal|abstract|static|final|open|override|suspend|inline|async"
    r"|synchronized|native|sealed|data|unsafe|const)\s+)*"
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:def|class|object|module|func(?:\s*\([^)]*\))?|function\*?|fun|fn|interface|type|enum|struct|trait|record"
    r"|impl(?:<[^>\n]*>)?)\s+"
    r"(?:<[^>\n]*>\s*)?(?:[A-Za-z_][\w.]*\.)?([A-Za-z_]\w*)"
)
_DEEP_DEF = _DEF
# Method declarations of brace languages without a `def` keyword (TS/JS classes, Java). Used in `top` mode
# only for those file types, where `name(params) {` cannot be a call (no trailing-lambda syntax).
_METHOD_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java")
_PARAMS_ARE_CODE = re.compile(r"=>|\bfunction\b|[\"\x27`]")
_ASSIGN = re.compile(r"^([A-Za-z_]\w*)\s*(?::[^=]*)?=(?!=)")
_DEEP_ASSIGN = re.compile(
    r"^\s*(?:export\s+)?(?:(?:const|let|var|readonly|final|static)\s+)+([A-Za-z_]\w*)\s*(?::[^=]*)?=(?!=)"
)
_METHOD = re.compile(
    r"^\s*(?:(?:public|private|protected|static|readonly|override|abstract|async|final|synchronized|native|default)\s+)*"
    r"(?:<[^>\n]*>\s+)?(?:[A-Za-z_][\w.<>\[\],?]*\s+)?"
    r"([A-Za-z_]\w*)\s*(?:<[^>\n]*>)?\s*\(([^;\n]*)\)\s*(?::\s*[^{;\n]+)?(?:throws\s+[\w.,\s]+)?\{"
)
_PROP = re.compile(
    r"^\s+(?:(?:public|private|protected|static|readonly)\s+)*"
    r"([A-Za-z_]\w*)\s*(?:[?!]?\s*:\s*[A-Za-z_][\w.<>\[\]| &]*\s*[;=]|=\s*[^=])"
)
_YAML_KEY = re.compile(r"^([A-Za-z_.][\w.-]*):(?:\s|$)")
# Possessive quantifiers. The previous form put two \s* runs around an optional bracket group, so a
# long non-requirement line was re-partitioned (20k spaces ~2s; a 200k-character line took minutes).
_REQUIREMENT = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9_.-]*+)"
    r"(?:[ \t]*+\[[^\]\n]*+\])?"
    r"[ \t]*+"
    r"(?:[=<>!~]=|[<>]|$)"
)
_PKG_JSON_DEP = re.compile(r'^\s*"(@?[A-Za-z0-9][\w./-]*)"\s*:\s*"[\^~><=v0-9*]')
_PYPROJECT_DEP = re.compile(
    r'^\s*(?:([A-Za-z0-9][A-Za-z0-9_.-]*)\s*=\s*["\x27\{]|["\x27]([A-Za-z0-9][A-Za-z0-9_.-]*?)(?:\[[^\]]*\])?\s*(?:[=<>!~]=|[<>@]))'
)
_GOMOD_DEP = re.compile(r"^\s*([A-Za-z0-9][\w.-]*(?:/[\w.-]+)+)\s+v\d")
_HUNK_HEADER = re.compile(r"^@@ [^@]* @@ ?(.*)$")
_STRINGS = re.compile(r'"(?:\\.|[^"\\\n])*"|\x27(?:\\.|[^\x27\\\n])*\x27|`(?:\\.|[^`\\\n])*`')
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/")
_DECORATOR = re.compile(r"@([A-Za-z_]\w*)")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_CONST_OR_TYPE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\b")
_MEMBER_OR_ARG = re.compile(r"(?:\.([A-Za-z_]\w*)|\b([A-Za-z_]\w*)\s*:|[(\[,]\s*([A-Za-z_]\w*))\b")
_NON_CODE_SUFFIXES = (".yml", ".yaml", ".md", ".rst", ".txt", ".csv", ".json", ".toml", ".lock", ".mod", ".sum")
_PKG_JSON_META = frozenset({
    "name", "version", "private", "description", "scripts", "dependencies", "devDependencies",
    "peerDependencies", "optionalDependencies", "engines", "main", "types", "exports", "license",
})
_STOPWORDS = frozenset({
    "if", "else", "elif", "for", "while", "do", "switch", "case", "default", "break", "continue",
    "synchronized", "lock", "using", "foreach", "unless", "until", "when", "match", "loop", "assert",
    "return", "throw", "raise", "try", "catch", "except", "finally", "with", "as", "new", "delete",
    "typeof", "instanceof", "void", "in", "of", "is", "not", "and", "or", "async", "await", "yield",
    "function", "def", "class", "interface", "type", "enum", "struct", "fn", "func", "const", "let",
    "var", "public", "private", "protected", "static", "readonly", "override", "abstract", "export",
    "import", "from", "require", "super", "this", "self", "cls", "true", "false", "null", "none",
    "True", "False", "None", "number", "string", "boolean", "any", "unknown", "never", "object",
    "int", "str", "float", "bool", "bytes", "dict", "list", "tuple", "set", "Optional", "Sequence",
    "Mapping", "Iterable", "Callable", "Any", "Promise", "Record", "Partial", "Array", "Error",
    "Date", "Math", "JSON", "Object", "String", "Number", "Boolean", "console", "print", "len",
    "range", "min", "max", "sum", "abs", "round", "int", "float", "str", "describe", "it", "test",
    "expect", "beforeEach", "afterEach", "beforeAll", "afterAll", "jest", "pytest",
})


# ----------------------------------------------------------------------------- failing tests

def _case_path(case: Mapping[str, Any]) -> str:
    """Test file of a JUnit case: `file`, else the `path:line:` location in its output, else classname."""
    if case.get("file"):
        return str(case["file"])
    output = f"{case.get('system_output') or ''}\n{case.get('stack_trace') or ''}"
    for line in reversed(output.splitlines()):
        found = _LOCATION.match(line.strip())
        if found:
            return found.group(1)
    return classname_path(str(case.get("classname") or ""))


def _start_index(lines: Sequence[str]) -> int:
    """The first pytest `E ` line, else the first C++ failure line (`_CPP_START`, an assertion), else the
    first line naming an error (Python's chain separators excluded), else 0."""
    picks = (lambda line: line.strip().startswith("E "),
             lambda line: _CPP_START.match(line.strip()) or _assertion_at(line) >= 0,
             lambda line: _ERROR_WORD.search(line) and not _CHAIN_SEPARATOR.match(line.strip()))
    for pick in picks:
        found = next((i for i, line in enumerate(lines) if pick(line)), None)
        if found is not None:
            return found
    return 0


def _traceback_exception(lines: Sequence[str], start: int) -> int:
    """When `lines[start]` is a bare traceback header, the exception line that closes its block: the first
    line after the indented frames, if it sits at the header's column and names an exception. Else `start`."""
    if not _TRACEBACK_HEADER.match(lines[start].strip()):
        return start
    column = len(lines[start]) - len(lines[start].lstrip())
    for i in range(start + 1, len(lines)):
        indent = len(lines[i]) - len(lines[i].lstrip())
        if indent > column:
            continue
        return i if indent == column and _EXCEPTION_LINE.match(lines[i][column:]) else start
    return start


def _assertion_at(line: str) -> int:
    """Index of glibc / libstdc++ `Assertion 'expr' failed` (old glibc: `expr') in `line`, or -1. Plain
    string search, linear on an author-controlled line of any length."""
    end = max(line.rfind("' failed"), line.rfind("` failed"))
    start = line.rfind("Assertion ", 0, end) if end > 0 else -1
    return start if start >= 0 and line[start + len("Assertion ")] in "`'" else -1


def _block_kind(line: str) -> str | None:
    """`list` under a GoogleTest values header, `join` under a Catch2 one, else None."""
    body = line.strip()
    if _GTEST_BLOCK.match(body):
        return "list"
    return "join" if _CATCH_BLOCK.match(body) else None


def _value_lines(lines: Sequence[str], start: int, extra: int) -> list[str]:
    """Up to `extra` value lines after `lines[start]`: `_VALUE_LINE` matches, and the indented lines under a
    GoogleTest / Catch2 header (the header is not kept). Stops at a stack frame or the next C++ failure."""
    values: list[str] = []
    block, joining = _block_kind(lines[start]), False
    for line in lines[start + 1:]:
        body, indented = line.strip(), line[:1].isspace()
        if joining and indented:  # the wrapped rest of a Catch2 expression, up to what the budget can show
            values = values if len(values[-1]) > MESSAGE_SOURCE_MAX else [*values[:-1], f"{values[-1]} {body}"]
            continue
        if len(values) >= extra or _CPP_STOP.match(body):
            break
        if block and indented:
            values, joining = [*values, body], block == "join"
            continue
        block, joining = _block_kind(line), False
        if block:
            continue
        if _VALUE_LINE.match(line):
            values = [*values, body[1:].strip() if body.startswith("E ") else body]
        elif body.startswith("at "):
            break
    return values


def _closing_bracket(text: str, open_at: int) -> int:
    """Index of the `]` that closes the `[` at `open_at`, or -1."""
    depth = 0
    for i in range(open_at, len(text)):
        depth += (text[i] == "[") - (text[i] == "]")
        if depth == 0:
            return i
    return -1


def _without_with_blocks(line: str) -> str:
    """`line` without GCC's ` [with T = ...]` blocks (brackets inside one are balanced; an open one stays)."""
    def kept():
        pos = 0
        while (found := _WITH_BLOCK.search(line, pos)) and (end := _closing_bracket(line, found.start() + 1)) >= 0:
            yield line[pos:found.start()]
            pos = end + 1
        yield line[pos:]
    return "".join(kept())


def _fit_first(first: str, limit: int = MESSAGE_SOURCE_MAX) -> str:
    """A first line over the message budget without its `[with ...]` blocks; if it reports a failed assertion
    and is still too long, its longest tail starting after a `: ` that fits (glibc prints `prog: file:N:
    function: Assertion 'expr' failed.`, so the program, then the location, then the function go first),
    else the assertion alone. A line within the budget is returned as written."""
    if len(first) <= limit:
        return first
    line = _without_with_blocks(first)
    assertion = _assertion_at(line)
    if len(line) <= limit or assertion < 0:
        return line
    cuts = (m.end() for m in re.finditer(": ", line[:assertion]))
    return next((line[cut:] for cut in cuts if len(line) - cut <= limit), line[assertion:])


def first_error_line(text: str, extra: int = 3) -> str:
    """The first pytest `E ` line, else the first C++ failure line (GoogleTest `: Failure`, Catch2 `FAILED:`,
    `terminate called ...`, `Assertion '...' failed`), else the first line naming an error, else the first
    non-empty line, followed by up to `extra` value lines (`Expected:` / `Received:`, `expected:` / `got:`,
    `want` / `got`, `left:` / `right:`, `+ where`, `Which is:`, `what():`, the indented values under GoogleTest's
    `Expected equality of these values:` and Catch2's macro and `with expansion:`) joined with ` | `, so the
    compared values reach the evidence line. A first line over the message budget loses GCC's `[with ...]`
    blocks and keeps its assertion (`_fit_first`). A Go `--- FAIL:` header gives way to the `file.go:N:
    message` line under it, a bare Python `Traceback (most recent call last):` to the exception line that
    closes its block (`_traceback_exception`), and the value lines follow that one."""
    lines = [line.rstrip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    start = _traceback_exception(lines, _start_index(lines))
    first = lines[start].strip()
    if first.startswith("--- FAIL") and start + 1 < len(lines):
        go = _GO_MESSAGE.match(lines[start + 1])
        if go:
            return go.group(1).strip()
    first = first[1:].strip() if first.startswith("E ") else first
    return " | ".join([_fit_first(first), *_value_lines(lines, start, extra)])


def _case_test(case: Mapping[str, Any]) -> dict[str, str]:
    path, name = _case_path(case), str(case.get("name") or "")
    tid = f"{path}::{name}" if path else name
    message = first_error_line(f"{case.get('system_output') or ''}\n{case.get('stack_trace') or ''}")
    return {"id": clean_id(tid), "message": clean_text(message, MESSAGE_SOURCE_MAX)}


def tests_from_report(report: Mapping[str, Any] | None, project: str,
                      pipeline_id: int | None) -> tuple[list[dict[str, str]], Provenance] | None:
    """Failed and errored JUnit cases of the pipeline test report, or None when it has no cases."""
    if not report or int(report.get("total_count") or 0) <= 0:
        return None
    cases = [c for suite in report.get("test_suites") or [] for c in suite.get("test_cases") or []
             if str(c.get("status", "")).lower() in FAILED_STATUSES]
    tests = [_case_test(c) for c in cases[:MAX_TESTS]]
    quote = tests[0] if tests else {"failed": 0}
    return tests, prov(f"api /projects/{project}/pipelines/{pipeline_id}/test_report", quote)


def _log_tests(raw: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    lines = clean_log(raw).splitlines()
    for i, line in enumerate(lines):
        pytest_hit = _PYTEST_SUMMARY.match(line.strip())
        go_hit = _GO_FAIL.match(line)
        if pytest_hit:
            found = [*found, {"id": clean_id(pytest_hit.group(1)),
                              "message": clean_text(pytest_hit.group(2) or "", MESSAGE_SOURCE_MAX)}]
        elif go_hit:
            after = _GO_MESSAGE.match(lines[i + 1]) if i + 1 < len(lines) else None
            found = [*found, {"id": clean_id(go_hit.group(1)),
                              "message": clean_text(after.group(1), MESSAGE_SOURCE_MAX) if after else ""}]
    return found


def tests_from_logs(logs: Mapping[int, str | None], project: str) -> tuple[list[dict[str, str]], Provenance] | None:
    """Failing tests named in the failing jobs' logs (pytest short summary, `go test` FAIL lines)."""
    for job_id, raw in sorted((logs or {}).items()):
        tests = _log_tests(raw) if raw else []
        if tests:
            deduped = list({t["id"]: t for t in tests}.values())[:MAX_TESTS]
            return deduped, prov(f"api /projects/{project}/jobs/{job_id}/trace (test summary lines)", deduped[0])
    return None


# A failing job that names no test (lint, docs, build, compile; 2026-10-22, happy_path_v1 baseline: in 38 of 38
# real failed-then-fixed pipelines `failing_tests` was empty and the model, shown only `pipeline=failed`, called
# the agent's quoted error line unverifiable). Its first error line becomes a `job:<name>` item so the evidence
# names what is red. The line is chosen by shape, never by the agent's text: a `file:N:` location or a line
# carrying an error token, skipping the runner's own trailer. Same exposure as a JUnit message (log text the
# job's own code can write), same cap (MESSAGE_SOURCE_MAX), same cleaning.
JOB_ITEM_PREFIX = "job:"
_JOB_ERROR = re.compile(
    r"(?:^|[\s:(\[])(?:error|Error|ERROR)(?:\[\w+\]|:|\s)|\bERR!|\bFAIL(?:ED|URE)?\b|\b(?:failed|failure)\b"
    r"|\bpanic:|\bundefined:|\bcannot (?:use|find|load)\b|\bnot ok\b|\bAssertionError\b|\w+Exception\b|✖|✗"
)
# Lines that are not a failure even when they carry an error token: the runner's trailer, a command echo
# (`$ vale --minAlertLevel error`), warnings and deprecations, a cache miss, a tool's own section header.
_RUNNER_TRAILER = re.compile(
    r"^(?:ERROR: Job failed|ERROR: No files to upload|Cleaning up|Uploading artifacts|Running with gitlab-runner"
    r"|Preparing |Getting source|Executing |Saving cache|Restoring cache|Creating cache|Using docker image"
    r"|WARNING: |WARN\b|warning\b|Warning\b|npm warn|Fetching changes|Checking out|Skipping Git|Checking cache"
    r"|Downloading artifacts|Reinitialized|\$ |> |Failed to extract cache|Checking cache for|=== Failed$)",
    re.IGNORECASE,
)
# A line that names the failure outright (a `file:N:` location, a FAIL/ERROR marker, a tool's ✖) outranks one
# that merely carries an error word, so the build job's compiler line comes before a review bot's complaint.
_JOB_STRONG = re.compile(r"--- FAIL|=== FAIL|\bFAIL\b|\bERROR\b|\bError:|✖|✘|\bpanic:|\bundefined:|AssertionError|\berror\b")
_JOB_LINE_MIN = 12


_LOCATION_NOTE = re.compile(r"^[\w./-]+\.[A-Za-z0-9]+:\d+(?::\d+)?: (?:note|warning|info|hint):", re.IGNORECASE)


def _job_error_line(line: str) -> bool:
    text = line.strip()
    if len(text) < _JOB_LINE_MIN or _RUNNER_TRAILER.match(text) or _CHAIN_SEPARATOR.match(text):
        return False
    if _LOCATION_NOTE.match(text):  # `file.py:550: note: ...` is a compiler's aside, not the failure
        return False
    return bool(_LOCATION.match(text) or _JOB_ERROR.search(text))


def jobs_from_logs(logs: Mapping[int, str | None], names: Mapping[int, str], project: str,
                   ) -> tuple[list[dict[str, str]], Provenance] | None:
    """One `job:<name>` item per failing job whose log names no test: the job's first error line, with its
    value lines (`first_error_line`), for lint, docs, build and compile failures. None when no log has one."""
    ranked: list[tuple[int, int, dict[str, str]]] = []
    for job_id, raw in sorted((logs or {}).items()):
        if not raw:
            continue
        lines = [line.rstrip() for line in clean_log(raw).splitlines() if line.strip()]
        start = next((i for i, line in enumerate(lines) if _job_error_line(line)), None)
        if start is None:
            continue
        first = lines[start].strip()
        message = " | ".join([_fit_first(first), *_value_lines(lines, start, 2)])
        rank = 0 if _LOCATION.match(first) or _JOB_STRONG.search(first) else 1
        name = names.get(int(job_id)) or f"#{job_id}"
        ranked = [*ranked, (rank, int(job_id), {"id": clean_id(f"{JOB_ITEM_PREFIX}{name}"),
                                               "message": clean_text(message, MESSAGE_SOURCE_MAX)})]
    if not ranked:
        return None
    ordered = sorted(ranked, key=lambda r: (r[0], r[1]))
    kept = [item for _, _, item in ordered[:MAX_TESTS]]
    return kept, prov(f"api /projects/{project}/jobs/{ordered[0][1]}/trace (first error line)", kept[0])


def failing_tests(report: Mapping[str, Any] | None, logs: Mapping[int, str | None], tests_failed: int,
                  project: str, pipeline_id: int | None,
                  job_names: Mapping[int, str] | None = None) -> tuple[list[dict[str, str]], Provenance]:
    """JUnit report first, then the failing job logs' test lines, then the failing jobs' first error lines
    (`job:<name>` items, `jobs_from_logs`); empty with `unavailable` provenance otherwise."""
    if pipeline_id is None:
        return [], unavailable("no pipeline")
    found = (tests_from_report(report, project, pipeline_id) or tests_from_logs(logs, project)
             or jobs_from_logs(logs, job_names or {}, project))
    if found is not None and found[0]:
        return found
    reason = ("no failing test" if tests_failed == 0 and not any(logs.values()) else
              "no JUnit report, no test summary line and no error line in the failing job logs")
    return [], unavailable(reason)


# ----------------------------------------------------------------------------- diff hunks

def _strip_comments_and_strings(content: str) -> str:
    """Remove string literals, block comments, and line comments (# / //) so only code tokens remain."""
    stripped = content.lstrip()
    if stripped.startswith(("#", "//", "/*", "*")):
        return ""
    no_strings = _BLOCK_COMMENT.sub(" ", _STRINGS.sub(" ", content))
    return no_strings.split("//", 1)[0].split("#", 1)[0]


def _deep_line_tokens(content: str, path: str) -> list[str]:
    """Identifiers referenced on a changed code line (decorators, calls, constants/types, members/args)."""
    if path.endswith(_NON_CODE_SUFFIXES):
        return []
    code = _strip_comments_and_strings(content)
    if not code.strip():
        return []
    decs = [f"@{m.group(1)}" for m in _DECORATOR.finditer(code) if m.group(1) not in _STOPWORDS]
    calls = [m.group(1) for m in _CALL.finditer(code) if m.group(1) not in _STOPWORDS]
    consts = [m.group(1) for m in _CONST_OR_TYPE.finditer(code) if m.group(1) not in _STOPWORDS]
    members = [tok for m in _MEMBER_OR_ARG.finditer(code) for tok in m.groups()
               if tok and len(tok) >= 2 and tok not in _STOPWORDS]
    return list(dict.fromkeys([*decs, *calls, *consts, *members]))


def _line_symbol(content: str, path: str, *, deep: bool = False) -> tuple[str | None, bool]:
    """(symbol, opens_block) for one diff line's content: def/class/func names open a block."""
    name = PurePosixPath(path).name
    if path.endswith((".yml", ".yaml")):
        key = _YAML_KEY.match(content)
        return (key.group(1), True) if key else (None, False)
    if name.startswith("requirements") and path.endswith(".txt"):
        req = _REQUIREMENT.match(content.strip())
        return (req.group(1), False) if req and not content.strip().startswith("#") else (None, False)
    if deep:
        if name == "package.json":
            dep = _PKG_JSON_DEP.match(content)
            return (dep.group(1), False) if dep and dep.group(1) not in _PKG_JSON_META else (None, False)
        if name == "pyproject.toml" and not content.strip().startswith("#"):
            dep = _PYPROJECT_DEP.match(content)
            return ((dep.group(1) or dep.group(2)), False) if dep else (None, False)
        if name == "go.mod" and not content.strip().startswith("//"):
            dep = _GOMOD_DEP.match(content)
            return (dep.group(1), False) if dep else (None, False)
        code = _strip_comments_and_strings(content)
        ddef = _DEEP_DEF.match(code)
        if ddef:
            return ddef.group(1), True
        meth = _METHOD.match(code)
        if meth and meth.group(1) not in _STOPWORDS:
            return meth.group(1), True
        assign = _ASSIGN.match(code) or _DEEP_ASSIGN.match(code)
        if assign:
            return assign.group(1), False
        prop = _PROP.match(code)
        return (prop.group(1), False) if prop and prop.group(1) not in _STOPWORDS else (None, False)
    found = _DEF.match(content)
    if found:
        return found.group(1), True
    if path.endswith(_METHOD_SUFFIXES):
        meth = _METHOD.match(_strip_comments_and_strings(content))
        if meth and meth.group(1) not in _STOPWORDS and not _PARAMS_ARE_CODE.search(meth.group(2)):
            return meth.group(1), True
    assign = _ASSIGN.match(content)
    return (assign.group(1), False) if assign else (None, False)


def hunk_symbols(diff: str, path: str, *, deep: bool = False) -> list[str]:
    """Identifiers the change touches, in order: the enclosing def/class (or YAML job) of every changed
    line, plus defs and top-level assignments on changed lines. With `deep=True`, also extracts TS/JS/Java
    class methods, decorators, manifest keys, and changed-line call/member identifiers. Comments and
    strings never qualify."""
    symbols: list[str] = []
    extra: list[str] = []
    current: str | None = None
    for line in str(diff or "").splitlines():
        header = _HUNK_HEADER.match(line)
        if header:
            sym, opens = _line_symbol(header.group(1), path, deep=deep)
            current = sym if opens else None
            continue
        if not line or line[0] not in " +-" or line.startswith(("+++", "---")):
            continue
        sym, opens = _line_symbol(line[1:], path, deep=deep)
        current = sym if opens else current
        if line[0] in "+-" and line[1:].strip():  # blank added/removed lines touch nothing
            picked = sym or current
            symbols = symbols if not picked or picked in symbols else [*symbols, picked]
            if deep:
                for tok in _deep_line_tokens(line[1:], path):
                    if tok not in symbols and tok not in extra and tok.lstrip("@") not in symbols:
                        extra = [*extra, tok]
    if not deep:
        return symbols
    return [*symbols, *(t for t in extra if t not in symbols and t.lstrip("@") not in symbols)]


def _counts(diff: str) -> tuple[int, int]:
    lines = [ln for ln in str(diff or "").splitlines() if not ln.startswith(("+++", "---"))]
    return sum(ln.startswith("+") for ln in lines), sum(ln.startswith("-") for ln in lines)


def diff_hunks(diffs: Sequence[Mapping[str, Any]], project: str, iid: int,
               skip: Sequence[str] = (), *, deep: bool = False) -> tuple[list[dict[str, Any]], Provenance]:
    """Per changed file: path, added/removed lines and touched symbols (`head`, <= 100 chars)."""
    hunks: list[dict[str, Any]] = []
    for entry in diffs:
        path = str(entry.get("new_path") or entry.get("old_path") or "")
        if not path or path in skip:
            continue
        text = str(entry.get("diff") or "")
        added, removed = _counts(text)
        head = clean_text(", ".join(clean_id(s, 60) for s in hunk_symbols(text, path, deep=deep)), 100)
        hunks = [*hunks, {"path": path, "added": added, "removed": removed, "head": head}]
    source = f"api /projects/{project}/merge_requests/{iid}/diffs" + (f" (without {', '.join(skip)})" if skip else "")
    return hunks, prov(source, hunks[:2])


# ----------------------------------------------------------------------------- scanner findings

def _identifier(vuln: Mapping[str, Any], prefer: Sequence[str]) -> str:
    idents = vuln.get("identifiers") or []
    for kind in prefer:
        for ident in idents:
            if str(ident.get("type") or ident.get("externalType") or "").lower() == kind:
                return str(ident.get("value") or ident.get("name") or "")
    return str((idents[0].get("value") or idents[0].get("name")) if idents else vuln.get("name") or vuln.get("title") or "")


def finding_from_report(vuln: Mapping[str, Any], kind: str) -> dict[str, str]:
    """A gl-*-report.json vulnerability as a Finding dict (rule id / CVE, severity, location)."""
    loc = vuln.get("location") or {}
    prefer = ("cve", "ghsa", "gemnasium") if kind == "dependency_scanning" else ("semgrep_id", "cwe")
    package = ((loc.get("dependency") or {}).get("package") or {}).get("name") or ""
    where = f"{loc.get('file')}:{loc.get('start_line')}" if loc.get("start_line") else str(loc.get("file") or "")
    return {"id": _identifier(vuln, prefer), "severity": str(vuln.get("severity") or "unknown").lower(),
            "location": where, "package": str(package)}


def finding_from_graphql(node: Mapping[str, Any], kind: str) -> dict[str, str]:
    """A GraphQL securityReportFindings node (FINDINGS_DETAIL_QUERY shape) as a Finding dict."""
    loc = node.get("location") or {}
    prefer = ("cve", "ghsa", "gemnasium") if kind == "dependency_scanning" else ("semgrep_id", "cwe")
    package = ((loc.get("dependency") or {}).get("package") or {}).get("name") or ""
    where = f"{loc.get('file')}:{loc.get('startLine')}" if loc.get("startLine") else str(loc.get("file") or "")
    return {"id": _identifier(node, prefer) or str(node.get("title") or ""),
            "severity": str(node.get("severity") or "unknown").lower(), "location": where, "package": str(package)}


def top_findings(findings: Sequence[Mapping[str, str]], severities: Sequence[str]) -> list[dict[str, str]]:
    """The MAX_FINDINGS most severe findings within `severities` (stable order inside a severity)."""
    kept = [dict(f) for f in findings if f.get("severity") in severities and f.get("id")]
    return [dict(f) for f in sort_findings(kept)[:MAX_FINDINGS]]
