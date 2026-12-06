"""Glob blast-radius classification with normalized repository paths."""
from __future__ import annotations

from functools import lru_cache
import posixpath
import re
from typing import Sequence

from gate.schema import BlastRadiusConfig, BlastRadiusType

BLAST_ORDER: dict[BlastRadiusType, int] = {"low": 0, "medium": 1, "high": 2}


@lru_cache(maxsize=128)
def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a fnmatch/glob pattern (supporting ** and **/) to a regular expression."""
    norm = pattern.strip("/")
    parts: list[str] = ["^"]
    index = 0
    length = len(norm)
    while index < length:
        token, index = _glob_token(norm, index, length)
        parts.append(token)
    parts.append("$")
    return re.compile("".join(parts))


def _glob_token(pattern: str, index: int, length: int) -> tuple[str, int]:
    if pattern[index : index + 3] == "**/":
        return "(?:.+/)?", index + 3
    if pattern[index : index + 2] == "**":
        return ".*", index + 2
    if pattern[index] == "*":
        return (".*" if index == length - 1 else "[^/]*"), index + 1
    if pattern[index] == "?":
        return "[^/]", index + 1
    return re.escape(pattern[index]), index + 1


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    """Return True if path matches at least one glob pattern."""
    return any(_glob_to_regex(pat).match(path) is not None for pat in patterns)


def _normalize_repo_path(path: str) -> str | None:
    """Return a repo-relative path, or None when it still escapes via '..'."""
    slash = path.strip().replace("\\", "/")
    norm = posixpath.normpath(slash).lstrip("/")
    if norm in {"", "."}:
        return ""
    if norm == ".." or norm.startswith("../"):
        return None
    return norm


def _classify_path(path: str, config: BlastRadiusConfig) -> BlastRadiusType:
    norm = _normalize_repo_path(path)
    if norm is None:
        return "high"
    if not norm:
        return "medium"
    if _matches_any(norm, config.high):
        return "high"
    if _matches_any(norm, config.medium):
        return "medium"
    if _matches_any(norm, config.low):
        return "low"
    return "medium"


def compute_blast_radius(paths: Sequence[str], config: BlastRadiusConfig) -> BlastRadiusType:
    """Return the highest blast-radius class over action paths (default medium)."""
    if not paths:
        return "medium"
    highest: BlastRadiusType | None = None
    for path in paths:
        cls = _classify_path(path, config)
        if highest is None or BLAST_ORDER[cls] > BLAST_ORDER[highest]:
            highest = cls
    return highest or "medium"
