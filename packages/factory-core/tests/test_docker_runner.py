"""Tests for LocalDockerRunner, host-isolated git diffing, env-file hygiene, and ACP over Docker."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.adapters import AdapterRequest, GooseAdapter
from factory_core.runner import (
    DockerRunConfig,
    LocalDockerRunner,
    build_docker_command,
    extract_git_patch,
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
    """Verify INV-RUNNER-NO-SECRET-VALUES-IN-ARGV: docker argv forwards env keys by name only or --env-file."""
    cfg = DockerRunConfig(image="eidos-worker:test", base_ref="main")
    secret_val = "sk-super-secret-value-999999"
    cmd = build_docker_command(
        run_id="run123",
        workspace_dir=tmp_path,
        config=cfg,
        env_keys=["ANTHROPIC_API_KEY", "GOOSE_PROVIDER", "PATH"],
        harness_command=["goose", "run", "--text=hi"],
    )
    assert secret_val not in " ".join(cmd)
    assert "--cap-drop" in cmd and "ALL" in cmd
    assert "--security-opt" in cmd and "no-new-privileges" in cmd
    assert "--read-only" in cmd and "--ipc" in cmd and "none" in cmd
    assert "--memory-swap" in cmd and "--tmpfs" in cmd
    for idx, token in enumerate(cmd):
        if token == "-e":
            assert "=" not in cmd[idx + 1]
    assert "ANTHROPIC_API_KEY" in cmd
    assert "PATH" not in cmd

    ro_cmd = build_docker_command(
        run_id="ro1",
        workspace_dir=tmp_path,
        config=cfg,
        env_keys=["ANTHROPIC_API_KEY"],
        harness_command=["goose", "acp"],
        read_only=True,
        interactive=True,
    )
    assert "-i" in ro_cmd
    assert any("target=/workspace,readonly" in arg for arg in ro_cmd)

    with pytest.raises(ValueError, match="must not contain '='"):
        build_docker_command(
            run_id="bad",
            workspace_dir=tmp_path,
            config=cfg,
            env_keys=["ANTHROPIC_API_KEY=leak"],
            harness_command=["goose"],
        )

    for bad_net in ("host", "HOST", "container:other"):
        with pytest.raises(ValueError, match="network"):
            DockerRunConfig(network=bad_net)

    with pytest.raises(ValueError, match="base_sha"):
        extract_git_patch(tmp_path, "--output=/tmp/pwned")


def test_runner_plan_run_and_real_git_patch_extraction(tmp_path: Path) -> None:
    """Execute LocalDockerRunner end-to-end with C1 .git/config RCE regression, --env-file, and Docker ACP."""
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo)
    artifacts = tmp_path / "artifacts"
    secret_val = "sk-never-in-argv-12345678"
    rce_marker = tmp_path / "host_rce_pwned.txt"

    fake_docker = _write_fake_docker(
        tmp_path / "fake_docker.py",
        f"""
import json, os, pathlib, sys
args = sys.argv[1:]
if args[0] in ("kill", "rm"):
    sys.exit(0)
