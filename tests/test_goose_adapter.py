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
        "DATABASE_URL": "postgresql://secret",
    }
    env = adapter.build_env(req, host_env)
    assert env["ANTHROPIC_API_KEY"] == "secret-anthropic"
    assert env["GOOSE_PROVIDER"] == "anthropic"
    assert env["GOOSE_MODEL"] == "claude-sonnet-4-6"
    assert env["GOOSE_DISABLE_KEYRING"] == "1"
    assert env["GOOSE_MODE"] == "smart_approve"
    assert env["GOOSE_MAX_TOOL_REPETITIONS"] == "6"
    assert "HOME" not in env  # Never forward host HOME into adapter env
    assert "OPENAI_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert "GITLAB_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "DATABASE_URL" not in env

    # Google provider mirrors GEMINI_API_KEY into GOOGLE_API_KEY expected by goose
    google_req = AdapterRequest(
        prompt="Check",
        workspace=tmp_path,
        provider="google",
        model="gemini-2.5-pro",
        api_key_env="GEMINI_API_KEY",
    )
    g_env = adapter.build_env(google_req, {"PATH": "/usr/bin", "GEMINI_API_KEY": "g-key"})
    assert g_env["GEMINI_API_KEY"] == "g-key" and g_env["GOOGLE_API_KEY"] == "g-key"

    # Unified denylist blocks control-plane secrets and host-injection vars in extra_env and api_key_env
    for bad_key in ("GITHUB_TOKEN", "DATABASE_URL", "LD_PRELOAD", "DOCKER_HOST"):
        with pytest.raises(ValueError, match="Forbidden control-plane"):
            AdapterRequest(
                prompt="Fix",
                workspace=tmp_path,
                provider="anthropic",
                model="claude-sonnet-4-6",
                api_key_env="ANTHROPIC_API_KEY",
                extra_env={bad_key: "nope"},
            )
    with pytest.raises(ValueError, match="Forbidden control-plane"):
        AdapterRequest(
            prompt="Fix",
            workspace=tmp_path,
            provider="anthropic",
            model="claude-sonnet-4-6",
            api_key_env="DATABASE_URL",
        )

    # API key trailing newline is stripped; embedded control chars fail closed
    assert adapter.build_env(google_req, {"GEMINI_API_KEY": "g-key\n"})["GEMINI_API_KEY"] == "g-key"
    with pytest.raises(ValueError, match="control character"):
        adapter.build_env(google_req, {"GEMINI_API_KEY": "g-key\nleaked"})


