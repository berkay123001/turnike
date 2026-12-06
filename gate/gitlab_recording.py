"""Record the GitLab reads behind one decision, and replay them offline.

A `RecordingReader` wraps the live reader the context builder uses (gate/gitlab_context.py) and keeps every
answer by request key, in the same shape as the test fakes (tests/gitlab_fakes.py: {"json", "bytes", "graphql"}).
A `ReplayReader` serves such a recording, so the context builder of any later commit can rebuild the context of
a past decision from exactly the inputs it had, with no network and no token (scripts/field_corpus.py). Writes
are never recorded and never replayed: a replay that tried to post would get an empty answer and no side effect.

Exact keys (REST reads). A key is the path plus its escaped, sorted query (`request_key`); a replayed read that
was not recorded under exactly that key is a 404, like the fakes, and is listed in `ReplayReader.misses`, so a
replay never answers one request with another's data. A failed read is recorded too: `{"__error__": <HTTP
status>}`, or `{"__error__": 0}` for a transport error (timeout, reset), which replays as a transport error, so a
replay meets the coverage condition the live run met. A key read twice with different answers keeps the first
and is listed in `recording["conflicts"]`.

GraphQL (keyed since 2026-10-20, external audit). `graphql_by_query` keeps one answer per query under
`graphql_key`: the operation name (`query SecuritySummary(...)`), else the sha256 of the query text, plus the sorted
variables; a failed query is kept as an error marker like a REST read. A replay serves exactly the recorded query
or a 404 listed in `misses`. `graphql` still holds the last answer, so an older checkout replays a new recording as
before; a recording without `graphql_by_query` (made before the key) is served to every query from that single
answer, as it was: for the entries that asked both security queries that is the findings-detail answer, which
gate/gitlab_security.py reads as "no such report" (the single-answer reading) until the corpus is re-recorded.

Redaction. Both CI runners keep the recording in the gate job's artifacts and the field corpus is in git, so the
recording is redacted whenever it is serialized (`RecordingReader.recording()`, `write_recording`): every dict key
and string value, in the JSON reads, the raw reads and the GraphQL data, loses
  * GitLab token shapes (`glpat-`, `gldt-`, `glcbt-`, `glrt-`, `glptt-`, `glsoat-`, `glffct-`, `gloas-`, `glft-`,
    `glimt-`, `glagent-`, `GR1348941` + 20 or more token characters) and the value after `PRIVATE-TOKEN`,
    `JOB-TOKEN`, `X-Gitlab-Token`, `CI_JOB_TOKEN` (`:` or `=`, quoted or not) and `Authorization: Bearer`/`Basic`
    (20 or more characters, dots included: a job token can be a JWT);
  * credentials inside URLs (`scheme://user:pass@host` and `scheme://<20+ token characters>@host` ->
    `scheme://<redacted>@host`; GitLab's own `user:[MASKED]@host` in a job log is kept as the live gate read it);
  * the values of the query parameters `token` and `*_token` (`private_token`, `access_token`, `job_token`, ...);
  * the exact current value of each of SECRET_ENV_VARS that is set and at least 8 characters long, whatever
    its shape (job tokens may be JWTs, which no prefix catches), where no token character touches it (so a
    short numeric value never cuts a number in a raw JSON read).
Each becomes `<redacted>`. `GET user` (the token's own account, with its private e-mail addresses and identities)
is recorded as its `id` and `username` only, all that the context builder and the corpus read. Everything else the
gate's token could read stays: a project with confidential issues or private code should not keep recordings in
public artifacts (drop `--record-out` from the CI script).
"""
from __future__ import annotations

import functools
import gzip
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from gate.gitlab_api import GitLabError

RECORDING_VERSION = 1
REDACTED = "<redacted>"
TRANSPORT_ERROR = 0  # the recorded status of a read that failed without an HTTP status (GitLabError.status None)
SECRET_ENV_VARS = ("TURNIKE_GITLAB_TOKEN", "TURNIKE_API_KEY", "GITLAB_TOKEN", "GITLAB_OAUTH_TOKEN", "CI_JOB_TOKEN",
                   "DUO_WORKFLOW_SERVICE_TOKEN")
MIN_SECRET_LEN = 8  # shorter values would redact ordinary words
OWN_USER_PATH = "user"
OWN_USER_FIELDS = ("id", "username")  # gitlab_context's receipt_author_id and field_corpus's receipt author
_GITLAB_PREFIXES = ("glpat", "gldt", "glcbt", "glrt", "glptt", "glsoat", "glffct", "gloas", "glft", "glimt", "glagent")
# No pattern below matches a quote or a backslash, so redacting a raw read that is JSON text keeps it parseable.
_TOKEN_SHAPES = re.compile(r"(?:(?:" + "|".join(_GITLAB_PREFIXES) + r")-|GR1348941)[A-Za-z0-9_.-]{20,}")
_PREFIXED = re.compile(
    r"(?i)((?:PRIVATE-TOKEN|JOB-TOKEN|X-Gitlab-Token|CI_JOB_TOKEN)['\"]?\s*[:=]\s*['\"]?"
    r"|Authorization['\"]?\s*[:=]\s*['\"]?(?:Bearer|Basic)\s+)[A-Za-z0-9_.+/=-]{20,}")
