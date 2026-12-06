"""Regression tests for packaging findings H7-H9."""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

import pytest

from server.model import load_karar_backend
from server.settings import DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION

ROOT = Path(__file__).parent.parent


def test_h7_image_pins_user_volume_and_revision() -> None:
    docker = (ROOT / "server" / "Dockerfile").read_text(encoding="utf-8")
    entry = (ROOT / "server" / "entrypoint.py").read_text(encoding="utf-8")
    requirements = (ROOT / "requirements-server.txt").read_text(encoding="utf-8")
    assert "|| true" not in docker
    assert "USER turnike" in docker
    assert 'VOLUME ["/cache"]' in docker
    assert "berkay123001" not in docker
    assert "--revision" in entry
    assert DEFAULT_MODEL_REVISION in (ROOT / "server" / "settings.py").read_text(encoding="utf-8")
    assert "RUN hf" not in docker
    for package in ("fastapi==", "uvicorn==", "transformers==5.", "torch==", "peft==", "torchao=="):
        assert package in requirements
    minor = int(requirements.split("transformers==5.", 1)[1].split(".", 1)[0])
    assert minor >= 17


def test_h8_fp8_is_passed_and_import_errors_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class Karar:
        def __init__(self, adapter: object, taban: object = None, device: object = None, fp8: bool = False) -> None:
            if adapter is not None and taban is None and captured.get("phase") == "missing":
                raise FileNotFoundError("adapter missing")
            captured["args"] = (adapter, taban, device, fp8)

        def sor(self, text: str, questions: dict) -> dict:
            return {}

    module = types.ModuleType("server.karar")
    module.Karar = Karar  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "server.karar", module)
    load_karar_backend("adapter-x", device="cpu", fp8=True)
    assert captured["args"] == ("adapter-x", None, "cpu", True)
    captured["phase"] = "missing"
    load_karar_backend("base-model", device="cpu", fp8=True)
    assert captured["args"] == (None, "base-model", "cpu", True)

    def explode(name: str) -> object:
        if name == "server.karar":
            raise ModuleNotFoundError("No module named 'torch'", name="torch")
        raise AssertionError(name)

    monkeypatch.setattr(importlib, "import_module", explode)
    with pytest.raises(ModuleNotFoundError):
        load_karar_backend("adapter-x", fp8=True)


def test_h8_missing_server_karar_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("karar")

    class Karar:
        def __init__(self, adapter: object, taban: object = None, device: object = None, fp8: bool = False) -> None:
            self.fp8 = fp8

        def sor(self, text: str, questions: dict) -> dict:
            return {}

    module.Karar = Karar  # type: ignore[attr-defined]

    def explode(name: str) -> object:
        if name == "server.karar":
            raise ModuleNotFoundError("No module named 'server.karar'", name="server.karar")
        if name == "karar":
            return module
        raise AssertionError(name)

    monkeypatch.setattr(importlib, "import_module", explode)
    backend = load_karar_backend("adapter-x", fp8=True)
    assert backend.fp8 is True


def test_h9_requirement_files_are_pinned() -> None:
    gate = (ROOT / "requirements-gate.txt").read_text(encoding="utf-8")
    server = (ROOT / "requirements-server.txt").read_text(encoding="utf-8")
    for name in ("pydantic==", "pyyaml==", "httpx==", "jinja2=="):
        assert name in gate
    assert "nvidia-ml-py==" in server
    assert "optional" in server
    assert DEFAULT_MODEL_ID == "berkay123001/turnike-jev-9b-fp8"
