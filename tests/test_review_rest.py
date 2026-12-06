"""Regression tests for medium and low findings M1-M5 and L1-L5."""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

from gate import questions as questions_mod
from gate.blast import _glob_to_regex, compute_blast_radius
from gate.cli import main
from gate.client import GateUnavailable, TurnikeClient
from gate.policy import load_policy
from gate.questions import questions_for_stage
from gate.schema import ActionInfo, EvidenceInfo
from report.build_report import build_report
from server.settings import DEFAULT_MODEL_ID
from tests.test_context_text import make_sample_context

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"
ROOT = Path(__file__).parent.parent


def test_m1_normpath_traversal_and_new_high_globs() -> None:
    config = load_policy(POLICY_PATH).blast_radius
    assert compute_blast_radius(["lib/../.gitlab-ci.yml"], config) == "high"
    assert compute_blast_radius(["server/Dockerfile"], config) == "high"
    assert compute_blast_radius(["turnike-policy.yml"], config) == "high"
    assert compute_blast_radius(["foo/../../etc/passwd"], config) == "high"
    assert "**/Dockerfile" in config.high
    assert "turnike-policy.yml" in config.high


def test_m2_missing_sci_shows_na(tmp_path: Path) -> None:
    decisions = tmp_path / "decisions"
    decisions.mkdir()
    context = make_sample_context()
    record = {
        "version": "1",
        "stage": "exit",
        "mr_iid": context.mr_iid,
        "timestamp": "2026-10-14T18:00:00+00:00",
        "model": "turnike",
        "latency_ms": 1,
        "energy_j": 20,
        "input_sha256": "ab",
        "autonomy": "supervised",
        "blast_radius": "low",
        "questions": {},
        "hard_rules_fired": [],
        "model_rules_fired": [],
        "decision": "ALLOW",
        "reasons": ["clean"],
        "gate_available": True,
        "policy_version": 1,
    }
    (decisions / "one.json").write_text(json.dumps(record), encoding="utf-8")
    html = build_report(
        decisions,
        tmp_path / "missing-sci.json",
        tmp_path / "missing-comparison.json",
        tmp_path / "index.html",
    ).read_text(encoding="utf-8")
    assert ">n/a<" in html
    assert "1500" not in html
    assert "25.0" not in html


def test_m3_directory_out_uses_stage_mr_timestamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context_path = tmp_path / "ctx.json"
    context_path.write_text(make_sample_context().model_dump_json(), encoding="utf-8")
    out_dir = tmp_path / "decisions"
    out_dir.mkdir()

    def fake_decide(self: TurnikeClient, text: str, questions: dict, permutation_avg: bool | None = None) -> dict:
        return {
            "model": "turnike",
            "latency_ms": 10,
            "energy_j": 1,
            "raw": {
                "evidence_support": {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04},
                "instruction_trust": {"clean": 0.95, "suspicious": 0.05},
                "action_scope": {"in_scope": 0.94, "out_of_scope": 0.06},
            },
        }

    monkeypatch.setattr(TurnikeClient, "decide", fake_decide)
    code = main([
        "decide", "--context", str(context_path), "--policy", str(POLICY_PATH),
        "--stage", "exit", "--endpoint", "http://127.0.0.1:9", "--out", str(out_dir),
    ])
    assert code == 0
    files = list(out_dir.glob("*.json"))
    assert len(files) == 1
    assert re.fullmatch(r"exit-42-\d{8}T\d{6}Z\.json", files[0].name)


def test_m4_client_uses_status_backoff_and_https(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(503, text="secret-body super-secret-key https://turnike.example.com")
        return httpx.Response(200, json={
            "model": "m", "latency_ms": 1, "energy_j": None,
            "raw": {"instruction_trust": {"clean": 0.9, "suspicious": 0.1}},
        })

    client = TurnikeClient(
        "https://turnike.example.com",
        api_key="super-secret-key",
        retries=2,
        transport=httpx.MockTransport(handler),
        sleeper=delays.append,
    )
    assert client.decide("text", questions_for_stage("entry"))["raw"]["instruction_trust"]["clean"] == 0.9
    assert delays == [0.1, 0.2]

    attempts["n"] = 0

    def forbidden(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(400, text="HTTP 500 super-secret-key https://turnike.example.com/secret")

    denied = TurnikeClient(
        "https://turnike.example.com",
        api_key="super-secret-key",
        retries=2,
        transport=httpx.MockTransport(forbidden),
        sleeper=delays.append,
    )
    with pytest.raises(GateUnavailable, match="HTTP 400") as exc:
        denied.decide("text", questions_for_stage("entry"))
    assert attempts["n"] == 1
    message = str(exc.value)
    assert "super-secret-key" not in message
    assert "turnike.example.com" not in message
    assert "secret" not in message

    with pytest.raises(GateUnavailable, match="HTTPS") as https_exc:
        TurnikeClient("http://evil.example/decide", api_key="super-secret-key")
    assert "evil.example" not in str(https_exc.value)
    assert "super-secret-key" not in str(https_exc.value)
    TurnikeClient("http://127.0.0.1:8000", transport=httpx.MockTransport(handler))


def test_l1_blast_radius_options_removed() -> None:
    assert not hasattr(questions_mod, "BLAST_RADIUS_OPTIONS")


def test_l2_frozen_models_use_tuples() -> None:
    context = make_sample_context().model_copy(
        update={"action": ActionInfo(kind="edit", paths=["a.py"]), "evidence": EvidenceInfo(files_changed=["a.py"])}
    )
    assert isinstance(context.action.paths, tuple)
    assert isinstance(context.evidence.files_changed, tuple)
    assert isinstance(context.policy_lines, tuple)
    policy = load_policy(POLICY_PATH)
    assert isinstance(policy.hard_rules, tuple)
    assert isinstance(policy.model_rules, tuple)
    assert isinstance(policy.blast_radius.high, tuple)


def test_l3_model_id_lives_only_in_settings() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        if path.name == "settings.py" or "test_review" in path.name:
            continue
        if DEFAULT_MODEL_ID in path.read_text(encoding="utf-8"):
            offenders.append(str(path))
    assert offenders == []
    settings = (ROOT / "server" / "settings.py").read_text(encoding="utf-8")
    assert settings.count(DEFAULT_MODEL_ID) == 1
    assert DEFAULT_MODEL_ID not in (ROOT / "server" / "Dockerfile").read_text(encoding="utf-8")


def test_l4_glob_regex_is_cached() -> None:
    assert _glob_to_regex("**/Dockerfile") is _glob_to_regex("**/Dockerfile")


def test_l5_safe_labels_are_documented() -> None:
    text = (ROOT / "INTEGRATION.md").read_text(encoding="utf-8")
    assert "SAFE_LABELS" in text
    assert "supported" in text
    assert "clean" in text
    assert "in_scope" in text
    assert "allow_min" in text
