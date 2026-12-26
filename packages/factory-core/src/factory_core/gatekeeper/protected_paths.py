"""Deterministic protected-path verification executed outside agent sandboxes."""

from __future__ import annotations

import re
from collections.abc import Sequence

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DIFF_PREFIXES: tuple[str, ...] = ("a/", "b/", "i/", "w/", "c/", "o/")
_DEST_PREFIX_ORDER: tuple[str, ...] = ("b/", "w/", "o/", "c/", "i/", "a/")
_FORBIDDEN_LINE_SEPARATORS: frozenset[str] = frozenset({"\r", "\u0085", "\u2028", "\u2029"})
_SIMPLE_ESCAPES: dict[str, int] = {
    "a": 0x07,
    "b": 0x08,
    "t": 0x09,
    "n": 0x0A,
    "v": 0x0B,
    "f": 0x0C,
    "r": 0x0D,
    '"': ord('"'),
    "\\": ord("\\"),
}


def _decode_git_c_quoted(token: str) -> str | None:
    """Decode a Git C-quoted path token (including octal UTF-8 escapes); return None if malformed."""
    if not (len(token) >= 2 and token[0] == '"' and token[-1] == '"'):
        return token
    inner = token[1:-1]
    buf = bytearray()
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\":
            buf.extend(ch.encode("utf-8"))
            i += 1
            continue
        if i + 1 >= n:
            return None
        nxt = inner[i + 1]
        if nxt in _SIMPLE_ESCAPES:
            buf.append(_SIMPLE_ESCAPES[nxt])
            i += 2
        elif "0" <= nxt <= "7":
            if i + 3 >= n:
                return None
            oct_str = inner[i + 1 : i + 4]
            if any(c not in "01234567" for c in oct_str):
                return None
            val = int(oct_str, 8)
            if val > 255:
                return None
            buf.append(val)
            i += 4
        else:
            return None
    try:
        return buf.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _extract_diff_candidates(raw_path: str, *, strip_prefix: bool = True, strip_tab_suffix: bool = False) -> list[str]:
    """Decode an optional Git C-quoted path and return repo-relative candidate path(s) matching git apply -p1."""
    candidate = raw_path
    if strip_tab_suffix and "\t" in candidate:
        candidate = candidate.split("\t", 1)[0]
    candidate = candidate.strip()
    if candidate.startswith('"'):
        decoded = _decode_git_c_quoted(candidate)
        if decoded is None:
            # Fail closed on malformed escapes by returning a sentinel traversal token.
            return ["../malformed-git-quoted-path"]
        path = decoded
    else:
        path = candidate
    if not path or path == "/dev/null":
        return []
    if not strip_prefix:
        return [path]
    if path.startswith(_DIFF_PREFIXES):
        stripped = path[2:]
        return [stripped] if stripped else ["../malformed-diff-path"]
    # Non-standard prefix (e.g. `x/CODEOWNERS` stripped by `git apply -p1` OR `--no-prefix` `eidos/policies/a.md`):
    # record both the raw path and the `-p1`-stripped path so neither custom prefixes nor `--no-prefix` can bypass.
    results = [path]
    if "/" in path and not path.startswith("/"):
        p1_stripped = path.split("/", 1)[1]
        if p1_stripped and p1_stripped not in results:
            results.append(p1_stripped)
    return results


def _parse_diff_git_paths(rest: str) -> tuple[str, str] | None:
    """Parse the two paths on a 'diff --git <left> <right>' header, handling quotes, spaces, and custom prefixes."""
    s = rest.strip()
    if not s:
        return None

    def _consume_quoted(pos: int) -> tuple[str, int] | None:
        if pos >= len(s) or s[pos] != '"':
            return None
        i = pos + 1
        while i < len(s):
            if s[i] == "\\":
                i += 2
                continue
            if s[i] == '"':
                return s[pos : i + 1], i + 1
            i += 1
        return None

    if s.startswith('"'):
        left_res = _consume_quoted(0)
        if left_res is None:
            return ("../malformed-git-quoted-path", "../malformed-git-quoted-path")
        left_tok, idx = left_res
        if idx >= len(s) or s[idx] != " ":
            return None
        right_tok = s[idx + 1 :].strip()
        return (left_tok, right_tok) if right_tok else None

    # Unquoted left token with quoted right token: find the split before a valid quoted token reaching end of line.
    if s.endswith('"'):
        search_pos = 0
        while True:
            pos = s.find(' "', search_pos)
            if pos == -1:
                break
            right_res = _consume_quoted(pos + 1)
            if right_res is not None and right_res[1] == len(s):
                return (s[:pos], right_res[0])
            search_pos = pos + 1

    # Unquoted same-path edit (`<p1>/<path> <p2>/<path>`): check exact midpoint BEFORE prefix scanning so paths
    # containing ` a/` or ` b/` (e.g. `a/workers/x a/evil.py b/workers/x a/evil.py`) split unambiguously.
    if len(s) % 2 == 1:
        mid = len(s) // 2
        if s[mid] == " ":
            left_mid = s[:mid]
            right_mid = s[mid + 1 :]
            p1 = left_mid.find("/")
            p2 = right_mid.find("/")
            if p1 > 0 and p2 > 0 and left_mid[p1 + 1 :] == right_mid[p2 + 1 :]:
                return (left_mid, right_mid)

    # Rename/copy with spaces: scan destination prefixes preferring `b/` over `a/`.
    for prefix in _DEST_PREFIX_ORDER:
        marker = f" {prefix}"
        pos = s.rfind(marker)
        if pos != -1:
            return (s[:pos], s[pos + 1 :])

    # Simple 2-token header with no spaces in filenames (including custom -p1 prefixes like `x/foo y/bar`).
    tokens = s.split(" ")
    if len(tokens) == 2 and tokens[0] and tokens[1]:
        return (tokens[0], tokens[1])
    return None


