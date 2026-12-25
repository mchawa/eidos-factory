"""Tests for out-of-repo holdout verification gate isolation, Docker hardening, and secret stripping."""

from __future__ import annotations

import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from eidos_factory.gatekeeper import (
    DockerHoldoutConfig,
    build_holdout_docker_command,
    run_holdout_suite,
)


def test_holdout_gate_isolation_and_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO: containerized by default, suite outside workspace, secrets stripped."""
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
                run_holdout_suite(
                    [sys.executable, "-c", "pass"],
                    suite_dir=bad_dir,
                    workspace_dir=workspace,
                    allow_unsafe_host_exec=True,
                )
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
        "AWS_SECRET_ACCESS_KEY",
        "EIDOS_TARGET_WORKSPACE",
        "LD_PRELOAD",
        "PATH",
        "HOME",
        "BASH_ENV",
        "NODE_OPTIONS",
        "PYTHONSTARTUP",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "DOCKER_HOST",
        "HTTP_PROXY",
    ):
        with pytest.raises(ValueError, match="extra_env"):
            run_holdout_suite(
                [sys.executable, "-c", "pass"],
                suite_dir=external,
                workspace_dir=workspace,
                extra_env={bad_key: "bad"},
            )

    # Default containerized mode builds hardened --network none --read-only --cap-drop ALL docker command
    cmd = build_holdout_docker_command(
        ["pytest", "-q"],
        suite_dir=external,
        workspace_dir=workspace,
        docker_config=DockerHoldoutConfig(image="eidos-worker:0.1"),
        container_name="eidos-holdout-test1",
    )
    assert "--name" in cmd and cmd[cmd.index("--name") + 1] == "eidos-holdout-test1"
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd and "--cap-drop" in cmd and "ALL" in cmd
    assert "--ipc" in cmd and cmd[cmd.index("--ipc") + 1] == "none"
    assert any("target=/holdout,readonly" in arg for arg in cmd)
    assert any("target=/workspace,readonly" in arg for arg in cmd)

    with pytest.raises(ValueError, match="tmpfs_size"):
        build_holdout_docker_command(
            ["pytest"],
            suite_dir=external,
            workspace_dir=workspace,
            docker_config=DockerHoldoutConfig(tmpfs_size="512m,exec"),
        )
    comma_dir = tmp_path / "bad,dir"
    comma_dir.mkdir()
    with pytest.raises(ValueError, match="commas"):
        build_holdout_docker_command(
            ["pytest"],
            suite_dir=comma_dir,
            workspace_dir=workspace,
            docker_config=DockerHoldoutConfig(),
        )

    # Default run_holdout_suite executes via Docker and kills named container on timeout
    killed_file = tmp_path / "holdout_killed.txt"
    fake_docker = tmp_path / "fake_docker.py"
    fake_docker.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys, time\n"
        "args = sys.argv[1:]\n"
        "if args[0] == 'kill':\n"
        f"    pathlib.Path({str(killed_file)!r}).write_text(args[1], encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "if args[0] == 'rm':\n"
        "    sys.exit(0)\n"
        "assert args[0] == 'run' and '--name' in args and '--network' in args and args[args.index('--network') + 1] == 'none'\n"
        "assert '--read-only' in args\n"
        "if 'SLEEP' in args:\n"
        "    time.sleep(5)\n"
        "env_file = pathlib.Path(args[args.index('--env-file') + 1])\n"
        "assert 'HOLDOUT_MODE=strict' in env_file.read_text(encoding='utf-8')\n"
        "print('docker-holdout-ok')\n",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)
    docker_res = run_holdout_suite(
        ["pytest", "-q"],
        suite_dir=external,
        workspace_dir=workspace,
        extra_env={"HOLDOUT_MODE": "strict"},
        docker_config=DockerHoldoutConfig(image="eidos-worker:0.1", docker_binary=str(fake_docker)),
    )
    assert docker_res.passed is True and docker_res.summary == "docker-holdout-ok"

    docker_timeout = run_holdout_suite(
        ["SLEEP"],
        suite_dir=external,
        workspace_dir=workspace,
        timeout_seconds=1,
        docker_config=DockerHoldoutConfig(image="eidos-worker:0.1", docker_binary=str(fake_docker)),
    )
    assert docker_timeout.passed is False and docker_timeout.timed_out is True
    assert killed_file.read_text(encoding="utf-8").startswith("eidos-holdout-")

    # Explicit opt-in host execution strips ambient forge/LLM/DB secrets and isolates HOME (never host HOME)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_supersecret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-supersecret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("HOME", "/home/host-secret-dir")
    check_script = (
        "import os, sys; "
        "assert 'GITHUB_TOKEN' not in os.environ; "
        "assert 'OPENAI_API_KEY' not in os.environ; "
        "assert 'DATABASE_URL' not in os.environ; "
        "assert os.environ['HOME'] != '/home/host-secret-dir'; "
        "assert os.environ['EIDOS_TARGET_WORKSPACE'] == sys.argv[1]; "
        "print('holdout-ok')"
    )
    ok_res = run_holdout_suite(
        [sys.executable, "-c", check_script, str(workspace.resolve())],
        suite_dir=external,
        workspace_dir=workspace,
        extra_env={"HOLDOUT_MODE": "strict"},
        allow_unsafe_host_exec=True,
    )
    assert ok_res.passed is True and ok_res.exit_code == 0 and ok_res.summary == "holdout-ok"

    fail_res = run_holdout_suite(
        [sys.executable, "-c", "import sys; print('out-detail'); sys.stderr.write('boom'); sys.exit(3)"],
        suite_dir=external,
        workspace_dir=workspace,
        allow_unsafe_host_exec=True,
    )
    assert fail_res.passed is False and fail_res.exit_code == 3
    assert "boom" in fail_res.summary and "out-detail" in fail_res.summary

    timeout_res = run_holdout_suite(
        [sys.executable, "-c", "import time; time.sleep(3)"],
        suite_dir=external,
        workspace_dir=workspace,
        timeout_seconds=1,
        allow_unsafe_host_exec=True,
    )
    assert timeout_res.passed is False and timeout_res.timed_out is True
