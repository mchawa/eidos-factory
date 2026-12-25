"""Tests for GooseAdapter CLI JSON and ACP JSON-RPC 2.0 stdio execution."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from eidos_factory.adapters import AdapterRequest, GooseAdapter, parse_goose_usage


def _write_exec(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_build_env_forwards_only_allowed_secret(tmp_path: Path) -> None:
    """Verify INV-ADAPTER-SECRET-ALLOWLIST: only baseline keys, GOOSE_*, and request.api_key_env are forwarded."""
    adapter = GooseAdapter()
    req = AdapterRequest(
        prompt="Fix bug",
        workspace=tmp_path,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
        read_only=True,
    )
    host_env = {
        "PATH": "/usr/bin",
        "HOME": "/home/worker",
        "ANTHROPIC_API_KEY": "secret-anthropic",
        "OPENAI_API_KEY": "secret-openai",
        "GITHUB_TOKEN": "ghp_forbidden",
        "GITLAB_TOKEN": "glpat-forbidden",
        "AWS_SECRET_ACCESS_KEY": "aws-forbidden",
    }
    env = adapter.build_env(req, host_env)
    assert env["ANTHROPIC_API_KEY"] == "secret-anthropic"
    assert env["GOOSE_PROVIDER"] == "anthropic"
    assert env["GOOSE_MODEL"] == "claude-sonnet-4-6"
    assert env["GOOSE_DISABLE_KEYRING"] == "1"
    assert env["GOOSE_MODE"] == "smart_approve"
    assert "OPENAI_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert "GITLAB_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env

    bad_req = req.model_copy(update={"extra_env": {"GITHUB_TOKEN": "nope"}})
    with pytest.raises(ValueError, match="Forbidden credential"):
        adapter.build_env(bad_req, host_env)


def test_goose_cli_command_and_acp_stdio_lifecycle(tmp_path: Path) -> None:
    """Verify INV-ADAPTER-NO-SHELL-INJECTION across real CLI JSON and ACP JSON-RPC 2.0 stdio subprocesses."""
    cli_bin = _write_exec(
        tmp_path / "fake_goose_cli.py",
        """
import json, os, sys
if sys.argv[1] == "run":
    assert os.environ.get("GITHUB_TOKEN") is None
    print(json.dumps({"response": "done", "argv": sys.argv[1:], "usage": {"input_tokens": 120, "output_tokens": 45}}))
""",
    )
    cli_adapter = GooseAdapter(binary=cli_bin)
    prompt_with_shell_chars = "echo $(touch pwned); rm -rf /"
    cli_req = AdapterRequest(
        prompt=prompt_with_shell_chars,
        workspace=tmp_path,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
        max_turns=12,
        max_tool_repetitions=4,
        mode="cli",
    )
    cmd = cli_adapter.build_command(cli_req)
    assert isinstance(cmd, list)
    assert prompt_with_shell_chars in cmd
    res_cli = cli_adapter.run(
        cli_req, host_env={"PATH": "/usr/bin", "GITHUB_TOKEN": "leaked", "ANTHROPIC_API_KEY": "k"}
    )
    assert res_cli.exit_code == 0
    assert res_cli.timed_out is False
    assert res_cli.usage.input_tokens == 120
    assert res_cli.usage.output_tokens == 45
    assert json.loads(res_cli.stdout)["argv"][-1] == prompt_with_shell_chars
    assert not (tmp_path / "pwned").exists()

    # CLI timeout handling
    slow_bin = _write_exec(
        tmp_path / "slow_goose.py",
        "import time\ntime.sleep(5)\n",
    )
    slow_req = cli_req.model_copy(update={"timeout_seconds": 1})
    res_slow = GooseAdapter(binary=slow_bin).run(slow_req, host_env={"PATH": "/usr/bin"})
    assert res_slow.timed_out is True
    assert res_slow.exit_code == 124

    # ACP stdio protocol (multi-line chunk in one write, permission negotiation in both modes)
    acp_bin = _write_exec(
        tmp_path / "fake_goose_acp.py",
        """
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "sess-1"}})
    elif method == "session/prompt":
        # Emit two notifications together to exercise byte buffering
        sys.stdout.write(
            json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": "hello"}}}})
            + "\\n"
            + json.dumps({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"update": {"content": {"text": " world"}}},
            })
            + "\\n"
        )
        sys.stdout.flush()
        send({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "session/request_permission",
            "params": {"options": [{"kind": "allow_once", "optionId": "ok"}, {"kind": "reject_once", "optionId": "no"}]},
        })
        perm = json.loads(sys.stdin.readline())
        choice = perm["result"]["outcome"]["optionId"]
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": f":{choice}"}}}})
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
""",
    )
    acp_adapter = GooseAdapter(binary=acp_bin)
    acp_rw = acp_req = cli_req.model_copy(update={"mode": "acp", "read_only": False, "timeout_seconds": 5})
    assert acp_adapter.build_command(acp_rw) == [acp_bin, "acp"]
    res_rw = acp_adapter.run(acp_rw, host_env={"PATH": "/usr/bin"})
    assert res_rw.exit_code == 0
    assert res_rw.stdout == "hello world:ok"

    acp_ro = acp_req.model_copy(update={"read_only": True})
    res_ro = acp_adapter.run(acp_ro, host_env={"PATH": "/usr/bin"})
    assert res_ro.exit_code == 0
    assert res_ro.stdout == "hello world:no"

    # ACP hung process times out cleanly via select.select
    hang_bin = _write_exec(tmp_path / "hang_acp.py", "import time\ntime.sleep(5)\n")
    res_hang = GooseAdapter(binary=hang_bin).run(acp_rw.model_copy(update={"timeout_seconds": 1}), host_env={})
    assert res_hang.timed_out is True
    assert res_hang.exit_code == 124


def test_parse_goose_usage_variants() -> None:
    """Handle empty, JSON-lines, non-JSON, and boolean values safely."""
    assert parse_goose_usage("").input_tokens is None
    assert parse_goose_usage("not json").output_tokens is None
    stream = (
        "log line\n"
        '{"broken\n'
        '{"usage": {"inputTokens": true, "outputTokens": 12}}\n'
        '{"prompt_tokens": 55, "completion_tokens": 18}\n'
    )
    usage = parse_goose_usage(stream)
    assert usage.input_tokens == 55
    assert usage.output_tokens == 18
