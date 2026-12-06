import os

os.environ["TASKBOARD_TOKEN"] = "test-token"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
AUTH = {"Authorization": "Bearer test-token"}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_tasks_require_token():
    assert client.get("/tasks").status_code == 401
    assert client.get("/tasks", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_first_page_starts_at_task_1():
    body = client.get("/tasks?page=1&per_page=10", headers=AUTH).json()
    assert [t["id"] for t in body["items"]] == list(range(1, 11))