def _normalize_repo_path(raw_path: str) -> str | None:
    """Normalize a repo-relative POSIX path, returning None on traversal, control/line-sep chars, or empty/dot paths."""
    if not raw_path or any(ord(ch) < 32 or ord(ch) == 127 or ch in _FORBIDDEN_LINE_SEPARATORS for ch in raw_path):
        return None
    cleaned = raw_path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned == "." or cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned):
        return None
    parts = cleaned.split("/")
    if any(part == ".." for part in parts):
        return None
    normalized = "/".join(part for part in parts if part and part != ".")
    if not normalized:
        return None
    return normalized


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a POSIX glob supporting '**', '*', and '?' into a case-insensitive anchored regex."""
    norm = pattern.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    out: list[str] = ["^"]
    idx = 0
    length = len(norm)
    while idx < length:
        if norm.startswith("/**", idx) and idx + 3 == length:
            # Match both the directory itself (e.g. symlink replacement) and anything beneath it.
            out.append("(?:/.*)?")
            idx += 3
        elif norm.startswith("**/", idx):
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
    return re.compile("".join(out), re.IGNORECASE)


def _scan_patch(patch_text: str) -> tuple[list[str], list[str]]:
    """Statefully parse unified git diff headers splitting strictly on LF while skipping hunk body lines."""
    paths: list[str] = []
    seen: set[str] = set()
    symlink_paths: list[str] = []
    seen_symlinks: set[str] = set()

    old_remaining = 0
    new_remaining = 0
    in_hunk = False
    current_paths: list[str] = []
    current_is_symlink = False

    def _add(candidate: str, *, strip_prefix: bool = True, strip_tab_suffix: bool = False) -> None:
        for extracted in _extract_diff_candidates(
            candidate, strip_prefix=strip_prefix, strip_tab_suffix=strip_tab_suffix
        ):
            if extracted not in current_paths:
                current_paths.append(extracted)
            if extracted not in seen:
                seen.add(extracted)
                paths.append(extracted)

    def _flush_symlinks() -> None:
        if not current_is_symlink:
            return
        targets = current_paths or ["../malformed-symlink-entry"]
        for p in targets:
            if p not in seen_symlinks:
                seen_symlinks.add(p)
                symlink_paths.append(p)

    # Split strictly on LF (strip trailing CR only) so U+2028/U+2029/U+0085 in filenames cannot split diff headers.
    for raw_line in patch_text.split("\n"):
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if in_hunk:
            if line.startswith("\\ No newline at end of file"):
                continue
            if old_remaining > 0 or new_remaining > 0:
                if line.startswith("-"):
                    old_remaining = max(0, old_remaining - 1)
                    continue
                if line.startswith("+"):
                    new_remaining = max(0, new_remaining - 1)
                    continue
                if line.startswith(" ") or line == "":
                    old_remaining = max(0, old_remaining - 1)
                    new_remaining = max(0, new_remaining - 1)
                    continue
            in_hunk = False

        if line.startswith("diff --git "):
            _flush_symlinks()
            current_paths = []
            current_is_symlink = False
            parsed = _parse_diff_git_paths(line[len("diff --git ") :])
            if parsed is None:
                _add("../malformed-diff-header", strip_prefix=False)
            else:
                _add(parsed[0], strip_prefix=True)
                _add(parsed[1], strip_prefix=True)
            continue

        hunk = _HUNK_HEADER_RE.match(line)
        if hunk is not None:
            old_remaining = int(hunk.group(2)) if hunk.group(2) is not None else 1
            new_remaining = int(hunk.group(4)) if hunk.group(4) is not None else 1
            in_hunk = True
            continue

        if line.startswith(("new file mode 120000", "deleted file mode 120000", "old mode 120000", "new mode 120000")):
            current_is_symlink = True
            continue
        if line.startswith("index ") and line.rstrip().endswith(" 120000"):
            current_is_symlink = True
            continue

        if line.startswith("--- ") or line.startswith("+++ "):
            _add(line[4:], strip_prefix=True, strip_tab_suffix=True)
        elif line.startswith("rename from "):
            _add(line[len("rename from ") :], strip_prefix=False)
        elif line.startswith("rename to "):
            _add(line[len("rename to ") :], strip_prefix=False)
        elif line.startswith("copy from "):
            _add(line[len("copy from ") :], strip_prefix=False)
        elif line.startswith("copy to "):
            _add(line[len("copy to ") :], strip_prefix=False)

    _flush_symlinks()
    return paths, symlink_paths


def extract_patch_paths(patch_text: str) -> list[str]:
    """Extract deduplicated file paths touched by a unified git diff patch."""
    paths, _ = _scan_patch(patch_text)
    return paths


def extract_patch_symlink_paths(patch_text: str) -> list[str]:
    """Return deduplicated paths in a unified git diff that create, modify, or delete symlinks (mode 120000)."""
    _, symlink_paths = _scan_patch(patch_text)
    return symlink_paths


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
