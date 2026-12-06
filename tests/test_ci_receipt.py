"""gate/ci_receipt.py: the CI gate job posts one guarded receipt and never fails the job."""
from __future__ import annotations

from pathlib import Path

from gate import ci_receipt
from gate.gitlab_api import GitLabError
from tests.gitlab_fakes import FakeGitLab

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "tests" / "fixtures" / "sample_decisions"
POLICY = str(ROOT / "turnike-policy.yml")


def _args(record: str, out: Path) -> list[str]:
    return [str(SAMPLES / record), "--policy", POLICY, "--project", "87538697", "--mr", "7",
            "--pipeline", "123", "--out", str(out)]


def test_posts_design_receipt_once(tmp_path: Path) -> None:
    api = FakeGitLab({})
    out = tmp_path / "receipt.md"
    assert ci_receipt.main(_args("entry-102-20261014T180500Z.json", out), api=api) == 0
    assert len(api.posts) == 1
    path, payload = api.posts[0]
    assert path == "projects/87538697/merge_requests/7/notes"
    assert payload["body"] == out.read_text(encoding="utf-8")
    assert "<!-- turnike-receipt stage=entry pipeline=123 -->" in payload["body"]
    assert not any(line.lstrip().startswith("/") for line in payload["body"].splitlines())


def test_no_post_only_renders(tmp_path: Path) -> None:
    api = FakeGitLab({})
    out = tmp_path / "receipt.md"
    assert ci_receipt.main([*_args("exit-101-20261014T180100Z.json", out), "--no-post"], api=api) == 0
    assert api.posts == [] and out.read_text(encoding="utf-8").strip()


def test_post_failure_never_fails_the_job(tmp_path: Path, capsys) -> None:
    class Refusing(FakeGitLab):
        def post_json(self, path, payload):
            raise GitLabError("POST notes: HTTP 403", 403)

    assert ci_receipt.main(_args("exit-105-20261014T182000Z.json", tmp_path / "r.md"), api=Refusing({})) == 0
    assert "receipt not posted" in capsys.readouterr().err


def test_design_failure_falls_back_to_default(monkeypatch) -> None:
    from gate.schema import DecisionRecord

    record = DecisionRecord.model_validate_json((SAMPLES / "exit-104-20261014T181500Z.json").read_text(encoding="utf-8"))
    calls = []

    def fake_render(rec, design=False, **kwargs):
        calls.append(design)
        if design:
            raise KeyError("boom")
        return "default note"

    monkeypatch.setattr(ci_receipt, "render_note", fake_render)
    body = ci_receipt.render_receipt(record, None, POLICY, "9")
    assert calls == [True, False] and body.startswith("default note")


def test_receipt_ids_are_shared_with_pages(tmp_path: Path) -> None:
    assert ci_receipt.receipt_id("entry", "2948613721") == "E3721"
    assert ci_receipt.receipt_id("exit", 2948613721) == "X3721"
    assert ci_receipt.receipt_id("entry", None) is None
    assert ci_receipt.ids_from_record_name("decisions/exit-3-2948613721.json") == ("X3721", 2948613721)
    assert ci_receipt.ids_from_record_name("entry-3-2948613721.provenance.json") is None
    out = tmp_path / "r.md"
    ci_receipt.main([*_args("entry-102-20261014T180500Z.json", out), "--no-post"], api=FakeGitLab({}))
    assert "No. E0123" in out.read_text(encoding="utf-8")
