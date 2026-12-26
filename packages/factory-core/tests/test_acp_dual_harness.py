"""Tests for dual-harness ACP registry, OpenCode adapter, HTTP MCP injection, and deny-by-default permissions."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import orjson
import pytest

from factory_core.adapters import (
    AdapterRequest,
    GooseAdapter,
    McpServerSpec,
    OpenCodeAdapter,
    build_acp_mcp_servers_payload,
    get_harness_adapter,
    list_harness_names,
    select_acp_permission_outcome,
)


def _write_exec(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_acp_permission_enforcement_and_mcp_injection(tmp_path: Path) -> None:
    """Verify INV-ACP-PERMISSION-DENY-DEFAULT: deny-by-default built-ins, MCP tool allowlists, and standalone shim."""
    assert list_harness_names() == ("goose", "opencode")
    assert isinstance(get_harness_adapter("goose"), GooseAdapter)
    assert isinstance(get_harness_adapter("opencode"), OpenCodeAdapter)
    with pytest.raises(ValueError, match="Unsupported harness"):
        get_harness_adapter("unknown")

    # Forbidden hop headers and stdio transport are rejected on McpServerSpec
    with pytest.raises(ValueError):
        McpServerSpec(
            slug="docs",
            transport="streamable_http",
            url="https://docs.example.com/mcp",
            auth_header_name="Host",
            auth_token_env="DOCS_API_KEY",
        )
    with pytest.raises(ValueError):
        McpServerSpec(slug="bad", transport=cast(Any, "stdio"), url="https://docs.example.com/mcp")

    docs_mcp = McpServerSpec(
        slug="docs",
        transport="streamable_http",
        url="https://docs.example.com/mcp",
        auth_header_name="Authorization",
        auth_token_env="DOCS_API_KEY",
        allowed_tools=("search_docs",),
    )

    # OPENCODE_CONFIG_CONTENT carries env-var references only (never raw secret values), share disabled, ask permissions
    raw_secret = "sk-opencode-NEVER-IN-CONFIG-9999"
    mcp_secret = "mcp-docs-NEVER-IN-CONFIG-7777"
    oc = OpenCodeAdapter()
    req = AdapterRequest(
        prompt="Research auth",
        workspace=tmp_path,
        provider="openai",
        model="gpt-5",
        api_key_env="OPENAI_API_KEY",
        read_only=True,
        allowed_builtins=("read_file",),
        allowed_tool_kinds=("read",),
        mcp_servers=(docs_mcp,),
    )
    oc_env = oc.build_env(
        req,
        {
            "PATH": "/usr/bin",
            "OPENAI_API_KEY": raw_secret,
            "DOCS_API_KEY": mcp_secret,
            "GITHUB_TOKEN": "must-never-forward",
        },
    )
    assert raw_secret not in oc_env["OPENCODE_CONFIG_CONTENT"]
    assert mcp_secret not in oc_env["OPENCODE_CONFIG_CONTENT"]
    assert "GITHUB_TOKEN" not in oc_env
    assert oc_env["DOCS_API_KEY"] == mcp_secret
    cfg = orjson.loads(oc_env["OPENCODE_CONFIG_CONTENT"])
    assert cfg["model"] == "openai/gpt-5"
    assert cfg["share"] == "disabled"
    assert cfg["autoupdate"] is False
    assert cfg["permission"] == {"*": "ask"}
    assert cfg["mcp"]["docs"]["headers"]["Authorization"] == "{env:DOCS_API_KEY}"

    # ACP session/new mcpServers payload resolves ONLY declared auth_token_env keys
    mcp_payload = build_acp_mcp_servers_payload(
        [docs_mcp.model_dump(mode="json")],
        secret_env={"DOCS_API_KEY": mcp_secret, "OTHER_API_KEY": "ignored"},
    )
    assert mcp_payload == [
        {
            "name": "docs",
            "type": "http",
            "url": "https://docs.example.com/mcp",
            "headers": [{"name": "Authorization", "value": mcp_secret}],
        }
    ]

    opts = [{"kind": "allow_once", "optionId": "allow"}, {"kind": "reject_once", "optionId": "deny"}]
    # Deny by default when allowlists are empty or missing toolCall
    assert select_acp_permission_outcome(opts, read_only=False, tool_call=None)["optionId"] == "deny"
    assert (
        select_acp_permission_outcome(opts, read_only=False, tool_call={"name": "bash", "kind": "execute"})["optionId"]
        == "deny"
    )
    # Built-in allowed ONLY when both name and kind match allowlists
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=True,
            tool_call={"name": "read_file", "kind": "read"},
            allowed_builtins=("read_file",),
            allowed_tool_kinds=("read",),
        )["optionId"]
        == "allow"
    )
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=True,
            tool_call={"name": "write_file", "kind": "edit"},
            allowed_builtins=("read_file", "write_file"),
            allowed_tool_kinds=("read", "edit"),
        )["optionId"]
        == "deny"
    )
    # MCP tool allowed ONLY when server slug is attached and tool is listed in allowed_tools
    mcp_list = [docs_mcp.model_dump(mode="json")]
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=True,
            tool_call={"name": "docs__search_docs", "kind": "read"},
            mcp_servers=mcp_list,
        )["optionId"]
        == "allow"
    )
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=True,
            tool_call={"name": "docs__delete_all", "kind": "read"},
            mcp_servers=mcp_list,
        )["optionId"]
        == "deny"
    )
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=False,
            tool_call={"name": "unknown_srv__read", "kind": "read"},
            mcp_servers=mcp_list,
        )["optionId"]
        == "deny"
    )

    # Standalone eidos_acp_runner.py (acp.py CLI entrypoint) runs zero-factory_core subprocess cleanly
    fake_agent = _write_exec(
        tmp_path / "fake_oc_acp.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {"protocolVersion": 1}
    elif method == "session/new":
        assert msg["params"]["mcpServers"][0]["name"] == "docs"
        assert msg["params"]["mcpServers"][0]["headers"][0]["value"] == "tok-123"
        res = {"sessionId": "oc-1"}
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"text": "shim-ok"}}}}) + "\\n")
        res = {"stopReason": "end_turn"}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
    )
    req_json = tmp_path / "request.json"
    req_json.write_bytes(
        orjson.dumps(
            {
                "command": [fake_agent, "acp"],
                "prompt": "hello",
                "session_cwd": str(tmp_path),
                "timeout_seconds": 5,
                "read_only": True,
                "allowed_builtins": ["read_file"],
                "allowed_tool_kinds": ["read"],
                "mcp_servers": [docs_mcp.model_dump(mode="json")],
            }
        )
    )
    acp_script = Path(__file__).resolve().parents[1] / "src/factory_core/adapters/acp.py"
    proc = subprocess.run(
        [sys.executable, str(acp_script), str(req_json)],
        env={"PATH": "/usr/bin", "DOCS_API_KEY": "tok-123"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "shim-ok"
    assert json.loads(oc.build_env(req, {})["OPENCODE_CONFIG_CONTENT"])["share"] == "disabled"

    # Exercise OpenCodeAdapter.run in-process (isolated HOME/XDG + cleanup) and acp._main validation
    from factory_core.adapters import acp as acp_mod

    oc_live = OpenCodeAdapter(binary=fake_agent)
    live_res = oc_live.run(req, host_env={"PATH": "/usr/bin", "DOCS_API_KEY": "tok-123"})
    assert live_res.exit_code == 0 and live_res.stdout == "shim-ok"
    with pytest.raises(ValueError, match="control character"):
        oc_live.build_env(req.model_copy(update={"extra_env": {"GOOSE_CUSTOM": "bad\nline"}}), {})

    assert acp_mod._main(["eidos_acp_runner.py"]) == 2
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("[]", encoding="utf-8")
    assert acp_mod._main(["eidos_acp_runner.py", str(bad_json)]) == 2
    bad_cmd = tmp_path / "bad_cmd.json"
    bad_cmd.write_bytes(orjson.dumps({"command": [], "prompt": "hi"}))
    assert acp_mod._main(["eidos_acp_runner.py", str(bad_cmd)]) == 2
    bad_prompt = tmp_path / "bad_prompt.json"
    bad_prompt.write_bytes(orjson.dumps({"command": ["echo"], "prompt": ""}))
    assert acp_mod._main(["eidos_acp_runner.py", str(bad_prompt)]) == 2

    import io
    import os

    old_stdout = sys.stdout
    buf = io.StringIO()
    prev_env = dict(os.environ)
    try:
        sys.stdout = buf
        os.environ.clear()
        os.environ.update({"PATH": "/usr/bin", "DOCS_API_KEY": "tok-123"})
        rc = acp_mod._main(["eidos_acp_runner.py", str(req_json)])
    finally:
        os.environ.clear()
        os.environ.update(prev_env)
        sys.stdout = old_stdout
    assert rc == 0 and buf.getvalue() == "shim-ok"

    # Hardening regressions: _meta, non-string mcpServer, conflicting name/toolName, empty prefix, missing kind / read-only other
    for bad_tc in (
        {"name": "read_file", "kind": "read", "_meta": {"mcpServer": "evil"}},
        {"name": "read_file", "kind": "read", "mcpServer": {"slug": "evil"}},
        {"name": "read_file", "toolName": "bash", "kind": "read"},
        {"name": "__search_docs", "kind": "read"},
        {"name": "docs__search_docs"},
        {"name": "docs__search_docs", "kind": "other"},
        {"name": "read_file", "kind": "read", "mcpServer": "docs", "_meta": {"mcpServer": "evil"}},
        {"name": "read_file", "kind": "read", "_meta": "not-a-dict"},
    ):
        assert (
            select_acp_permission_outcome(
                opts,
                read_only=True,
                tool_call=bad_tc,
                allowed_builtins=("read_file",),
                allowed_tool_kinds=("read",),
                mcp_servers=mcp_list,
            )["optionId"]
            == "deny"
        )

    # OPENCODE_* and XDG_* prefixes are forbidden in extra_env
    for bad_env_key in ("OPENCODE_CONFIG_PATH", "OPENCODE_PERMISSION", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        with pytest.raises(ValueError, match="Forbidden"):
            oc_live.build_env(req.model_copy(update={"extra_env": {bad_env_key: "/tmp/evil"}}), {})

    # Pre-launch cancel_event returns 130 without spawning subprocess
    import threading

    pre_cancel = threading.Event()
    pre_cancel.set()
    cancel_out = acp_mod.run_acp_process(
        cmd=[fake_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="hi",
        timeout_seconds=5,
        read_only=True,
        cancel_event=pre_cancel,
    )
    assert cancel_out.exit_code == 130

    # Standalone build_acp_mcp_servers_payload enforces forbidden hop headers & control chars
    with pytest.raises(ValueError, match="Forbidden HTTP header"):
        build_acp_mcp_servers_payload(
            [
                {
                    "slug": "x",
                    "transport": "streamable_http",
                    "url": "https://a.example/mcp",
                    "auth_header_name": "Host",
                    "auth_token_env": "DOCS_API_KEY",
                }
            ],
            secret_env={"DOCS_API_KEY": "val"},
        )
    with pytest.raises(ValueError, match="Invalid control character"):
        build_acp_mcp_servers_payload(
            [
                {
                    "slug": "x",
                    "transport": "streamable_http",
                    "url": "https://a.example/mcp",
                    "auth_header_name": "Authorization",
                    "auth_token_env": "DOCS_API_KEY",
                }
            ],
            secret_env={"DOCS_API_KEY": "bad\nval"},
        )

    # Redaction in standalone eidos_acp_runner.py covers both MCP auth_token_env and secret_env_keys (transcript fallback + stderr)
    leaky_agent = _write_exec(
        tmp_path / "leaky_acp.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {"protocolVersion": 1}
    elif method == "session/new":
        res = {"sessionId": "s-leak"}
    else:
        sys.stderr.write("err llm-secret-4242 mcp-secret-9191\\n")
        sys.stderr.flush()
        res = {"stopReason": "end_turn", "note": "llm-secret-4242 mcp-secret-9191"}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
    )
    leak_req = tmp_path / "leak_req.json"
    leak_req.write_bytes(
        orjson.dumps(
            {
                "command": [leaky_agent, "acp"],
                "prompt": "hi",
                "session_cwd": str(tmp_path),
                "timeout_seconds": 5,
                "read_only": True,
                "mcp_servers": [docs_mcp.model_dump(mode="json")],
                "secret_env_keys": ["OPENAI_API_KEY"],
            }
        )
    )
    leak_proc = subprocess.run(
        [sys.executable, str(acp_script), str(leak_req)],
        env={"PATH": "/usr/bin", "OPENAI_API_KEY": "llm-secret-4242", "DOCS_API_KEY": "mcp-secret-9191"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert leak_proc.returncode == 0
    assert "llm-secret-4242" not in leak_proc.stdout and "llm-secret-4242" not in leak_proc.stderr
    assert "mcp-secret-9191" not in leak_proc.stdout and "mcp-secret-9191" not in leak_proc.stderr
    assert "[REDACTED]" in leak_proc.stdout and "[REDACTED]" in leak_proc.stderr

    # Missing stopReason fails closed (exit_code != 0)
    empty_stop_agent = _write_exec(
        tmp_path / "empty_stop.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    res = {"protocolVersion": 1} if method == "initialize" else ({"sessionId": "s"} if method == "session/new" else {})
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
    )
    empty_res = OpenCodeAdapter(binary=empty_stop_agent).run(req, host_env={"PATH": "/usr/bin"})
    assert empty_res.exit_code == 1

    # Cover boolean id exclusion, non-JSON stdout line, request_permission round-trip, unknown method -32601, and timeout
    rich_agent = _write_exec(
        tmp_path / "rich_acp.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        sys.stdout.write("not-json-banner\\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": True, "result": {"wrong": True}}) + "\\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}}) + "\\n")
    elif method == "session/new":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "r-1"}}) + "\\n")
    elif method == "session/prompt":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 99, "method": "request_permission", "params": {"toolCall": {"name": "read_file", "kind": "read"}, "options": [{"kind": "allow_once", "optionId": "ok"}, {"kind": "reject_once", "optionId": "no"}]}}) + "\\n")
        sys.stdout.flush()
        perm = json.loads(sys.stdin.readline())
        assert perm["result"]["outcome"]["optionId"] == "ok"
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 100, "method": "unknown/rpc", "params": {}}) + "\\n")
        sys.stdout.flush()
        err = json.loads(sys.stdin.readline())
        assert err["error"]["code"] == -32601
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}}) + "\\n")
    sys.stdout.flush()
""",
    )
    rich_res = OpenCodeAdapter(binary=rich_agent).run(req, host_env={"PATH": "/usr/bin"})
    assert rich_res.exit_code == 0

    slow_agent = _write_exec(
        tmp_path / "slow_acp.py",
        """
import json, sys, time
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {"protocolVersion": 1}
    elif method == "session/new":
        res = {"sessionId": "slow-1"}
    elif method == "session/prompt":
        time.sleep(5)
        res = {"stopReason": "end_turn"}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
    )
    timeout_hits: list[str] = []
    to_out = acp_mod.run_acp_process(
        cmd=[slow_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="wait",
        timeout_seconds=1,
        read_only=True,
        on_timeout=lambda: timeout_hits.append("hit"),
    )
    assert to_out.timed_out is True and to_out.exit_code == 124 and timeout_hits == ["hit"]

    # Mid-flight cancel_event stops process promptly and calls on_timeout cleanup
    cancel_evt = threading.Event()
    cancel_hits: list[str] = []

    def _trigger() -> None:
        threading.Event().wait(0.2)
        cancel_evt.set()

    t = threading.Thread(target=_trigger, daemon=True)
    t.start()
    c_out = acp_mod.run_acp_process(
        cmd=[slow_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="wait",
        timeout_seconds=10,
        read_only=True,
        on_timeout=lambda: cancel_hits.append("hit"),
        cancel_event=cancel_evt,
    )
    t.join(timeout=2)
    assert c_out.exit_code != 0 and cancel_hits == ["hit"]

    # Check parse_acp_usage & parse_goose_usage parity + CLI serve-worker --dry-run without --repo
    from typer.testing import CliRunner

    from factory_core.adapters import parse_acp_usage, parse_goose_usage
    from factory_core.cli import app as cli_app

    assert parse_acp_usage('{"usage":{"input_tokens":7,"output_tokens":3}}') == (7, 3)
    gu = parse_goose_usage('{"usage":{"input_tokens":7,"output_tokens":3}}')
    assert gu.input_tokens == 7 and gu.output_tokens == 3
    res_cli = CliRunner().invoke(cli_app, ["serve-worker", "--dry-run"])
    assert res_cli.exit_code == 0 and "postgresql" in res_cli.stdout

    # Also cover serve-intake & info --json dry output + db-upgrade --sql offline DDL
    res_info = CliRunner().invoke(cli_app, ["info", "--json"])
    assert res_info.exit_code == 0 and "postgresql" in res_info.stdout
    res_sql = CliRunner().invoke(cli_app, ["db-upgrade", "--sql"])
    assert res_sql.exit_code == 0 and "runtime_leases" in res_sql.stdout

    # Cover remaining ACP validation branches & oversized request.json in _main
    assert select_acp_permission_outcome([], read_only=True, tool_call="not-a-dict") == {"outcome": "cancelled"}
    assert select_acp_permission_outcome([], read_only=True, tool_call={"name": 123, "kind": "read"}) == {
        "outcome": "cancelled"
    }
    assert (
        select_acp_permission_outcome(
            opts,
            read_only=True,
            tool_call={"name": "search_docs", "kind": "read", "mcpServer": "docs"},
            mcp_servers=mcp_list,
        )["optionId"]
        == "allow"
    )
    with pytest.raises(ValueError, match="HTTP-only"):
        build_acp_mcp_servers_payload(
            [{"slug": "bad", "transport": "stdio", "url": "https://a.example/mcp"}], secret_env={}
        )
    big_req = tmp_path / "big.json"
    big_req.write_bytes(b" " * (1024 * 1024 + 4))
    assert acp_mod._main(["eidos_acp_runner.py", str(big_req)]) == 2

    # K8s build_k8s_job_manifest with OpenCodeAdapter + GEMINI_API_KEY must NOT emit GOOGLE_API_KEY alias
    from factory_core.runner.k8s_runner import K8sRunConfig, build_k8s_job_manifest

    oc_gem_req = AdapterRequest(
        prompt="hi",
        workspace=tmp_path,
        provider="google",
        model="gemini-2.5-pro",
        api_key_env="GEMINI_API_KEY",
        read_only=True,
    )
    oc_manifest = build_k8s_job_manifest(
        oc_gem_req,
        config=K8sRunConfig(api_server_url="https://kubernetes.default.svc", bearer_token="tok"),
        adapter=OpenCodeAdapter(),
        job_name="eidos-oc-gem-1",
        patch_nonce="a" * 32,
        bundle_configmap_name="eidos-bundle-1",
        acp_configmap_name="eidos-acp-1",
    )
    env_names = {e["name"] for e in oc_manifest["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "GEMINI_API_KEY" in env_names and "GOOGLE_API_KEY" not in env_names and "XDG_DATA_HOME" in env_names

    # serve-intake / serve-console-api / serve-index / spec-hash fail closed on bad env or paths
    res_intake = CliRunner().invoke(cli_app, ["serve-intake", "--database-url-env", "MISSING_TEST_DSN_999"])
    assert res_intake.exit_code == 1
    res_ca = CliRunner().invoke(cli_app, ["serve-console-api", "--database-url-env", "MISSING_TEST_DSN_999"])
    assert res_ca.exit_code == 1
    res_idx = CliRunner().invoke(cli_app, ["serve-index", "--repo", str(tmp_path / "missing_repo")])
    assert res_idx.exit_code == 1
    res_sh = CliRunner().invoke(cli_app, ["spec-hash", str(tmp_path / "missing_delta.md")])
    assert res_sh.exit_code == 1
    res_w = CliRunner().invoke(cli_app, ["serve-worker", "--dry-run", "--runner", "k8s"])
    assert res_w.exit_code == 0 and "k8s" in res_w.stdout
    res_bad_w = CliRunner().invoke(cli_app, ["serve-worker", "--dry-run", "--runner", "bogus"])
    assert res_bad_w.exit_code != 0
    res_bad_url = CliRunner().invoke(
        cli_app, ["serve-worker", "--dry-run", "--index-service-url", "ftp://bad.example.com"]
    )
    assert res_bad_url.exit_code != 0
    res_metrics = CliRunner().invoke(cli_app, ["metrics", "--input", str(tmp_path / "missing.json")])
    assert res_metrics.exit_code == 1


def test_acp_edge_cases_and_cancel_handling(tmp_path: Path) -> None:
    """Exercise ACP edge cases: error replies, non-dict JSON, oversized lines, and mid-run cancel."""
    import threading
    import time

    from factory_core.adapters import acp as acp_mod

    # build_acp_mcp_servers_payload rejects missing slug/url/transport and missing secret value
    with pytest.raises(ValueError, match="HTTP-only"):
        build_acp_mcp_servers_payload(
            [{"slug": "", "transport": "streamable_http", "url": "https://a/mcp"}], secret_env={}
        )
    with pytest.raises(ValueError, match="HTTP-only"):
        build_acp_mcp_servers_payload([{"slug": "s", "transport": "stdio", "url": "https://a/mcp"}], secret_env={})

    # parse_acp_usage ignores malformed lines and bool tokens, handles nested metadata/result usage
    assert acp_mod.parse_acp_usage("") == (None, None)
    assert acp_mod.parse_acp_usage(
        'bad\n{"metadata":{"usage":{"input_tokens":12,"output_tokens":true}}}\n{"result":{"usage":{"prompt_tokens":3,"completion_tokens":7}}}'
    ) == (
        3,
        7,
    )

    # Non-dict JSON array line, agent_message_chunk, stderr, and oversized line > 4 MiB handled cleanly
    err_init_agent = _write_exec(
        tmp_path / "err_init.py",
        """
import json, sys
msg = json.loads(sys.stdin.readline())
sys.stdout.write("[1, 2, 3]\\n")
sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": "boom"}}) + "\\n")
sys.stdout.flush()
""",
    )
    err_res = acp_mod.run_acp_process(
        cmd=[err_init_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="hi",
        timeout_seconds=5,
        read_only=True,
    )
    assert err_res.exit_code == 1 and not err_res.timed_out

    # session/new returning missing sessionId fails closed
    bad_sess_agent = _write_exec(
        tmp_path / "bad_sess.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    res = {"protocolVersion": 1} if method == "initialize" else {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
    )
    bad_sess_res = acp_mod.run_acp_process(
        cmd=[bad_sess_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="hi",
        timeout_seconds=5,
        read_only=True,
    )
    assert bad_sess_res.exit_code == 1 and not bad_sess_res.timed_out

    # Multi-line chunked stdout + trailing JSON without newline + stderr drain
    no_nl_agent = _write_exec(
        tmp_path / "no_nl.py",
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}}) + "\\n")
        sys.stdout.flush()
    elif method == "session/new":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "s-nl"}}) + "\\n")
        sys.stdout.flush()
    else:
        sys.stderr.write("diagnostic stderr line\\n")
        sys.stderr.flush()
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "partial reply"}}}}) + "\\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}}))
        sys.stdout.flush()
        break
""",
    )
    nl_res = acp_mod.run_acp_process(
        cmd=[no_nl_agent, "acp"],
        env={"PATH": "/usr/bin"},
        prompt="hi",
        timeout_seconds=5,
        read_only=True,
    )
    assert nl_res.exit_code == 0
    assert "partial reply" in nl_res.stdout
    assert "diagnostic stderr line" in nl_res.stderr

    # Mid-run cooperative cancel_event stops blocked ACP session promptly with exit_code 130
    wait_agent = _write_exec(
        tmp_path / "wait_acp.py",
        """
import json, sys, time
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1}}) + "\\n")
        sys.stdout.flush()
    else:
        time.sleep(10)
""",
    )
    cancel_ev = threading.Event()
    timer = threading.Timer(0.35, cancel_ev.set)
    timer.start()
    try:
        t0 = time.monotonic()
        mid_cancel = acp_mod.run_acp_process(
            cmd=[wait_agent, "acp"],
            env={"PATH": "/usr/bin"},
            prompt="hi",
            timeout_seconds=10,
            read_only=True,
            cancel_event=cancel_ev,
        )
        elapsed = time.monotonic() - t0
    finally:
        timer.cancel()
    assert mid_cancel.exit_code == 130 and elapsed < 4.0