def test_goose_cli_command_and_acp_stdio_lifecycle(tmp_path: Path) -> None:
    """Verify INV-ADAPTER-NO-SHELL-INJECTION across CLI JSON and deadlock-free ACP JSON-RPC 2.0 stdio."""
    cli_bin = _write_exec(
        tmp_path / "fake_goose_cli.py",
        """
import json, os, sys
if sys.argv[1] == "run":
    assert os.environ.get("GITHUB_TOKEN") is None
    assert os.environ.get("HOME") != "/home/host-secret"
    print(json.dumps({"response": "done", "argv": sys.argv[1:], "usage": {"input_tokens": 120, "output_tokens": 45}}))
""",
    )
    cli_adapter = GooseAdapter(binary=cli_bin)
    # Leading hyphen + shell metacharacters must stay safe via --text=<prompt> and shell=False
    prompt_with_shell_chars = "- echo $(touch pwned); rm -rf /"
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
    assert f"--text={prompt_with_shell_chars}" in cmd
    res_cli = cli_adapter.run(
        cli_req,
        host_env={"PATH": "/usr/bin", "HOME": "/home/host-secret", "GITHUB_TOKEN": "leaked", "ANTHROPIC_API_KEY": "k"},
    )
    assert res_cli.exit_code == 0
    assert res_cli.timed_out is False
    assert res_cli.usage.input_tokens == 120
    assert res_cli.usage.output_tokens == 45
    assert json.loads(res_cli.stdout)["argv"][-1] == f"--text={prompt_with_shell_chars}"
    assert not (tmp_path / "pwned").exists()

    # CLI timeout handling (process group terminated cleanly)
    slow_bin = _write_exec(
        tmp_path / "slow_goose.py",
        "import time\ntime.sleep(5)\n",
    )
    slow_req = cli_req.model_copy(update={"timeout_seconds": 1})
    res_slow = GooseAdapter(binary=slow_bin).run(slow_req, host_env={"PATH": "/usr/bin"})
    assert res_slow.timed_out is True
    assert res_slow.exit_code == 124

    # ACP stdio protocol: >100 KiB stderr + >80 KiB prompt stdin non-blocking write, thought-chunk filtering,
    # read_only toolCall.kind enforcement (rejects edit + fetch + allow_always), unknown RPC -32601, usage extraction.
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
        # Emit >100 KiB on stderr to ensure concurrent selector drain prevents 64 KiB pipe deadlock
        sys.stderr.write("E" * 100000 + "\\n")
        sys.stderr.flush()
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "sess-1"}})
    elif method == "session/prompt":
        # Emit thought chunk (must be ignored) + two agent_message_chunks in one write
        sys.stdout.write(
            json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "THINKING"}}}})
            + "\\n"
            + json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "hello"}}}})
            + "\\n"
            + json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": " world"}}}})
            + "\\n"
        )
        sys.stdout.flush()
        # Unknown server->client request must receive -32601 without deadlocking
        send({"jsonrpc": "2.0", "id": 77, "method": "unknown/ping", "params": {}})
        unk_resp = json.loads(sys.stdin.readline())
        assert unk_resp["error"]["code"] == -32601
        # Write tool permission request
        send({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"kind": "edit"},
                "options": [{"kind": "allow_once", "optionId": "ok"}, {"kind": "reject_once", "optionId": "no"}],
            },
        })
        perm = json.loads(sys.stdin.readline())
        choice = perm["result"]["outcome"]["optionId"]
        # Fetch tool permission request must be REJECTED in read_only mode (SSRF prevention)
        send({
            "jsonrpc": "2.0",
            "id": 100,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"kind": "fetch"},
                "options": [{"kind": "allow_once", "optionId": "f_ok"}, {"kind": "reject_once", "optionId": "f_no"}],
            },
        })
        perm_fetch = json.loads(sys.stdin.readline())
        fetch_choice = perm_fetch["result"]["outcome"]["optionId"]
        # Read tool with ONLY allow_always must cancel in read_only mode
        send({
            "jsonrpc": "2.0",
            "id": 101,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"kind": "read"},
                "options": [{"kind": "allow_always", "optionId": "rd_always"}],
            },
        })
        perm_rd_always = json.loads(sys.stdin.readline())
        rd_always_outcome = perm_rd_always["result"]["outcome"]["outcome"]
        # Read tool with allow_once should be allowed even in read_only mode
        send({
            "jsonrpc": "2.0",
            "id": 102,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"kind": "read"},
                "options": [{"kind": "allow_once", "optionId": "rd_ok"}, {"kind": "reject_once", "optionId": "rd_no"}],
            },
        })
        perm_rd = json.loads(sys.stdin.readline())
        rd_choice = perm_rd["result"]["outcome"]["optionId"]
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": f":{choice}:{fetch_choice}:{rd_always_outcome}:{rd_choice}"}}}})
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn", "usage": {"input_tokens": 30, "output_tokens": 15}}})
""",
    )
    acp_adapter = GooseAdapter(binary=acp_bin)
    large_prompt = "P" * 90_000
    acp_rw = acp_req = cli_req.model_copy(
        update={"mode": "acp", "read_only": False, "timeout_seconds": 5, "prompt": large_prompt}
    )
    assert acp_adapter.build_command(acp_rw) == [acp_bin, "acp"]
    res_rw = acp_adapter.run(acp_rw, host_env={"PATH": "/usr/bin"})
    assert res_rw.exit_code == 0
    assert res_rw.stdout == "hello world:ok:f_ok:selected:rd_ok"
    assert len(res_rw.stderr) >= 100_000
    assert res_rw.usage.input_tokens == 30 and res_rw.usage.output_tokens == 15

    acp_ro = acp_req.model_copy(update={"read_only": True})
    res_ro = acp_adapter.run(acp_ro, host_env={"PATH": "/usr/bin"})
    assert res_ro.exit_code == 0
    assert res_ro.stdout == "hello world:no:f_no:cancelled:rd_ok"
    assert "THINKING" not in res_ro.stdout

    # ACP non-end_turn stopReason (e.g. refusal / max_turn_requests) must return exit_code=1
    for bad_reason in ("refusal", "max_turn_requests"):
        refusal_bin = _write_exec(
            tmp_path / f"{bad_reason}_acp.py",
            f"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {{"protocolVersion": 1}}
    elif method == "session/new":
        res = {{"sessionId": "s"}}
    else:
        res = {{"stopReason": {bad_reason!r}}}
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
    sys.stdout.flush()
""",
        )
        assert GooseAdapter(binary=refusal_bin).run(acp_rw, host_env={"PATH": "/usr/bin"}).exit_code == 1

    # ACP hung process times out cleanly via selectors
    hang_bin = _write_exec(tmp_path / "hang_acp.py", "import time\ntime.sleep(5)\n")
    res_hang = GooseAdapter(binary=hang_bin).run(acp_rw.model_copy(update={"timeout_seconds": 1}), host_env={})
    assert res_hang.timed_out is True
    assert res_hang.exit_code == 124


