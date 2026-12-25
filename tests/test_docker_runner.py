"""Tests for LocalDockerRunner, isolated clones, argv secret hygiene, and patch extraction."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from eidos_factory.adapters import AdapterRequest, GooseAdapter
from eidos_factory.runner import (
    DockerRunConfig,
    LocalDockerRunner,
    build_docker_command,
)


def _init_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    (repo_dir / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)
    proc = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _write_fake_docker(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_docker_command_never_embeds_secret_values(tmp_path: Path) -> None:
    """Verify INV-RUNNER-NO-SECRET-VALUES-IN-ARGV: docker argv forwards env keys by name only."""
    cfg = DockerRunConfig(image="eidos-worker:test", base_ref="main")
    secret_val = "sk-super-secret-value-999999"
    cmd = build_docker_command(
        run_id="run123",
        workspace_dir=tmp_path,
        config=cfg,
        env_keys=["ANTHROPIC_API_KEY", "GOOSE_PROVIDER", "PATH"],
        harness_command=["goose", "run", "-t", "hi"],
    )
    assert secret_val not in " ".join(cmd)
    assert "--cap-drop" in cmd and "ALL" in cmd
    assert "--security-opt" in cmd and "no-new-privileges" in cmd
    for idx, token in enumerate(cmd):
        if token == "-e":
            assert "=" not in cmd[idx + 1]
    assert "ANTHROPIC_API_KEY" in cmd
    assert "PATH" not in cmd

    with pytest.raises(ValueError, match="must not contain '='"):
        build_docker_command(
            run_id="bad",
            workspace_dir=tmp_path,
            config=cfg,
            env_keys=["ANTHROPIC_API_KEY=leak"],
            harness_command=["goose"],
        )


def test_runner_plan_run_and_real_git_patch_extraction(tmp_path: Path) -> None:
    """Execute LocalDockerRunner end-to-end with a fake docker binary over a real git repository."""
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo)
    artifacts = tmp_path / "artifacts"
    secret_val = "sk-never-in-argv-12345678"

    fake_docker = _write_fake_docker(
        tmp_path / "fake_docker.py",
        f"""
import json, os, pathlib, sys
args = sys.argv[1:]
if args[0] == "run":
    assert {secret_val!r} not in " ".join(args)
    assert os.environ.get("ANTHROPIC_API_KEY") == {secret_val!r}
    assert os.environ.get("GITHUB_TOKEN") is None
    vol = args[args.index("--volume") + 1]
    ws = pathlib.Path(vol.split(":", 1)[0])
    assert (ws / ".git").is_dir()
    (ws / "app.py").write_text("def greet():\\n    return 'hello'\\n", encoding="utf-8")
    (ws / "new_file.py").write_text("X = 1\\n", encoding="utf-8")
    (ws / "temp.ignored").write_text("skip\\n", encoding="utf-8")
    print(json.dumps({{"usage": {{"input_tokens": 20, "output_tokens": 10}}}}))
""",
    )
    cfg = DockerRunConfig(image="eidos-worker:test", base_ref="main", docker_binary=fake_docker, artifact_dir=artifacts)
    runner = LocalDockerRunner(adapter=GooseAdapter(), config=cfg)
    req = AdapterRequest(
        prompt="Update greeting",
        workspace=repo,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
    )
    host_env = {"PATH": "/usr/bin", "ANTHROPIC_API_KEY": secret_val, "GITHUB_TOKEN": "ghp_secret"}

    plan = runner.plan_run(req, host_env=host_env, run_id="plan01")
    assert plan.run_id == "plan01"
    assert secret_val not in " ".join(plan.docker_command)
    assert "GITHUB_TOKEN" not in plan.forwarded_env_keys

    res = runner.run(req, host_env=host_env, run_id="run01")
    assert res.exit_code == 0
    assert res.timed_out is False
    assert res.base_sha == base_sha
    assert set(res.changed_files) == {"app.py", "new_file.py"}
    patch_text = Path(res.patch_path).read_text(encoding="utf-8")
    assert "hello" in patch_text
    assert "new_file.py" in patch_text
    assert "temp.ignored" not in patch_text
    assert res.usage.input_tokens == 20
    assert res.usage.output_tokens == 10
    assert json.loads(Path(res.receipt_path).read_text(encoding="utf-8"))["run_id"] == "run01"
    # Caller repository working tree stayed completely untouched
    assert "hi" in (repo / "app.py").read_text(encoding="utf-8")
    assert not (repo / "new_file.py").exists()


def test_runner_timeout_and_missing_base_ref(tmp_path: Path) -> None:
    """Timeout kills the named container and missing base_ref fails closed."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    killed_marker = tmp_path / "killed.txt"
    fake_docker = _write_fake_docker(
        tmp_path / "slow_docker.py",
        f"""
import pathlib, sys, time
if sys.argv[1] == "run":
    time.sleep(5)
elif sys.argv[1] == "kill":
    pathlib.Path({str(killed_marker)!r}).write_text(sys.argv[2], encoding="utf-8")
""",
    )
    runner = LocalDockerRunner(
        adapter=GooseAdapter(),
        config=DockerRunConfig(image="test", base_ref="main", docker_binary=fake_docker, artifact_dir=tmp_path / "art"),
    )
    req = AdapterRequest(
        prompt="hang",
        workspace=repo,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
        timeout_seconds=1,
    )
    res = runner.run(req, host_env={"PATH": "/usr/bin"}, run_id="slow01")
    assert res.timed_out is True
    assert res.exit_code == 124
    assert killed_marker.read_text(encoding="utf-8") == "eidos-factory-slow01"

    bad_runner = LocalDockerRunner(
        adapter=GooseAdapter(),
        config=DockerRunConfig(image="test", base_ref="nonexistent-ref", docker_binary=fake_docker),
    )
    with pytest.raises(RuntimeError, match="Cannot resolve base_ref"):
        bad_runner.run(req, host_env={"PATH": "/usr/bin"})
