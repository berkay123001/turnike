"""Minimal read/write GitLab REST + GraphQL client used by the Turnike gate.

Token resolution (first non-empty wins), never logged or echoed:
  TURNIKE_GITLAB_TOKEN, GITLAB_TOKEN, GITLAB_OAUTH_TOKEN -> "Authorization: Bearer <t>"
  CI_JOB_TOKEN                                          -> "JOB-TOKEN: <t>" (limited API)
"""
from __future__ import annotations

import os
import time
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import quote

import httpx

BEARER_ENV_VARS = ("TURNIKE_GITLAB_TOKEN", "GITLAB_TOKEN", "GITLAB_OAUTH_TOKEN")
DEFAULT_BASE_URL = "https://gitlab.com"
MAX_PAGES = 20
PAGE_SIZE = 100  # the per_page the readers ask for on lists that may be long (jobs, diffs, commits, notes)
LIST_CAP = MAX_PAGES * PAGE_SIZE  # a list this long may have been cut by `get_json`


def list_may_be_cut(items: Sequence[Any]) -> bool:
    """Whether a list read with `per_page` PAGE_SIZE may have been cut at MAX_PAGES: the same length test
    gate/gitlab_context.py applies to its diff, commit and note lists. A reader that only has `get_json` (the
    fakes, a replay) cannot see the flag `get_json_pages` returns, so the length is what every caller can check;
    a cut list is never a complete answer (external audit, 2026-10-20)."""
    return len(items) >= LIST_CAP


class GitLabError(RuntimeError):
    """Raised when a GitLab API call fails. The message never contains the token."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


TRANSIENT_HTTP = frozenset({429, 500, 502, 503, 504})


def transient(exc: GitLabError) -> bool:
    """A transport error (timeout, reset: status None) or a 429 / 5xx: worth the next poll, not a verdict."""
    return exc.status is None or exc.status in TRANSIENT_HTTP


RETRY_ATTEMPTS = 3  # GET only: first call + two retries
RETRY_SLEEP_S = 2.0  # multiplied by the attempt number
_sleep = time.sleep  # tests replace it


class GitLabReader(Protocol):
    """The subset of the API the context builder needs (fakes implement this in tests)."""

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any: ...

    def get_bytes(self, path: str) -> bytes: ...

    def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]: ...


def auth_headers(env: Mapping[str, str]) -> dict[str, str]:
    """Return the auth header for the first configured token, preferring Bearer tokens."""
    for name in BEARER_ENV_VARS:
        token = env.get(name, "").strip()
        if token:
            return {"Authorization": f"Bearer {token}"}
    job_token = env.get("CI_JOB_TOKEN", "").strip()
    if job_token:
        return {"JOB-TOKEN": job_token}
    return {}


def base_url_from_env(env: Mapping[str, str]) -> str:
    """Resolve the GitLab base URL (flow jobs filter CI_SERVER_URL; use GITLAB_BASE_URL)."""
    for name in ("GITLAB_BASE_URL", "DUO_WORKFLOW_GIT_HTTP_BASE_URL", "CI_SERVER_URL"):
        value = env.get(name, "").strip()
        if value:
            return value.rstrip("/")
    return DEFAULT_BASE_URL


def project_path(project: str | int) -> str:
    """Return the URL-encoded project reference for /projects/:id paths."""
    return quote(str(project), safe="")


class GitLabApi:
    """Synchronous GitLab client. One instance per CLI run; no global state."""

    def __init__(
        self,
        base_url: str,
        headers: Mapping[str, str],
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        retries: int = RETRY_ATTEMPTS,
    ) -> None:
        """Create a client for `base_url` with pre-resolved auth `headers`.

        `retries` is the number of attempts a GET gets after a transient failure (1 = none). Callers that poll
        under a time budget and retry on their own (the flow's steps) pass 1, so a slow API cannot multiply
        their waits past the budget (audit finding, 2026-10-19).
        """
        self._retries = max(1, int(retries))
        self._api = f"{base_url.rstrip('/')}/api/v4"
        self._graphql = f"{base_url.rstrip('/')}/api/graphql"
        self._client = httpx.Client(timeout=timeout, headers=dict(headers), transport=transport)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, retries: int = RETRY_ATTEMPTS) -> "GitLabApi":
        """Build a client from environment variables."""
        source = os.environ if env is None else env
        return cls(base_url_from_env(source), auth_headers(source), retries=retries)

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One API call; a GET is retried after a transient failure (timeout, reset, 429, 5xx), nothing else is.

        Seen live (2026-10-18/19): single ReadTimeouts on gitlab.com turned a verify or exit decision into a
        fail-closed "unavailable" although the next call would have answered. Only GET is idempotent here.
        """
        attempts = self._retries if method == "GET" else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._send(method, path, **kwargs)
            except GitLabError as exc:
                if attempt == attempts or not transient(exc):
                    raise
                _sleep(RETRY_SLEEP_S * attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, f"{self._api}/{path.lstrip('/')}", **kwargs)
        except httpx.HTTPError as exc:
            raise GitLabError(f"{method} {path}: transport error {type(exc).__name__}") from None
        if response.status_code >= 400:
            raise GitLabError(f"{method} {path}: HTTP {response.status_code}", response.status_code)
        return response

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET a JSON resource. List endpoints are followed through `x-next-page` for at most MAX_PAGES pages;
        `get_json_pages` tells whether the list was cut there."""
        return self.get_json_pages(path, params)[0]

    def get_json_pages(self, path: str, params: Mapping[str, Any] | None = None) -> tuple[Any, bool]:
        """(the resource, cut): `cut` is true when a list still had an `x-next-page` after MAX_PAGES pages, so a
        caller can tell a cut list from a complete one instead of reading it as complete (external audit,
        2026-10-20). Not a list: (the object, False)."""
        query = dict(params or {})
        response = self._request("GET", path, params=query)
        data = response.json()
        if not isinstance(data, list):
            return data, False
        items = list(data)
        pages = 1
        next_page = response.headers.get("x-next-page", "")
        while next_page and pages < MAX_PAGES:
            response = self._request("GET", path, params={**query, "page": next_page})
            items = [*items, *response.json()]
            next_page = response.headers.get("x-next-page", "")
            pages += 1
        return items, bool(next_page)

    def get_bytes(self, path: str) -> bytes:
        """GET a raw resource (job artifact file, repository file)."""
        return self._request("GET", path).content

    def post_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        """POST a JSON body and return the parsed JSON response."""
        return self._request("POST", path, json=dict(payload)).json()

    def put_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        """PUT a JSON body and return the parsed JSON response."""
        return self._request("PUT", path, json=dict(payload)).json()

    def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        """Run a GraphQL query; raises GitLabError on transport or GraphQL errors."""
        try:
            response = self._client.post(self._graphql, json={"query": query, "variables": dict(variables)})
        except httpx.HTTPError as exc:
            raise GitLabError(f"graphql: transport error {type(exc).__name__}") from None
        if response.status_code >= 400:
            raise GitLabError(f"graphql: HTTP {response.status_code}", response.status_code)
        body = response.json()
        if body.get("errors"):
            raise GitLabError("graphql: query returned errors")
        return body.get("data") or {}

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._client.close()
