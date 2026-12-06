"""Download the pinned model revision, then replace this process with uvicorn.

Weights are fetched at start into HF_HOME and are never copied into the image. A local model
directory (TURNIKE_MODEL_PATH, see server.settings) is used as is, without a download.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

from server.settings import Settings


def _download(model_id: str, revision: str) -> None:
    """Run `hf download --revision`. A non-zero status stops startup."""
    completed = subprocess.run(
        ["hf", "download", model_id, "--revision", revision],
        check=False,
    )
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def main() -> None:
    """Load settings (refusing an empty API key) and start the server."""
    cfg = Settings.from_env()
    if not Path(cfg.turnike_model).is_dir():
        _download(cfg.turnike_model, cfg.turnike_model_revision)
    os.execvp(
        "uvicorn",
        ["uvicorn", "server.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"],
    )


if __name__ == "__main__":
    main()
