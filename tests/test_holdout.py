"""Tests for out-of-repo holdout verification gate isolation and secret stripping."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from eidos_factory.gatekeeper import run_holdout_suite


def test_holdout_gate_isolation_and_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO: suite_dir strictly outside workspace_dir and secrets stripped."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    nested = workspace / "holdout"
    nested.mkdir()
    external = tmp_path / "external_holdout"
    external.mkdir()

    # Reject suite_dir equal to, nested inside, or ancestor of workspace_dir (plus symlink & normpath traversal)
    sym_inside = workspace / "holdout_link"
    sym_inside.symlink_to(external)
    traversal_dir = external / ".." / "workspace" / "holdout_link"
    try:
        for bad_dir in (workspace, nested, tmp_path, sym_inside, traversal_dir):
            with pytest.raises(ValueError, match="suite_dir"):
                run_holdout_suite([sys.executable, "-c", "pass"], suite_dir=bad_dir, workspace_dir=workspace)
    finally:
        sym_inside.unlink(missing_ok=True)
    with pytest.raises(ValueError, match="suite_command"):
        run_holdout_suite([], suite_dir=external, workspace_dir=workspace)
    with pytest.raises(ValueError, match="suite_command"):
        run_holdout_suite("python", suite_dir=external, workspace_dir=workspace)
    with pytest.raises(ValueError, match="timeout_seconds"):
        run_holdout_suite(
            [sys.executable, "-c", "pass"], suite_dir=external, workspace_dir=workspace, timeout_seconds=0
        )
    bad_timeout: Any = 1.5
    with pytest.raises(ValueError, match="timeout_seconds"):
        run_holdout_suite(
            [sys.executable, "-c", "pass"],
            suite_dir=external,
            workspace_dir=workspace,
            timeout_seconds=bad_timeout,
        )
    for bad_key in (
        "GITHUB_TOKEN",
        "MY_API_KEY",
        "EIDOS_TARGET_WORKSPACE",
        "LD_PRELOAD",
        "PATH",
        "BASH_ENV",
        "NODE_OPTIONS",
        "PYTHONSTARTUP",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        with pytest.raises(ValueError, match="extra_env"):
            run_holdout_suite(
                [sys.executable, "-c", "pass"],
                suite_dir=external,
                workspace_dir=workspace,
                extra_env={bad_key: "bad"},
            )

    # Ambient forge/LLM/DB secrets must be stripped; EIDOS_TARGET_WORKSPACE is injected
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_supersecret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-supersecret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    check_script = (
        "import os, sys; "
        "assert 'GITHUB_TOKEN' not in os.environ; "
        "assert 'OPENAI_API_KEY' not in os.environ; "
        "assert 'DATABASE_URL' not in os.environ; "
        "assert os.environ['EIDOS_TARGET_WORKSPACE'] == sys.argv[1]; "
        "print('holdout-ok')"
    )
    ok_res = run_holdout_suite(
        [sys.executable, "-c", check_script, str(workspace.resolve())],
        suite_dir=external,
        workspace_dir=workspace,
        extra_env={"HOLDOUT_MODE": "strict"},
    )
    assert ok_res.passed is True and ok_res.exit_code == 0 and ok_res.summary == "holdout-ok"

    fail_res = run_holdout_suite(
        [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"],
        suite_dir=external,
        workspace_dir=workspace,
    )
    assert fail_res.passed is False and fail_res.exit_code == 3 and "boom" in fail_res.summary

    timeout_res = run_holdout_suite(
        [sys.executable, "-c", "import time; time.sleep(3)"],
        suite_dir=external,
        workspace_dir=workspace,
        timeout_seconds=1,
    )
    assert timeout_res.passed is False and timeout_res.timed_out is True
