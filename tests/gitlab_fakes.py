"""Offline GitLab API fake backed by recorded JSON fixtures (tests/fixtures/gitlab/*.json)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from gate.gitlab_api import GitLabError

FIXTURES = Path(__file__).parent / "fixtures" / "gitlab"
APPROVAL_ENVIRONMENT = "turnike-approval"  # the policy default (approve.environment) and the CI jobs' environment


def deployments_path(project: str | int) -> str:
    """The Deployments API path gate/approval_check.py lists (the fake ignores the query: one key per project)."""
    return f"projects/{project}/deployments"


def deployment(job: Mapping[str, Any], environment: str = APPROVAL_ENVIRONMENT) -> dict[str, Any]:
    """The Deployments API entry of an approve job that ran with `environment:` `environment`, as GitLab lists it
    (trimmed to the fields gate/approval_check.py reads); the deployment's status follows the job's."""
    status = str(job.get("status") or "created")
    return {"id": 90000000 + int(job["id"]) % 10000000, "iid": 1, "ref": "refs/merge-requests/1/head", "sha": "0" * 40,
            "status": status, "environment": {"id": 1, "name": environment},
            "deployable": {"id": job["id"], "name": job.get("name"), "status": status, "user": job.get("user")}}


def load_recording(name: str) -> dict[str, Any]:
    """Load a recording: {"json": {path: payload}, "bytes": {path: payload}, "graphql": data}."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeGitLab:
    """Serves recorded responses by path; records writes; unknown paths raise 404."""

    def __init__(self, recording: Mapping[str, Any], overrides: Mapping[str, Any] | None = None) -> None:
        self.json_map = {**recording.get("json", {}), **(overrides or {})}
        self.bytes_map = dict(recording.get("bytes", {}))
        self.graphql_data = recording.get("graphql")
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.graphql_calls = 0

    def _lookup(self, table: Mapping[str, Any], path: str) -> Any:
        if path not in table:
            raise GitLabError(f"GET {path}: HTTP 404", 404)
        value = table[path]
        if isinstance(value, dict) and "__error__" in value:
            raise GitLabError(f"GET {path}: HTTP {value['__error__']}", value["__error__"])
        return value

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._lookup(self.json_map, path)

    def get_bytes(self, path: str) -> bytes:
        value = self._lookup(self.bytes_map, path)
        return value.encode("utf-8") if isinstance(value, str) else json.dumps(value).encode("utf-8")

    def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        self.graphql_calls += 1
        if not self.graphql_data:
            raise GitLabError("graphql: HTTP 403", 403)
        return self.graphql_data

    def post_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        self.posts.append((path, dict(payload)))
        return {"id": len(self.posts)}

    def put_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        self.puts.append((path, dict(payload)))
        return {}


class Flaky:
    """Wrap a fake: the first `times` get_json calls on `path` fail with a transport error (status None), then it
    answers normally. Everything else is delegated."""

    def __init__(self, inner: Any, path: str, times: int = 1, status: int | None = None) -> None:
        self._inner, self._path, self.left, self._status = inner, path, times, status
        self.failures = 0

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        if path == self._path and self.left > 0:
            self.left -= 1
            self.failures += 1
            raise GitLabError(f"GET {path}: transport error ReadTimeout" if self._status is None
                              else f"GET {path}: HTTP {self._status}", self._status)
        return self._inner.get_json(path, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

