"""Deterministic protected-path verification executed outside agent sandboxes."""

from __future__ import annotations

import re
from collections.abc import Sequence


def _strip_diff_prefix(raw_path: str) -> str:
    path = raw_path.strip().strip('"')
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def _normalize_repo_path(raw_path: str) -> str | None:
    """Normalize a repo-relative POSIX path, returning None on traversal or absolute paths."""
    cleaned = raw_path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned):
        return None
    parts = cleaned.split("/")
    if any(part == ".." for part in parts):
        return None
    return "/".join(part for part in parts if part and part != ".")


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a POSIX glob supporting '**', '*', and '?' into an anchored regex."""
    norm = pattern.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    out: list[str] = ["^"]
    idx = 0
    length = len(norm)
    while idx < length:
        if norm.startswith("**/", idx):
            out.append("(?:.*/)?")
            idx += 3
        elif norm.startswith("**", idx):
            out.append(".*")
            idx += 2
        elif norm[idx] == "*":
            out.append("[^/]*")
            idx += 1
        elif norm[idx] == "?":
            out.append("[^/]")
            idx += 1
        else:
            out.append(re.escape(norm[idx]))
            idx += 1
    out.append("$")
    return re.compile("".join(out))


def extract_patch_paths(patch_text: str) -> list[str]:
    """Extract deduplicated file paths touched by a unified git diff patch."""
    paths: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        stripped = _strip_diff_prefix(candidate)
        if not stripped or stripped == "/dev/null":
            return
        if stripped not in seen:
            seen.add(stripped)
            paths.append(stripped)

    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ", 3)
            if len(parts) == 4:
                _add(parts[2])
                _add(parts[3])
        elif line.startswith("--- ") or line.startswith("+++ "):
            _add(line[4:])
        elif line.startswith("rename from "):
            _add(line[len("rename from ") :])
        elif line.startswith("rename to "):
            _add(line[len("rename to ") :])

    return paths


def find_protected_path_violations(
    paths: Sequence[str],
    protected_patterns: Sequence[str],
) -> list[str]:
    """Return paths that match protected_patterns or escape the repository root."""
    compiled = [_glob_to_regex(pattern) for pattern in protected_patterns if pattern.strip()]
    violations: list[str] = []
    seen: set[str] = set()
    for raw_path in paths:
        normalized = _normalize_repo_path(raw_path)
        if normalized is None:
            if raw_path not in seen:
                seen.add(raw_path)
                violations.append(raw_path)
            continue
        if any(regex.match(normalized) for regex in compiled) and normalized not in seen:
            seen.add(normalized)
            violations.append(normalized)
    return violations
