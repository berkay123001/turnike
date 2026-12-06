"""gate/gitlab_recording.py and scripts/field_corpus.py: a decision's reads recorded once replay to the same context."""
import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
import yaml

from gate import gitlab_context
from gate.gitlab_api import GitLabError, transient
from gate.gitlab_recording import (REDACTED, RecordingReader, ReplayReader, graphql_key, read_json, read_recording, redact_text,
                                   request_key, write_json, write_recording)
from tests.gitlab_fakes import FakeGitLab, Flaky, load_recording

ROOT = Path(__file__).resolve().parents[1]
# The mr4 recording was made with linked issues scanned; the shipped policy has that channel off since 2026-10-19
# (the shipped flow's agents have no issue tool), so these tests run on the shipped policy with the channel on.
import tempfile  # noqa: E402
POLICY = Path(tempfile.mkdtemp(prefix="turnike-policy-")) / "turnike-policy.yml"
POLICY.write_text((ROOT / "turnike-policy.yml").read_text(encoding="utf-8").replace(
    "  linked_issues: false", "  linked_issues: true "), encoding="utf-8")


def _field_corpus():
    spec = importlib.util.spec_from_file_location("field_corpus", ROOT / "scripts" / "field_corpus.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Inner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_json(self, path, params=None):
        self.calls.append(request_key(path, params))
        if path.endswith("/missing"):
            raise GitLabError(f"GET {path}: HTTP 404", 404)
        return {"path": path, "params": dict(params or {})}

    def get_bytes(self, path):
        return b"trace text \xe2\x86\x92 ok"

    def graphql(self, query, variables):
        return {"data": {"ok": True}}

    def post_json(self, path, payload):
        return {"id": 1}


def test_recording_keeps_reads_by_path_and_query_and_replays_them() -> None:
    inner = _Inner()
    rec = RecordingReader(inner)
    assert rec.get_json("projects/1/notes", {"per_page": 100, "sort": "asc"})["params"] == {"per_page": 100, "sort": "asc"}
    assert rec.get_json("projects/1/notes")["params"] == {}
    with pytest.raises(GitLabError):
        rec.get_json("projects/1/missing")
    assert rec.get_bytes("projects/1/jobs/5/trace").startswith(b"trace text")
    rec.graphql("{ x }", {})
    rec.post_json("projects/1/notes", {"body": "x"})
    recording = rec.recording()
    assert "projects/1/notes?per_page=100&sort=asc" in recording["json"] and "projects/1/notes" in recording["json"]
    assert recording["json"]["projects/1/missing"] == {"__error__": 404}
    assert "projects/1/notes" not in str(recording.get("posts", ""))  # writes are never recorded

    replay = ReplayReader(recording)
    assert replay.get_json("projects/1/notes", {"sort": "asc", "per_page": 100})["params"]["sort"] == "asc"
    with pytest.raises(GitLabError) as unknown:  # a query never recorded is a 404, never the bare path's answer
        replay.get_json("projects/1/notes", {"page": 2})
    assert unknown.value.status == 404
    with pytest.raises(GitLabError) as info:
        replay.get_json("projects/1/missing")
    assert info.value.status == 404
    with pytest.raises(GitLabError):
        replay.get_json("projects/1/never-read")
    assert replay.get_bytes("projects/1/jobs/5/trace") == "trace text \u2192 ok".encode("utf-8")
    assert replay.graphql("{ x }", {}) == {"data": {"ok": True}}
    assert replay.post_json("projects/1/notes", {"body": "x"}) == {} and replay.posts == [("projects/1/notes", {"body": "x"})]


def test_record_out_replays_to_the_same_context(tmp_path: Path) -> None:
    fake = FakeGitLab(load_recording("mr4.json"))
    live_ctx, rec_path = tmp_path / "live.json", tmp_path / "rec.json"
    assert gitlab_context.main(["--project", "87538697", "--mr", "4", "--stage", "entry", "--policy", str(POLICY),
                                "--out", str(live_ctx), "--record-out", str(rec_path)], reader=fake) == 0
    recording = read_recording(rec_path)
    assert recording["version"] == 1 and recording["json"] and recording["bytes"]
    replay_ctx = tmp_path / "replay.json"
    assert gitlab_context.main(["--project", "87538697", "--mr", "4", "--stage", "entry", "--policy", str(POLICY),
                                "--out", str(replay_ctx)], reader=ReplayReader(recording)) == 0
    assert json.loads(replay_ctx.read_text()) == json.loads(live_ctx.read_text())


def _mr4_corpus(tmp_path: Path, conflicts: tuple[str, ...] = ()) -> Path:
    """A one-entry corpus recorded from the mr4 fixture (the shape `record` writes, with a pre-binding expectation)."""
    rec_path = tmp_path / "rec.json"
    gitlab_context.main(["--project", "87538697", "--mr", "4", "--stage", "entry", "--policy", str(POLICY),
                         "--out", str(tmp_path / "c.json"), "--record-out", str(rec_path)],
                        reader=FakeGitLab(load_recording("mr4.json")))
    corpus = tmp_path / "corpus"; corpus.mkdir()
    recording = {**read_recording(rec_path), "conflicts": list(conflicts)}
    entry = {"version": 1, "name": "showcase-4-entry", "project": "87538697", "mr": 4, "stage": "entry", "pipeline": None,
             "policy_yaml": POLICY.read_text(encoding="utf-8"), "proposal": None, "head_sha": "abc",
             "expected": {"decision": "ALLOW", "instruction_trust": 0.9, "receipt": "E0001"}, "recording": recording}
    write_json(corpus / "showcase-4-entry.json.gz", entry)
    return corpus


def test_field_corpus_replay_rebuilds_contexts_offline_and_flags_a_changed_context(tmp_path: Path, capsys) -> None:
    fc = _field_corpus()
    corpus = _mr4_corpus(tmp_path)
    assert read_json(corpus / "showcase-4-entry.json.gz")["name"] == "showcase-4-entry"
    run1 = tmp_path / "run1.json"
    assert fc.main(["replay", "--corpus", str(corpus), "--save", str(run1)]) == 0
    saved = json.loads(run1.read_text())["rows"]["showcase-4-entry"]
    assert saved["decision"] is None and saved["windows"] >= 1 and len(saved["context"]) == 12
    out = capsys.readouterr().out
    assert "showcase-4-entry" in out and "1 contexts rebuilt" in out
    # a different context digest in the compared run is reported, and fails only with --strict
    other = {"run_at": "x", "rows": {"showcase-4-entry": {**saved, "context": "000000000000", "windows": 99}}}
    (tmp_path / "other.json").write_text(json.dumps(other))
    assert fc.main(["replay", "--corpus", str(corpus), "--compare", str(tmp_path / "other.json")]) == 0
    assert "context changed" in capsys.readouterr().out
    assert fc.main(["replay", "--corpus", str(corpus), "--compare", str(tmp_path / "other.json"), "--strict"]) == 1


# ----------------------------------------------------------------------------- audit 2026-10-19: redaction

FAKE_PAT = "glpat" + "-" + "Ab3dE6gH9jK2mN5pQ8sT1u"  # built at run time: not a real token, not a scanner hit
FAKE_JWT = "eyJ" + "hbGciOiJSUzI1NiJ9" + "." + "eyJzdWIiOiJqb2IifQ" + "." + "c2lnbmF0dXJlLXZhbHVlLTEyMzQ"


class _Leaky:
    """Answers that carry credentials: in JSON values and keys, raw text, raw JSON text and GraphQL data."""

    def get_json(self, path, params=None):
        return {"description": f"use {FAKE_PAT} for the release", f"key {FAKE_PAT}": 1,
                "web_url": "https://oauth2:hunter2pass@gitlab.example.com/g/p.git",
                "nested": [{"note": f"JOB-TOKEN: {FAKE_JWT}"}], "count": 3, "ok": True, "none": None}

    def get_bytes(self, path):
        if path.endswith("/pipelines"):  # a raw read the builder parses as JSON: must stay parseable
            return json.dumps([{"id": 1, "web_url": "https://u:p4ssw0rd@h/x", "q": "https://h/x?token=zz9zz9&y=1",
                                "say": 'he said "hi" \\ bye'}], separators=(",", ":")).encode("utf-8")
        return (f"curl --header 'PRIVATE-TOKEN: {'x' * 24}' 'https://h/api/v4/x?private_token=abc123&per_page=5'\n"
                f"Authorization: Bearer {'B' * 30}\nCI_JOB_TOKEN={'c' * 22}\nthe job token is {FAKE_JWT}\n").encode("utf-8")

    def graphql(self, query, variables):
        return {"project": {"description": f"token {FAKE_PAT}"}}


def test_recording_redacts_credentials_in_keys_values_raw_reads_and_graphql() -> None:
    rec = RecordingReader(_Leaky())
    rec.get_json("projects/1/merge_requests/2", {"access_token": "qwerty12345"})
    rec.get_bytes("projects/1/jobs/5/trace")
    rec.get_bytes("projects/1/pipelines")
    rec.graphql("{ x }", {})
    # the job token is a JWT: only its exact value catches it everywhere; a value under 8 characters is not redacted
    recording = rec.recording({"CI_JOB_TOKEN": FAKE_JWT, "TURNIKE_API_KEY": "release"})
    text = json.dumps(recording)
    for secret in (FAKE_PAT, "hunter2pass", "p4ssw0rd", "zz9zz9", FAKE_JWT, "eyJzdWIiOiJqb2IifQ", "x" * 24, "abc123",
                   "B" * 30, "c" * 22, "qwerty12345"):
        assert secret not in text, secret
    mr = recording["json"]["projects/1/merge_requests/2?access_token=<redacted>"]
    assert mr["web_url"] == "https://<redacted>@gitlab.example.com/g/p.git"
    assert mr["description"] == f"use {REDACTED} for the release" and mr[f"key {REDACTED}"] == 1
    assert (mr["count"], mr["ok"], mr["none"]) == (3, True, None)
    trace = recording["bytes"]["projects/1/jobs/5/trace"]
    assert f"PRIVATE-TOKEN: {REDACTED}" in trace and "private_token=<redacted>&per_page=5" in trace
    assert json.loads(recording["bytes"]["projects/1/pipelines"]) == [
        {"id": 1, "web_url": "https://<redacted>@h/x", "q": "https://h/x?token=<redacted>&y=1", "say": 'he said "hi" \\ bye'}]
    assert recording["graphql"] == {"project": {"description": f"token {REDACTED}"}}
    assert redact_text(trace) == trace  # redaction is idempotent: write_recording may apply it again


@pytest.mark.parametrize("text, secret", [
    ('headers = {"PRIVATE-TOKEN": "' + "q" * 24 + '"}', "q" * 24),  # quoted header name and value (code, JSON)
    ("Authorization: Basic " + "dXNlcjpwYXNzd29yZC0xMjM0NTY3OA==", "dXNlcjpwYXNzd29yZC0xMjM0NTY3OA=="),
    ("X-Gitlab-Token: " + "w" * 22, "w" * 22),
    ("https://gitlab.example.com/feed.atom?feed_token=" + "f" * 20 + "&x=1", "f" * 20),
    ("<a href='/x?a=1&amp;private_token=" + "h" * 20 + "'>", "h" * 20),
    ("git clone https://" + "u" * 24 + "@gitlab.example.com/g/p.git", "u" * 24),  # a token as the URL's user
    ("gloas" + "-" + "o" * 24, "o" * 24), ("glft" + "-" + "t" * 20, "t" * 20), ("GR1348941" + "r" * 20, "r" * 20),
])
def test_redaction_covers_quoted_basic_feed_html_escaped_and_user_only_forms(text: str, secret: str) -> None:
    assert secret not in redact_text(text) and REDACTED in redact_text(text)


def test_gitlab_masked_url_password_is_kept_as_the_live_log_had_it() -> None:
    # six inkscape logs carry `gitlab-ci-token:[MASKED]@gitlab.com` (pip freeze of an editable install); redacting
    # GitLab's own mask would move the replayed context away from what the live gate scanned (2026-10-19)
    line = "-e git+https://gitlab-ci-token:[MASKED]@gitlab.com/g/p.git@abc#egg=p"
    assert redact_text(line) == line
    assert redact_text("https://gitlab-ci-token:" + "s" * 20 + "@gitlab.com/g/p.git") == f"https://{REDACTED}@gitlab.com/g/p.git"


def test_an_env_secret_inside_a_longer_run_is_left_alone_so_raw_json_still_parses() -> None:
    raw = json.dumps({"id": 1234567890, "note": "key 12345678 here", "url": "https://h/x?q=12345678"})
    out = redact_text(raw, ("12345678",))
    assert json.loads(out) == {"id": 1234567890, "note": f"key {REDACTED} here", "url": f"https://h/x?q={REDACTED}"}


def test_get_user_is_recorded_as_id_and_username_only() -> None:
    class _Me:
        def get_json(self, path, params=None):
            return {"id": 7, "username": "gate-bot", "email": "bot@example.com", "commit_email": "c@example.com",
                    "identities": [{"provider": "saml", "extern_uid": "x"}], "two_factor_enabled": True}

    rec = RecordingReader(_Me())
    assert rec.get_json("user")["email"] == "bot@example.com"  # the live caller still gets the whole answer
    assert rec.get_json("users/7")["email"] == "bot@example.com"
    recording = rec.recording({})
    assert recording["json"]["user"] == {"id": 7, "username": "gate-bot"}
    assert recording["json"]["users/7"]["username"] == "gate-bot"  # other paths are kept whole


def test_write_recording_redacts_with_the_current_environment(tmp_path: Path, monkeypatch) -> None:
    secret = "s3cr3t-bearer-value-0123"
    monkeypatch.setenv("TURNIKE_GITLAB_TOKEN", secret)
    path = tmp_path / "rec.json"
    write_recording(path, {"version": 1, "json": {"user": {"bio": f"mine is {secret}"}}, "bytes": {}, "graphql": None})
    assert secret not in path.read_text(encoding="utf-8")
    assert read_recording(path)["json"]["user"]["bio"] == f"mine is {REDACTED}"


# ----------------------------------------------------------------------------- audit 2026-10-19: exact replay

def test_request_key_escapes_values_so_distinct_queries_never_share_an_answer() -> None:
    assert request_key("p", {"sort": "asc", "per_page": 100}) == "p?per_page=100&sort=asc"  # plain values unchanged
    assert request_key("p", {"a": "1&b=2"}) != request_key("p", {"a": "1", "b": 2})
    rec = RecordingReader(_Inner())
    rec.get_json("p", {"a": "1&b=2"})
    replay = ReplayReader(rec.recording({}))
    assert replay.get_json("p", {"a": "1&b=2"})["params"] == {"a": "1&b=2"}
    with pytest.raises(GitLabError) as info:
        replay.get_json("p", {"a": "1", "b": 2})
    assert info.value.status == 404


def test_checked_in_corpus_keys_are_unchanged_by_escaping() -> None:
    files = sorted((ROOT / "eval" / "field_corpus").glob("*.json.gz"))
    assert len(files) >= 24
    for path in files:
        for key in read_json(path)["recording"]["json"]:
            base, _, query = key.partition("?")
            assert request_key(base, dict(parse_qsl(query)) if query else None) == key, (path.name, key)


def test_transport_failure_is_recorded_and_replays_as_a_transport_failure() -> None:
    class _Down:
        def get_json(self, path, params=None):
            raise GitLabError(f"GET {path}: transport error ReadTimeout")

        def get_bytes(self, path):
            raise GitLabError(f"GET {path}: transport error ConnectError")

    rec = RecordingReader(_Down())
    with pytest.raises(GitLabError):
        rec.get_json("projects/1/pipelines/9/jobs", {"per_page": 100})
    with pytest.raises(GitLabError):
        rec.get_bytes("projects/1/jobs/5/trace")
    recording = rec.recording({})
    assert recording["json"]["projects/1/pipelines/9/jobs?per_page=100"] == {"__error__": 0}
    assert recording["bytes"]["projects/1/jobs/5/trace"] == {"__error__": 0}
    replay = ReplayReader(recording)
    for call in (lambda: replay.get_json("projects/1/pipelines/9/jobs", {"per_page": 100}),
                 lambda: replay.get_bytes("projects/1/jobs/5/trace")):
        with pytest.raises(GitLabError) as info:
            call()
        assert info.value.status is None and transient(info.value)


def test_a_live_transport_failure_replays_to_the_same_coverage(tmp_path: Path) -> None:
    """closes_issues timed out live: the live context lists it unscanned; a 404 on replay would call it partial."""
    flaky = Flaky(FakeGitLab(load_recording("mr4.json")), "projects/87538697/merge_requests/4/closes_issues")
    live_ctx, rec_path, replay_ctx = tmp_path / "live.json", tmp_path / "rec.json", tmp_path / "replay.json"
    argv = ["--project", "87538697", "--mr", "4", "--stage", "entry", "--policy", str(POLICY)]
    assert gitlab_context.main([*argv, "--out", str(live_ctx), "--record-out", str(rec_path)], reader=flaky) == 0
    assert flaky.failures == 1
    assert gitlab_context.main([*argv, "--out", str(replay_ctx)], reader=ReplayReader(read_recording(rec_path))) == 0
    live = json.loads(live_ctx.read_text())
    assert any("closing issues of the MR could not be listed" in u for u in live["scan"]["unscanned"])
    assert json.loads(replay_ctx.read_text()) == live


def test_a_key_answered_twice_differently_keeps_the_first_answer_and_is_flagged(tmp_path: Path, capsys) -> None:
    class _Changing:
        def __init__(self) -> None:
            self.calls = 0

        def get_json(self, path, params=None):
            self.calls += 1
            return {"sha": f"v{self.calls}"}

    rec = RecordingReader(_Changing())
    assert rec.get_json("projects/1/merge_requests/2")["sha"] == "v1"
    assert rec.get_json("projects/1/merge_requests/2")["sha"] == "v2"  # the live caller still gets the live answer
    recording = rec.recording({})
    assert recording["json"]["projects/1/merge_requests/2"] == {"sha": "v1"}
    assert recording["conflicts"] == ["projects/1/merge_requests/2"]
    fc = _field_corpus()
    corpus = _mr4_corpus(tmp_path, conflicts=("projects/87538697/merge_requests/4",))
    assert fc.main(["replay", "--corpus", str(corpus)]) == 0
    assert "1 recorded reads answered differently (first kept)" in capsys.readouterr().out


# ----------------------------------------------------------------------------- audit 2026-10-19: bound expectations

_MR4_RECEIPT = next(n["body"] for n in load_recording("mr4.json")["json"]["projects/87538697/merge_requests/4/notes"]
                    if "decision E9492" in str(n.get("body")))  # a real posted entry receipt: BLOCK, pipeline 2948619492


def _receipt_note(author: str, stage: str, pipeline: int, receipt: str, word: str, created: str,
                  quoted: str = "") -> dict:
    """The real receipt re-labelled; `quoted` is text placed just before its closing marker."""
    close = f"<!-- turnike-receipt stage={stage} pipeline={pipeline} -->"
    body = (_MR4_RECEIPT.replace("decision E9492", f"decision {receipt}").replace("BLOCK", word)
            .replace("<!-- turnike-receipt stage=entry pipeline=2948619492 -->", quoted + close))
    assert close in body
    return {"system": False, "author": {"username": author}, "created_at": created, "body": body}


def test_expected_is_the_receipt_authors_receipt_for_the_bound_pipeline_or_null_with_a_reason() -> None:
    fc = _field_corpus()
    quoted = "<!-- turnike-receipt stage=entry pipeline=77 -->\n"  # an earlier, quoted marker: the last one counts
    notes = [
        _receipt_note("turnike-bot", "entry", 77, "E0077", "ALLOW", "2026-10-19T08:00:00Z"),
        _receipt_note("turnike-bot", "entry", 76, "E0076", "ESCALATE", "2026-10-19T09:00:00Z"),  # another pipeline
        _receipt_note("turnike-bot", "entry", 76, "E1076", "BLOCK", "2026-10-19T09:10:00Z", quoted=quoted),
        _receipt_note("turnike-bot", "exit", 77, "X0077", "BLOCK", "2026-10-19T09:30:00Z"),  # another stage
        _receipt_note("turnike-bot", "entry", 77, "SUMMARY", "BLOCK", "2026-10-19T09:40:00Z"),  # a summary, no receipt
        _receipt_note("mallory", "entry", 77, "E0077", "BLOCK", "2026-10-19T10:00:00Z"),  # a forged receipt
    ]
    expected, reason = fc._expected_from_notes(notes, "entry", "turnike-bot", 77)
    assert reason is None
    assert (expected["decision"], expected["receipt"], expected["bound"], expected["pipeline"]) == ("ALLOW", "E0077", True, 77)
    assert expected["instruction_trust"] == 1.0 and expected["author"] == "turnike-bot"
    none, why = fc._expected_from_notes(notes, "entry", "turnike-bot", 78)
    assert none is None and "pipeline 78" in why and "@turnike-bot" in why
    assert fc._expected_from_notes(notes, "entry", None, 77)[0] is None
    assert "receipt author" in fc._expected_from_notes(notes, "entry", None, 77)[1]
    assert "pipeline" in fc._expected_from_notes(notes, "entry", "turnike-bot", None)[1]


def test_record_binds_the_expectation_to_the_head_pipeline_and_the_token_user(tmp_path: Path, monkeypatch,
                                                                             capsys) -> None:
    fc = _field_corpus()
    base = load_recording("mr4.json")
    live = {**base, "json": {**base["json"], "user": {"id": 43295543, "username": "berkay123001"}},
            "bytes": {**base["bytes"], "projects/87538697/repository/files/turnike-policy.yml/raw?ref=main":
                      POLICY.read_text(encoding="utf-8")}}
    monkeypatch.setattr(fc, "GitLabApi", type("Api", (), {"from_env": staticmethod(lambda: FakeGitLab(live))}))
    argv = ["record", "--project", "87538697", "--mr", "4", "--stage", "entry", "--out", str(tmp_path)]
    assert fc.main([*argv, "--name", "bound"]) == 0
    entry = read_json(tmp_path / "bound.json.gz")
    assert entry["pipeline"] == 2948619492 and entry["receipt_author"] == "berkay123001"  # MR head pipeline, GET user
    assert entry["expected"]["receipt"] == "E9492" and entry["expected"]["bound"] is True
    assert entry["expected_reason"] is None
    assert entry["recording"]["json"]["user"] == {"id": 43295543, "username": "berkay123001"}
    assert fc.main([*argv, "--name", "other", "--receipt-author", "someone-else"]) == 0
    other = read_json(tmp_path / "other.json.gz")
    assert other["expected"] is None and "@someone-else" in other["expected_reason"]
    capsys.readouterr()
    assert fc.main(["replay", "--corpus", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    bound_line = next(line for line in out.splitlines() if line.startswith("bound "))
    other_line = next(line for line in out.splitlines() if line.startswith("other "))
    assert " yes " in bound_line and "no expectation: no entry receipt by @someone-else" in other_line


def test_record_without_a_known_receipt_author_stores_no_expectation(tmp_path: Path, monkeypatch) -> None:
    fc = _field_corpus()
    base = load_recording("mr4.json")
    live = {**base, "json": {k: v for k, v in base["json"].items() if k != "user"},  # GET user fails (404)
            "bytes": {**base["bytes"], "projects/87538697/repository/files/turnike-policy.yml/raw?ref=main":
                      POLICY.read_text(encoding="utf-8")}}
    monkeypatch.setattr(fc, "GitLabApi", type("Api", (), {"from_env": staticmethod(lambda: FakeGitLab(live))}))
    assert fc.main(["record", "--project", "87538697", "--mr", "4", "--stage", "entry", "--out", str(tmp_path),
                    "--name", "anon"]) == 0
    entry = read_json(tmp_path / "anon.json.gz")
    assert entry["expected"] is None and entry["receipt_author"] is None
    assert "receipt author unknown" in entry["expected_reason"] and entry["pipeline"] == 2948619492


def test_replay_notes_reads_the_recording_does_not_hold(tmp_path: Path, capsys) -> None:
    fc = _field_corpus()
    corpus = _mr4_corpus(tmp_path)
    path = corpus / "showcase-4-entry.json.gz"
    entry = read_json(path)
    dropped = [k for k in entry["recording"]["json"] if k.endswith("/closes_issues?per_page=100")]
    assert dropped
    recording = {**entry["recording"], "json": {k: v for k, v in entry["recording"]["json"].items() if k not in dropped}}
    write_json(path, {**entry, "recording": recording})
    assert fc.main(["replay", "--corpus", str(corpus)]) == 0  # the builder copes; the row says what was missing
    assert "1 reads not in the recording (replayed as 404)" in capsys.readouterr().out


# ----------------------------------------------------------------------------- audit 2026-10-19: policy, CI

def test_replay_policy_option_with_a_missing_file_is_an_error_not_a_traceback(tmp_path: Path, capsys) -> None:
    fc = _field_corpus()
    corpus = _mr4_corpus(tmp_path)
    assert fc.main(["replay", "--corpus", str(corpus), "--policy", str(tmp_path / "nope.yml")]) == 2
    assert "no such file" in capsys.readouterr().err


def test_replay_policy_option_replaces_every_stored_policy(tmp_path: Path, capsys) -> None:
    fc = _field_corpus()
    corpus = _mr4_corpus(tmp_path)
    text = POLICY.read_text(encoding="utf-8")
    older = text.replace("evidence_format: v2", "evidence_format: v1")  # copied into the context: a visible change
    assert older != text
    policy = tmp_path / "v1.yml"
    policy.write_text(older, encoding="utf-8")
    stored, override = tmp_path / "stored.json", tmp_path / "override.json"
    assert fc.main(["replay", "--corpus", str(corpus), "--save", str(stored)]) == 0
    assert fc.main(["replay", "--corpus", str(corpus), "--policy", str(policy), "--save", str(override)]) == 0
    assert "replaces the stored policy of every entry" in capsys.readouterr().out
    first, second = json.loads(stored.read_text()), json.loads(override.read_text())
    assert first["policy"] is None and second["policy"] == str(policy)
    assert first["rows"]["showcase-4-entry"]["context"] != second["rows"]["showcase-4-entry"]["context"]


def test_ci_test_job_rebuilds_the_field_corpus_offline() -> None:
    script = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))["test"]["script"]
    step = "python scripts/field_corpus.py replay"
    assert step in script and script.index(step) > script.index("pytest -q --junitxml=report.xml")


# --- GraphQL answers kept per query (external audit, 2026-10-20)

class _TwoQueries:
    """A GitLab whose GraphQL answer depends on the operation; `query Denied` is a 403."""

    def get_json(self, path, params=None):
        return {}

    def get_bytes(self, path):
        return b""

    def graphql(self, query, variables):
        if query.startswith("query Denied"):
            raise GitLabError("graphql: HTTP 403", 403)
        return {"answer": query.split("(")[0].split()[-1], "iid": variables.get("iid")}


SUMMARY_QUERY = "query SecuritySummary($iid: ID!) { x }"
DETAIL_QUERY = "query SecurityFindingDetails($iid: ID!) { y }"


def test_graphql_answers_are_recorded_per_query_and_replayed_by_query() -> None:
    """One GraphQL answer used to stand for every query, so a replay served the findings-detail answer to the
    summary query and 14 corpus entries lost their security summary (external audit, 2026-10-20)."""
    rec = RecordingReader(_TwoQueries())
    assert rec.graphql(SUMMARY_QUERY, {"iid": "11"})["answer"] == "SecuritySummary"
    assert rec.graphql(DETAIL_QUERY, {"iid": "11"})["answer"] == "SecurityFindingDetails"
    recording = rec.recording({})
    assert set(recording["graphql_by_query"]) == {"SecuritySummary?iid=11", "SecurityFindingDetails?iid=11"}
    assert recording["graphql"]["answer"] == "SecurityFindingDetails"  # the last answer, for older readers
    replay = ReplayReader(recording)
    assert replay.graphql(SUMMARY_QUERY, {"iid": "11"})["answer"] == "SecuritySummary"
    assert replay.graphql(DETAIL_QUERY, {"iid": "11"})["answer"] == "SecurityFindingDetails"
    assert replay.misses == []


def test_a_graphql_query_not_recorded_is_a_miss_never_another_query_s_answer() -> None:
    """Like a REST read: other variables are another request (2026-10-20)."""
    rec = RecordingReader(_TwoQueries())
    rec.graphql(SUMMARY_QUERY, {"iid": "11"})
    replay = ReplayReader(rec.recording({}))
    with pytest.raises(GitLabError) as missing:
        replay.graphql(SUMMARY_QUERY, {"iid": "12"})
    assert missing.value.status == 404 and replay.misses == ["SecuritySummary?iid=12"]


def test_a_failed_graphql_query_replays_as_the_same_failure() -> None:
    """A query GitLab refused live is refused on replay too, so the replay meets the condition the live run met
    (2026-10-20)."""
    rec = RecordingReader(_TwoQueries())
    with pytest.raises(GitLabError):
        rec.graphql("query Denied { z }", {})
    replay = ReplayReader(rec.recording({}))
    with pytest.raises(GitLabError) as denied:
        replay.graphql("query Denied { z }", {})
    assert denied.value.status == 403


def test_a_recording_without_per_query_answers_serves_its_single_answer_to_every_query() -> None:
    """Corpus entries recorded before 2026-10-20 have `graphql` only; they replay as they did."""
    replay = ReplayReader({"json": {}, "bytes": {}, "graphql": {"project": {"one": True}}})
    assert replay.graphql(SUMMARY_QUERY, {"iid": "11"}) == {"project": {"one": True}}
    assert replay.graphql("{ anything }", {}) == {"project": {"one": True}}
    assert replay.misses == []


def test_graphql_key_uses_the_operation_name_else_the_query_hash() -> None:
    """The operation name keys an answer like a REST path does, so an added field does not orphan a recorded
    answer; an anonymous query is keyed by its text (2026-10-20)."""
    assert graphql_key("query SecuritySummary($fullPath: ID!) { x }", {"iid": "1", "fullPath": "g/p"}) == "SecuritySummary?fullPath=g%2Fp&iid=1"
    anonymous = graphql_key("{ x }", {})
    assert anonymous.startswith("sha256:") and anonymous == graphql_key("{ x }", {})
    assert anonymous != graphql_key("{ y }", {})