def test_parse_goose_usage_variants() -> None:
    """Handle empty, JSON-lines, metadata.usage, non-JSON, and boolean values safely."""
    assert parse_goose_usage("").input_tokens is None
    assert parse_goose_usage("not json").output_tokens is None
    stream = (
        "log line\n"
        '{"broken\n'
        '{"usage": {"inputTokens": true, "outputTokens": 12}}\n'
        '{"metadata": {"usage": {"prompt_tokens": 55, "completion_tokens": 18}}}\n'
    )
    usage = parse_goose_usage(stream)
    assert usage.input_tokens == 55
    assert usage.output_tokens == 18


def test_acp_oversized_line_and_capture_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure oversized >cap ACP lines are discarded without stalling and transcript/chunk memory stays bounded."""
    import eidos_factory.adapters.goose as goose_mod

    monkeypatch.setattr(goose_mod, "_MAX_CAPTURE_BYTES", 512)
    noisy_bin = _write_exec(
        tmp_path / "noisy_acp.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}}) + "\\n")
    elif method == "session/new":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "s1"}}) + "\\n")
    else:
        # Emit one giant >512 byte notification line followed by bounded chunks and final response
        sys.stdout.write("{" + '"pad":"' + ("X" * 1200) + '"}\\n')
        for idx in range(10):
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": "A" * 100}}}}) + "\\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}}) + "\\n")
    sys.stdout.flush()
""",
    )
    req = AdapterRequest(
        prompt="hi",
        workspace=tmp_path,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
        mode="acp",
        timeout_seconds=5,
    )
    res = GooseAdapter(binary=noisy_bin).run(req, host_env={"PATH": "/usr/bin"})
    assert res.exit_code == 0
    assert len(res.stdout.encode("utf-8")) <= 512

    # Malicious child that floods stdout instead of reading a large >64 KiB prompt aborts cleanly via ready_overflow
    flood_bin = _write_exec(
        tmp_path / "flood_acp.py",
        """
import json, sys, time
# Respond to initialize and session/new, then flood stdout without reading session/prompt
for _ in range(2):
    msg = json.loads(sys.stdin.readline())
    mid, method = msg.get("id"), msg.get("method")
    res = {"protocolVersion": 1} if method == "initialize" else {"sessionId": "s-flood"}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
for _ in range(100):
    sys.stdout.write('{"flood":"' + ("Z" * 100) + '"}\\n')
    sys.stdout.flush()
time.sleep(2)
""",
    )
    flood_res = GooseAdapter(binary=flood_bin).run(
        req.model_copy(update={"prompt": "Q" * 120_000, "timeout_seconds": 5}),
        host_env={"PATH": "/usr/bin"},
    )
    assert flood_res.exit_code == 1
    assert flood_res.timed_out is False
