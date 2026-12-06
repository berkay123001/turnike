"""gate/gitlab_api.py: a GET survives a transient failure; nothing else is retried."""
import httpx
import pytest

from gate import gitlab_api
from gate.gitlab_api import GitLabApi, GitLabError


def _client(handler) -> GitLabApi:
    return GitLabApi("https://gitlab.example", {}, transport=httpx.MockTransport(handler))


@pytest.fixture
def no_sleep(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(gitlab_api, "_sleep", waits.append)
    return waits


def test_get_is_retried_after_a_read_timeout(no_sleep) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"ok": True})

    assert _client(handler).get_json("projects/1") == {"ok": True}
    assert calls == ["GET", "GET"] and no_sleep == [gitlab_api.RETRY_SLEEP_S]


def test_get_is_retried_after_a_503_then_gives_up(no_sleep) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    with pytest.raises(GitLabError) as info:
        _client(handler).get_json("projects/1")
    assert info.value.status == 503 and len(calls) == gitlab_api.RETRY_ATTEMPTS
    assert no_sleep == [gitlab_api.RETRY_SLEEP_S * n for n in range(1, gitlab_api.RETRY_ATTEMPTS)]


def test_a_404_is_a_verdict_not_a_retry(no_sleep) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    with pytest.raises(GitLabError):
        _client(handler).get_json("projects/1")
    assert len(calls) == 1 and no_sleep == []


def test_post_is_never_retried(no_sleep) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(GitLabError):
        _client(handler).post_json("projects/1/notes", {"body": "x"})
    assert len(calls) == 1 and no_sleep == []


def test_a_client_built_with_retries_1_never_repeats_a_get(no_sleep) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    client = GitLabApi("https://gitlab.example", {}, transport=httpx.MockTransport(handler), retries=1)
    with pytest.raises(GitLabError):
        client.get_json("projects/1")
    assert len(calls) == 1 and no_sleep == []