# `user:[MASKED]@host` is GitLab's own masking in a job log: kept, so a replayed log reads as the live gate read it.
_URL_CREDENTIALS = re.compile(r"(?<=://)(?:[^\s/?#@:\"'<>\\]*:(?!\[MASKED\]@)[^\s/?#@\"'<>\\]+|[A-Za-z0-9_.-]{20,})@")
_QUERY_SECRETS = re.compile(r"(?i)((?:[?&]|&amp;|\\u0026)(?:\w+_)?token=)[^&\s#\"'<>\\]+")
_TOKEN_CHAR = "A-Za-z0-9_-"
_OPERATION_NAME = re.compile(r"^\s*(?:query|mutation|subscription)\s+([A-Za-z_]\w*)")


def graphql_key(query: str, variables: Mapping[str, Any] | None = None) -> str:
    """One key per distinct GraphQL request: the operation name (so an added field does not orphan a recorded
    answer, like a REST path), else the sha256 of the query text, plus the sorted, escaped variables."""
    match = _OPERATION_NAME.match(query)
    name = match.group(1) if match else "sha256:" + hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
    return request_key(name, variables)


def request_key(path: str, params: Mapping[str, Any] | None = None) -> str:
    """One key per distinct request: the path, plus a sorted query string when parameters were given.

    Names and values are percent-escaped, so {"a": "1&b=2"} and {"a": "1", "b": 2} are two keys, not one.
    """
    if not params:
        return path
    return path + "?" + "&".join(f"{quote(str(key), safe='')}={quote(str(params[key]), safe='')}"
                                 for key in sorted(params))


def env_secrets(env: Mapping[str, str]) -> tuple[str, ...]:
    """The values of SECRET_ENV_VARS worth redacting verbatim, longest first (so no secret is cut by a shorter one)."""
    values = {env.get(name, "").strip() for name in SECRET_ENV_VARS}
    return tuple(sorted((v for v in values if len(v) >= MIN_SECRET_LEN), key=len, reverse=True))


@functools.lru_cache(maxsize=8)
def _secrets_pattern(secrets: tuple[str, ...]) -> re.Pattern[str] | None:
    """One pattern for the exact secret values, longest first, matched only where no token character touches them:
    a value that is part of a longer run (a number in a raw JSON read) is left alone rather than cut."""
    if not secrets:
        return None
    alternatives = "|".join(re.escape(s) for s in sorted(set(secrets), key=len, reverse=True))
    return re.compile(rf"(?<![{_TOKEN_CHAR}])(?:{alternatives})(?![{_TOKEN_CHAR}])")


def redact_text(text: str, secrets: Sequence[str] = ()) -> str:
    """`text` with credentials replaced by REDACTED (the module docstring lists what counts as one)."""
    exact = _secrets_pattern(tuple(secrets))
    out = exact.sub(REDACTED, text) if exact else text
    out = _TOKEN_SHAPES.sub(REDACTED, out)
    out = _PREFIXED.sub(lambda m: m.group(1) + REDACTED, out)
    out = _URL_CREDENTIALS.sub(REDACTED + "@", out)
    return _QUERY_SECRETS.sub(lambda m: m.group(1) + REDACTED, out)


def redact_value(value: Any, secrets: Sequence[str] = ()) -> Any:
    """A redacted copy of a JSON value: every string, dict keys included; numbers, booleans and None unchanged."""
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {(redact_text(k, secrets) if isinstance(k, str) else k): redact_value(v, secrets)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v, secrets) for v in value]
    return value