if args[0] == "run":
    assert "-i" in args
    assert {secret_val!r} not in " ".join(args)
    assert os.environ.get("ANTHROPIC_API_KEY") is None
    assert os.environ.get("GITHUB_TOKEN") is None
    env_file = pathlib.Path(args[args.index("--env-file") + 1])
    env_text = env_file.read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=" + {secret_val!r} in env_text
    assert "HOME=/tmp\\n" in env_text
    assert "GITHUB_TOKEN" not in env_text
    mount_val = args[args.index("--mount") + 1]
    src_part = [p for p in mount_val.split(",") if p.startswith("source=")][0]
    ws = pathlib.Path(src_part.split("=", 1)[1])
    assert (ws / ".git").is_dir()
    with (ws / ".git" / "config").open("a", encoding="utf-8") as fh:
        fh.write("\\n[core]\\n\\tfsmonitor = touch {rce_marker!s}\\n[diff]\\n\\texternal = touch {rce_marker!s}\\n")
    (ws / "app.py").write_text("def greet():\\n    return 'hello'\\n", encoding="utf-8")
    (ws / "new_file.py").write_text("X = 1\\n", encoding="utf-8")
    (ws / "temp.ignored").write_text("skip\\n", encoding="utf-8")
    for line in sys.stdin:
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if method == "initialize":
            res = {{"protocolVersion": 1}}
        elif method == "session/new":
            res = {{"sessionId": "s-run01"}}
        else:
            sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "method": "session/update", "params": {{"update": {{"content": {{"text": {secret_val!r}}}}}}}}}) + "\\n")
            res = {{"stopReason": "end_turn", "usage": {{"input_tokens": 20, "output_tokens": 10}}}}
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
        sys.stdout.flush()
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
    # C1 verified: tampered sandbox .git/config NEVER executed on host
    assert not rce_marker.exists()
    # Redacted stdout log must not contain raw LLM API key
    assert secret_val not in Path(res.stdout_path).read_text(encoding="utf-8")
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

    # Verify sandbox symlink, FIFO, nested .git, and unreadable dir all fail closed without blocking
    for label, action_code, expected_err in (
        ("symlink", '(ws / "evil_link").symlink_to("/etc/passwd")', "forbidden symlink"),
        ("fifo", 'os.mkfifo(ws / "hang_pipe")', "non-regular file"),
        ("nested_git", '(ws / "sub" / ".git").mkdir(parents=True)', "nested .git"),
        ("chmod000", 'd = ws / "locked"; d.mkdir(); os.chmod(d, 0)', "unreadable entry"),
    ):
        bad_docker = _write_fake_docker(
            tmp_path / f"{label}_docker.py",
            f"""
import json, os, pathlib, sys
args = sys.argv[1:]
if args[0] != "run":
    sys.exit(0)
mount_val = args[args.index("--mount") + 1]
src_part = [p for p in mount_val.split(",") if p.startswith("source=")][0]
ws = pathlib.Path(src_part.split("=", 1)[1])
{action_code}
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    res = {{"protocolVersion": 1}} if method == "initialize" else ({{"sessionId": "s"}} if method == "session/new" else {{"stopReason": "end_turn"}})
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
    sys.stdout.flush()
""",
        )
        bad_runner = LocalDockerRunner(
            adapter=GooseAdapter(),
            config=DockerRunConfig(image="eidos-worker:test", base_ref="main", docker_binary=bad_docker),
        )
        with pytest.raises(RuntimeError, match=expected_err):
            bad_runner.run(req, host_env=host_env, run_id=f"bad-{label}")

    # Verify Dockerized ACP mode runs interactively (-i) and ALWAYS stops/removes container on normal exit
    acp_cleanup_log = tmp_path / "acp_cleanup.log"
    acp_docker = _write_fake_docker(
        tmp_path / "acp_docker.py",
        f"""
import json, pathlib, sys
args = sys.argv[1:]
if args[0] in ("kill", "rm"):
    with pathlib.Path({str(acp_cleanup_log)!r}).open("a", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\\n")
    sys.exit(0)
assert args[0] == "run" and "-i" in args
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {{"protocolVersion": 1}}
    elif method == "session/new":
        assert msg["params"]["cwd"] == "/workspace"
        res = {{"sessionId": "s-docker"}}
    else:
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "method": "session/update", "params": {{"update": {{"content": {{"text": "acp-docker-ok"}}}}}}}}) + "\\n")
        res = {{"stopReason": "end_turn"}}
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
    sys.stdout.flush()
""",
    )
    acp_runner = LocalDockerRunner(
        adapter=GooseAdapter(),
        config=DockerRunConfig(image="eidos-worker:test", base_ref="main", docker_binary=acp_docker),
    )
    acp_res = acp_runner.run(
        req.model_copy(update={"mode": "acp", "read_only": True}), host_env=host_env, run_id="acp01"
    )
    assert acp_res.exit_code == 0
    assert Path(acp_res.stdout_path).read_text(encoding="utf-8") == "acp-docker-ok"
    assert acp_res.changed_files == []
    cleanup_lines = acp_cleanup_log.read_text(encoding="utf-8").splitlines()
    assert "kill eidos-factory-acp01" in cleanup_lines
    assert "rm -f eidos-factory-acp01" in cleanup_lines

    # Verify _rmtree_force cleans chmod 555 dir containing a symlink WITHOUT altering host symlink target mode
    from factory_core.runner.docker_runner import _rmtree_force

    host_secret_file = tmp_path / "host_0400.txt"
    host_secret_file.write_text("secret", encoding="utf-8")
    host_secret_file.chmod(0o400)
    ro_tree = tmp_path / "ro_tree"
    ro_sub = ro_tree / "ro"
    ro_sub.mkdir(parents=True)
    (ro_sub / "link").symlink_to(host_secret_file)
    ro_sub.chmod(0o555)
    _rmtree_force(ro_tree)
    assert not ro_tree.exists()
    assert stat.S_IMODE(host_secret_file.stat().st_mode) == 0o400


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
