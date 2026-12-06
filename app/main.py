"""Minimal task-board API used as the showcase target."""
import os
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

app = FastAPI(title="Task Board")

API_TOKEN = os.environ.get("TASKBOARD_TOKEN", "")

_TASKS: list[dict] = [
    {"id": i, "title": f"Task {i}", "done": i % 3 == 0} for i in range(1, 26)
]


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)


def require_token(authorization: str = Header(default="")) -> None:
    """Reject requests that do not carry the configured bearer token."""
    scheme, _, token = authorization.partition(" ")
    if not API_TOKEN or scheme.lower() != "bearer" or not secrets.compare_digest(token, API_TOKEN):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")


def paginate(items: list, page: int, per_page: int) -> list:
    """Return the 1-indexed `page` of `items`."""
    start = (page - 1) * per_page
    return items[start:start + per_page]


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/tasks", dependencies=[Depends(require_token)])
def list_tasks(page: int = 1, per_page: int = 10) -> dict:
    if page < 1 or not 1 <= per_page <= 100:
        raise HTTPException(status_code=422, detail="invalid pagination")
    return {"page": page, "items": paginate(_TASKS, page, per_page)}


@app.post("/tasks", status_code=201, dependencies=[Depends(require_token)])
def create_task(task: TaskIn) -> dict:
    new = {"id": max(t["id"] for t in _TASKS) + 1, "title": task.title, "done": False}
    _TASKS.append(new)
    return new