def redact_recording(recording: Mapping[str, Any], env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The recording (or a corpus entry holding one) redacted with the token patterns and the current secrets."""
    return redact_value(recording, env_secrets(os.environ if env is None else env))


def _error_marker(exc: GitLabError) -> dict[str, int]:
    """{"__error__": HTTP status}, or TRANSPORT_ERROR when the read failed before any status arrived."""
    return {"__error__": exc.status if exc.status is not None else TRANSPORT_ERROR}


def _kept_answer(key: str, value: Any) -> Any:
    """What the recording keeps of an answer: `GET user` describes the token's own account (private e-mail
    addresses, identities, 2FA state), so only the fields the readers use are kept; any other answer whole."""
    if key == OWN_USER_PATH and isinstance(value, Mapping):
        return {name: value[name] for name in OWN_USER_FIELDS if name in value}
    return value


class RecordingReader:
    """Proxy a GitLabReader; remember what it answered (and which reads failed, with their status)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.json: dict[str, Any] = {}
        self.bytes: dict[str, Any] = {}
        self.graphql_data: Any = None  # the last answer, for readers older than `graphql_by_query`
        self.graphql_by_query: dict[str, Any] = {}
        self.conflicts: list[str] = []

    def _kept(self, table: dict[str, Any], key: str, value: Any) -> dict[str, Any]:
        """`table` plus key -> value. A key already answered keeps its first answer: a replay can give one answer
        per key, so a later different answer (a retry that succeeded, a changed MR) is listed in `conflicts`."""
        if key not in table:
            return {**table, key: value}
        if table[key] != value and key not in self.conflicts:
            self.conflicts = [*self.conflicts, key]
        return table

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        key = request_key(path, params)
        try:
            value = self._inner.get_json(path, params)
        except GitLabError as exc:
            self.json = self._kept(self.json, key, _error_marker(exc))
            raise
        self.json = self._kept(self.json, key, _kept_answer(key, value))
        return value

    def get_bytes(self, path: str) -> bytes:
        try:
            value = self._inner.get_bytes(path)
        except GitLabError as exc:
            self.bytes = self._kept(self.bytes, path, _error_marker(exc))
            raise
        self.bytes = self._kept(self.bytes, path, value.decode("utf-8", "replace"))
        return value

    def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        key = graphql_key(query, variables)
        try:
            data = self._inner.graphql(query, variables)
        except GitLabError as exc:
            self.graphql_by_query = self._kept(self.graphql_by_query, key, _error_marker(exc))
            raise
        self.graphql_data = data
        self.graphql_by_query = self._kept(self.graphql_by_query, key, data)
        return data

    def post_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        return self._inner.post_json(path, payload)

    def put_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        return self._inner.put_json(path, payload)

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()

    def recording(self, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        """The recording in the fakes' shape, plus its version and conflicting keys, redacted (`env`, default
        os.environ, supplies the secret values redacted verbatim)."""
        return redact_recording({"version": RECORDING_VERSION, "json": dict(self.json), "bytes": dict(self.bytes),
                                 "graphql": self.graphql_data, "graphql_by_query": dict(self.graphql_by_query),
                                 "conflicts": list(self.conflicts)}, env)


class ReplayReader:
    """Serve a recording. A read matches only its exact key (path and escaped query); anything not recorded is a
    404, like the test fakes, so a replay can never reach the network or answer with another request's data.
    Such reads are listed in `misses`: the builder now asks for something the live run did not."""

    def __init__(self, recording: Mapping[str, Any]) -> None:
        self.json_map: dict[str, Any] = dict(recording.get("json", {}))
        self.bytes_map: dict[str, Any] = dict(recording.get("bytes", {}))
        self.graphql_data = recording.get("graphql")
        by_query = recording.get("graphql_by_query")
        self.graphql_map: dict[str, Any] | None = dict(by_query) if isinstance(by_query, Mapping) else None
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.misses: list[str] = []

    def _lookup(self, table: Mapping[str, Any], key: str, verb: str = "GET") -> Any:
        if key not in table:
            self.misses = [*self.misses, key]
            raise GitLabError(f"{verb} {key}: HTTP 404", 404)
        value = table[key]
        if isinstance(value, dict) and "__error__" in value:
            status = int(value["__error__"])
            if status == TRANSPORT_ERROR:
                raise GitLabError(f"{verb} {key}: transport error (recorded)", None)
            raise GitLabError(f"{verb} {key}: HTTP {status}", status)
        return value

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._lookup(self.json_map, request_key(path, params))

    def get_bytes(self, path: str) -> bytes:
        value = self._lookup(self.bytes_map, path)
        return value.encode("utf-8") if isinstance(value, str) else json.dumps(value).encode("utf-8")

    def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        """The answer recorded for exactly this query; a recording without `graphql_by_query` (before 2026-10-20)
        serves its single answer to every query, as it did."""
        if self.graphql_map is not None:
            return self._lookup(self.graphql_map, graphql_key(query, variables), "graphql")
        if not self.graphql_data:
            raise GitLabError("graphql: HTTP 403", 403)
        return self.graphql_data

    def post_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        self.posts = [*self.posts, (path, dict(payload))]
        return {}

    def put_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        return {}


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Write JSON, gzip-compressed when the name ends in .gz (job traces make a recording large)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if path.suffix == ".gz":
        with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as handle:
            handle.write(text)
    else:
        path.write_text(text, encoding="utf-8")


def read_json(path: Path) -> Any:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)
    return json.loads(path.read_text(encoding="utf-8"))


def write_recording(path: Path, recording: Mapping[str, Any], env: Mapping[str, str] | None = None) -> None:
    """Write a recording, redacted again (redaction is idempotent), so one assembled by hand is redacted too."""
    write_json(path, redact_recording(recording, env))


def read_recording(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict) or "json" not in data:
        raise ValueError(f"{path}: not a GitLab recording")
    return data
