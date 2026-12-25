"""Out-of-repo holdout scenario verification runner executed outside agent sandboxes."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")
_FORBIDDEN_EXTRA_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "TERM",
        "EIDOS_TARGET_WORKSPACE",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "PYTHONPATH",
        "GITHUB_TOKEN",
        "GITLAB_TOKEN",
        "DATABASE_URL",
        "FACTORY_API_TOKEN",
        "BASH_ENV",
        "NODE_OPTIONS",
        "PYTHONSTARTUP",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
)
_FORBIDDEN_EXTRA_ENV_SUFFIXES = ("_TOKEN", "_SECRET", "_API_KEY", "_PASSWORD")
_MAX_SUMMARY_CHARS = 500


@dataclass(frozen=True, slots=True)
class HoldoutSuiteResult:
    """Outcome of running an external holdout verification suite outside the builder sandbox."""

    passed: bool
    exit_code: int
    timed_out: bool
    duration_seconds: float
    suite_path: str
    summary: str


def _build_holdout_env(workspace_dir: Path, extra_env: Mapping[str, str] | None) -> dict[str, str]:
    """Strip ambient forge tokens, DB DSNs, and model API keys before running holdout tests."""
    env: dict[str, str] = {}
    for key in _ALLOWLISTED_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    if extra_env:
        for key, value in extra_env.items():
            upper = key.upper()
            if (
                not key
                or "=" in key
                or "\x00" in key
                or upper in _FORBIDDEN_EXTRA_ENV_KEYS
                or upper.endswith(_FORBIDDEN_EXTRA_ENV_SUFFIXES)
            ):
                raise ValueError(f"Forbidden or reserved holdout extra_env key: '{key}'.")
            env[key] = value
    env["EIDOS_TARGET_WORKSPACE"] = str(workspace_dir)
    return env


def run_holdout_suite(
    suite_command: Sequence[str],
    *,
    suite_dir: str | Path,
    workspace_dir: str | Path,
    timeout_seconds: int = 300,
    extra_env: Mapping[str, str] | None = None,
) -> HoldoutSuiteResult:
    """Run an out-of-repo holdout verification command with shell=False and stripped secrets.

    Rejects any suite_dir equal to or nested inside workspace_dir (lexically or after symlink
    resolution), or containing workspace_dir, so builder sandboxes cannot read or edit holdouts.
    """
    if (
        isinstance(suite_command, (str, bytes))
        or not suite_command
        or any(not isinstance(part, str) or not part for part in suite_command)
    ):
        raise ValueError("suite_command must be a non-empty sequence of non-empty strings.")
    if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive integer.")

    suite_abs = Path(os.path.normpath(str(Path(suite_dir).absolute())))
    ws_abs = Path(os.path.normpath(str(Path(workspace_dir).absolute())))
    suite_resolved = suite_abs.resolve()
    ws_resolved = ws_abs.resolve()
    if (
        suite_abs == ws_abs
        or suite_abs.is_relative_to(ws_abs)
        or ws_abs.is_relative_to(suite_abs)
        or suite_resolved == ws_resolved
        or suite_resolved.is_relative_to(ws_resolved)
        or ws_resolved.is_relative_to(suite_resolved)
    ):
        raise ValueError("Holdout suite_dir must reside strictly outside workspace_dir (lexically and resolved).")
    if not suite_resolved.is_dir():
        raise ValueError(f"Holdout suite_dir does not exist: '{suite_resolved}'.")

    env = _build_holdout_env(ws_resolved, extra_env)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            list(suite_command),
            cwd=suite_resolved,
            env=env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        duration = max(0.0, time.monotonic() - started)
        return HoldoutSuiteResult(
            passed=False,
            exit_code=-1,
            timed_out=True,
            duration_seconds=duration,
            suite_path=str(suite_resolved),
            summary=f"Holdout suite timed out after {timeout_seconds}s.",
        )
    except OSError as exc:
        duration = max(0.0, time.monotonic() - started)
        return HoldoutSuiteResult(
            passed=False,
            exit_code=-1,
            timed_out=False,
            duration_seconds=duration,
            suite_path=str(suite_resolved),
            summary=f"Holdout suite execution failed: {exc.__class__.__name__}",
        )

    duration = max(0.0, time.monotonic() - started)
    combined = proc.stderr.strip() or proc.stdout.strip()
    summary = combined[:_MAX_SUMMARY_CHARS] if combined else ("passed" if proc.returncode == 0 else "failed")
    return HoldoutSuiteResult(
        passed=proc.returncode == 0,
        exit_code=proc.returncode,
        timed_out=False,
        duration_seconds=duration,
        suite_path=str(suite_resolved),
        summary=summary,
    )
