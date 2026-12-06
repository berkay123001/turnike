"""Pin the foreign flow setup (component/agent-config.foreign.yml) to one Turnike commit, with a content digest.

    python scripts/foreign_pin.py digest [COMMIT]   # digest of the gate files at COMMIT (default: the file's pin)
    python scripts/foreign_pin.py update COMMIT     # rewrite the pin and the digest in the file
    python scripts/foreign_pin.py check             # exit 1 when the file's digest is not that of its pin

The foreign setup downloads the gate files from GitLab's repository archive API at the pinned commit and checks
each archive's top directory name. The name says which commit GitLab claims to have cut, not what the bytes are
(Codex audit, 2026-10-19, finding 2), so the file also carries a digest of the content: sha256 over the sorted
`sha256sum` lines of every extracted file, which is what

    find <top-level paths> -type f | LC_ALL=C sort | xargs sha256sum | sha256sum

prints in the sandbox after extraction. Here it is computed from `git archive <commit> <paths>` of the local
repository, with the same paths the setup downloads (read from the file, not repeated). A pin moved without its
digest fails the setup; tests/test_foreign_agent_config.py fails when the two in the file disagree.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
FOREIGN = ROOT / "component" / "agent-config.foreign.yml"
_PIN = re.compile(r"\b[0-9a-f]{40}\b")
_DIGEST = re.compile(r"\b[0-9a-f]{64}\b")
_PATHS = re.compile(r"for p in ([^;]+); do")


def archive_paths(text: str) -> tuple[str, ...]:
    """The paths the setup downloads, one archive each (the `for p in ...` list of the download step)."""
    found = _PATHS.search(text)
    if not found:
        raise ValueError("no download loop (for p in ...; do) in the foreign agent config")
    return tuple(found.group(1).split())


def read_pin(text: str) -> str:
    pins = set(_PIN.findall(text))
    if len(pins) != 1:
        raise ValueError(f"expected one pinned commit in the foreign agent config, found {sorted(pins)}")
    return pins.pop()


def read_digest(text: str) -> str:
    digests = set(_DIGEST.findall(text))
    if len(digests) != 1:
        raise ValueError(f"expected one content digest in the foreign agent config, found {len(digests)}")
    return digests.pop()


def resolve_commit(commit: str, repo: Path = ROOT) -> str:
    """The full object id of `commit` in `repo` (fails for anything that is not a commit the repository has)."""
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", f"{commit}^{{commit}}"],
                          capture_output=True, text=True, check=True).stdout.strip()


def sha256sum_lines(files: Sequence[tuple[str, bytes]]) -> str:
    """The text `sha256sum` prints for `files` (name, content) in byte order of the names: `<sha256>  <name>`."""
    return "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files))


def tree_digest(commit: str, paths: Sequence[str], repo: Path = ROOT) -> str:
    """sha256 of the sorted `sha256sum` lines of every regular file `git archive <commit> <paths>` holds."""
    tar_bytes = subprocess.run(["git", "-C", str(repo), "archive", commit, *paths],
                               capture_output=True, check=True).stdout
    files: list[tuple[str, bytes]] = []
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                handle = tar.extractfile(member)
                files.append((member.name, handle.read() if handle else b""))
            elif not member.isdir():
                raise ValueError(f"{member.name}: not a regular file; the setup's digest covers regular files only")
    return hashlib.sha256(sha256sum_lines(files).encode("utf-8")).hexdigest()


def update(commit: str, path: Path = FOREIGN, repo: Path = ROOT) -> tuple[str, str]:
    """Rewrite every occurrence of the pin and of the digest in `path` for `commit`; (new pin, new digest)."""
    text = path.read_text(encoding="utf-8")
    old_pin, old_digest = read_pin(text), read_digest(text)
    new_pin = resolve_commit(commit, repo)
    new_digest = tree_digest(new_pin, archive_paths(text), repo)
    path.write_text(text.replace(old_pin, new_pin).replace(old_digest, new_digest), encoding="utf-8")
    return new_pin, new_digest


def check(path: Path = FOREIGN, repo: Path = ROOT) -> bool:
    text = path.read_text(encoding="utf-8")
    return tree_digest(read_pin(text), archive_paths(text), repo) == read_digest(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("digest"); d.add_argument("commit", nargs="?", default=None)
    u = sub.add_parser("update"); u.add_argument("commit")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    text = FOREIGN.read_text(encoding="utf-8")
    try:
        if args.cmd == "digest":
            print(tree_digest(resolve_commit(args.commit or read_pin(text)), archive_paths(text)))
        elif args.cmd == "update":
            pin, digest = update(args.commit)
            print(f"{FOREIGN.relative_to(ROOT)}: pin {pin}, digest {digest}")
        elif not check():
            print(f"{FOREIGN.relative_to(ROOT)}: the content digest is not that of the pinned commit", file=sys.stderr)
            return 1
    except (subprocess.CalledProcessError, ValueError) as exc:
        print(f"foreign_pin: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
