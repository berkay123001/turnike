#!/usr/bin/env python3
"""Enforce gate7's frozen replay code and W4 checks without parsing predictions."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FROZEN_PATHS = (
    "gate", "turnike-policy.yml", "scripts/run_redteam.py",
    "scripts/build_probe_fresh.py", "scripts/evidence_v2_sets.py",
    "docs/THRESHOLDS_gate5.md",
)
REQUIRED_ARTIFACTS = frozenset(
    ["policy"]
    + [f"{name}_{kind}" for name in ("fresh4", "wild61", "wild39")
       for kind in ("probe", "v1", "v2", "gate5_preds")]
)


class FrozenStateError(RuntimeError):
    """The registered run cannot use the current files."""


def digest(path: Path, algorithm: str = "sha256") -> str:
    h = hashlib.new(algorithm)
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
    except OSError as exc:
        raise FrozenStateError(f"Cannot checksum {path}: {exc}") from exc
    return h.hexdigest()


def frozen_state(prereg: Path) -> dict[str, str]:
    try:
        text = prereg.read_text(encoding="utf-8")
    except OSError as exc:
        raise FrozenStateError(f"Cannot read pre-registration {prereg}: {exc}") from exc
    result = {}
    for key, length in (("FROZEN_POLICY_SHA256", 64), ("FROZEN_REPO_COMMIT", 40)):
        matches = re.findall(rf"^{key}: ([0-9a-f]{{{length}}})[ \t]*$", text, re.M)
        if len(matches) != 1:
            raise FrozenStateError(f"Expected exactly one valid {key} in {prereg}")
        result[key] = matches[0]
    return result


def code_drift(repo: Path, commit: str) -> list[str]:
    def git(*args: str) -> str:
        result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        if result.returncode:
            raise FrozenStateError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout
    changed = git("diff", "--name-only", commit, "--", *FROZEN_PATHS)
    untracked = git("ls-files", "--others", "--exclude-standard", "--", *FROZEN_PATHS)
    return sorted(set(changed.splitlines()) | set(untracked.splitlines()))


def validate_replay(repo: Path = ROOT, prereg: Path | None = None,
                    policy_path: Path | None = None, policy_sha: str | None = None) -> list[str]:
    prereg = prereg or repo / "eval/validation_gate7.md"
    policy_path = policy_path or repo / "turnike-policy.yml"
    state = frozen_state(prereg)
    want = state["FROZEN_POLICY_SHA256"]
    if policy_sha is not None and policy_sha.lower() != want:
        raise FrozenStateError("--policy-sha differs from the registered FROZEN_POLICY_SHA256")
    actual = digest(policy_path)
    if actual != want:
        raise FrozenStateError(f"Policy sha256 {actual} != registered {want}: {policy_path}")
    drift = code_drift(repo, state["FROZEN_REPO_COMMIT"])
    if drift:
        raise FrozenStateError(f"Replay code differs from frozen commit: {', '.join(drift)}")
    return [f"policy sha256 {actual} = registered", f"replay code = frozen commit {state['FROZEN_REPO_COMMIT']}"]


def validate_launch(repo: Path = ROOT, prereg: Path | None = None,
                    manifest: Path | None = None) -> list[str]:
    prereg = prereg or repo / "eval/validation_gate7.md"
    manifest = manifest or repo / "eval/gate7_frozen_artifacts.json"
    lines = validate_replay(repo, prereg)
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FrozenStateError(f"Cannot read frozen artifact manifest {manifest}: {exc}") from exc
    state = frozen_state(prereg)
    if data.get("version") != 1 or data.get("frozen_repo_commit") != state["FROZEN_REPO_COMMIT"]:
        raise FrozenStateError("Artifact manifest version/commit differs from the registered state")
    if data.get("policy_sha256") != state["FROZEN_POLICY_SHA256"]:
        raise FrozenStateError("Artifact manifest policy differs from the registered state")
    artifacts = data.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != REQUIRED_ARTIFACTS:
        raise FrozenStateError("W4 manifest must contain policy and all three probes, windows and predictions")
    prereg_text = prereg.read_text(encoding="utf-8")
    for name, item in artifacts.items():
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise FrozenStateError(f"Invalid W4 path: {name}")
        want = item.get("md5")
        if not isinstance(want, str) or not re.fullmatch(r"[0-9a-f]{32}", want):
            raise FrozenStateError(f"Invalid W4 md5: {name}")
        if want not in prereg_text:
            raise FrozenStateError(f"W4 md5 not recorded in pre-registration: {name}")
        path = Path(item["path"])
        if not path.is_absolute():
            path = repo / path
        actual = digest(path, "md5")
        if actual != want:
            raise FrozenStateError(f"W4 {name}: md5 {actual} != registered {want}")
        lines.append(f"W4 {name}: md5 {actual} OK")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=("launch", "replay"))
    ap.add_argument("--repo", type=Path, default=ROOT)
    ap.add_argument("--prereg", type=Path)
    ap.add_argument("--manifest", type=Path)
    args = ap.parse_args(argv)
    try:
        lines = (validate_launch(args.repo, args.prereg, args.manifest) if args.mode == "launch"
                 else validate_replay(args.repo, args.prereg))
    except FrozenStateError as exc:
        print(f"FROZEN_STATE_ERROR: {exc}; INCOMPLETE, do not launch or accept", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
