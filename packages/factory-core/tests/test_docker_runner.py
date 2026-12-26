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


def test_seed_remote_snapshot_zstd_gzip_fallback_and_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover _seed_remote_snapshot_to_workspace: zstd, gzip, 404->latest, integrity checks, fail-open, and bad URLs."""
    import gzip
    import hashlib
    import http.server
    import os
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request
    from typing import Any

    from compression import zstd

    import factory_core.runner.docker_runner as dr

    sqlite_payload = b"SQLite format 3\x00" + (b"\x01\x02\x03\x04" * 256)
    expected_sha256 = hashlib.sha256(sqlite_payload).hexdigest()
    zstd_bytes = zstd.compress(sqlite_payload)
    zstd_wire_sha = hashlib.sha256(zstd_bytes).hexdigest()
    gzip_bytes = gzip.compress(sqlite_payload)
    gzip_wire_sha = hashlib.sha256(gzip_bytes).hexdigest()

    state: dict[str, Any] = {
        "mode": "zstd",
        "requests": [],
    }

    class _SnapshotHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            sha_param = qs.get("sha", [""])[0]
            state["requests"].append((parsed.path, sha_param, self.headers.get("Authorization")))
            mode = state["mode"]

            if mode == "zstd":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                        "X-Eidos-Snapshot-Wire-SHA256": zstd_wire_sha,
                    },
                )
            elif mode == "gzip_fallback":
                if sha_param != "latest":
                    self._send(404, b"not found", {})
                    return
                self._send(
                    200,
                    gzip_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "gzip",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                        "X-Eidos-Snapshot-Wire-SHA256": gzip_wire_sha,
                    },
                )
            elif mode == "http_500":
                self._send(500, b"boom", {})
            elif mode == "http_404_all":
                self._send(404, b"missing", {})
            elif mode == "wire_mismatch":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                        "X-Eidos-Snapshot-Wire-SHA256": "0" * 64,
                    },
                )
            elif mode == "bad_sha_header":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": "not-a-sha",
                    },
                )
            elif mode == "uncompressed_mismatch":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": "f" * 64,
                        "X-Eidos-Snapshot-Wire-SHA256": zstd_wire_sha,
                    },
                )
            elif mode == "not_sqlite":
                non_sql = b"NOT A SQLITE FILE" * 10
                comp = zstd.compress(non_sql)
                self._send(
                    200,
                    comp,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": hashlib.sha256(non_sql).hexdigest(),
                    },
                )
            elif mode == "bad_encoding":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "brotli",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                    },
                )
            elif mode == "truncated_zstd":
                self._send(
                    200,
                    zstd_bytes[:8],
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                    },
                )
            elif mode == "corrupt_zstd":
                self._send(
                    200,
                    b"this is not valid zstd data",
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                    },
                )
            elif mode == "corrupt_gzip":
                self._send(
                    200,
                    b"this is not valid gzip data",
                    {
                        "X-Eidos-Snapshot-Encoding": "gzip",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                    },
                )
            else:
                self._send(404, b"", {})

        def _send(self, code: int, body: bytes, hdrs: dict[str, str]) -> None:
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SnapshotHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    sha = "a" * 40

    try:
        # Invalid URLs rejected before any HTTP call
        for bad_url in (
            "",
            "http://example.com\nbad",
            "http://user:pass@example.com",
            "http://example.com?q=1",
            "http://example.com#frag",
            "ftp://example.com",
            "http:///no-host",
        ):
            with pytest.raises(ValueError, match="index_service_url"):
                dr._seed_remote_snapshot_to_workspace(
                    tmp_path / "ws_bad",
                    index_service_url=bad_url,
                    repo_id=1,
                    base_sha=sha,
                )

        # 1. Valid zstd snapshot with Bearer token
        ws_zstd = tmp_path / "ws_zstd"
        ok_zstd = dr._seed_remote_snapshot_to_workspace(
            ws_zstd,
            index_service_url=base_url + "/",
            repo_id=7,
            base_sha=sha,
            read_token="idx-read-tok-1234",
        )
        assert ok_zstd is True
        assert (ws_zstd / "eidos" / ".cache" / "index.db").read_bytes() == sqlite_payload
        assert state["requests"][-1] == ("/v1/repos/7/index-snapshot", sha, "Bearer idx-read-tok-1234")

        # 2. 404 on exact SHA falls back to sha=latest with gzip encoding
        state["requests"].clear()
        state["mode"] = "gzip_fallback"
        ws_gzip = tmp_path / "ws_gzip"
        ok_gzip = dr._seed_remote_snapshot_to_workspace(
            ws_gzip,
            index_service_url=base_url,
            repo_id=8,
            base_sha=sha,
            read_token="",
        )
        assert ok_gzip is True
        assert (ws_gzip / "eidos" / ".cache" / "index.db").read_bytes() == sqlite_payload
        assert [r[1] for r in state["requests"]] == [sha, "latest"]
        assert state["requests"][-1][2] is None

        # 3. Integrity, HTTP, and encoding failure modes all fail open cleanly without writing index.db
        for idx, fail_mode in enumerate(
            (
                "http_500",
                "http_404_all",
                "wire_mismatch",
                "bad_sha_header",
                "uncompressed_mismatch",
                "not_sqlite",
                "bad_encoding",
                "truncated_zstd",
                "corrupt_zstd",
                "corrupt_gzip",
            )
        ):
            state["mode"] = fail_mode
            ws_fail = tmp_path / f"ws_fail_{idx}"
            assert (
                dr._seed_remote_snapshot_to_workspace(
                    ws_fail,
                    index_service_url=base_url,
                    repo_id=9,
                    base_sha=sha,
                )
                is False
            )
            assert not (ws_fail / "eidos" / ".cache" / "index.db").exists()

        # 4. Decompression and wire size cap guards fail open
        state["mode"] = "zstd"
        monkeypatch.setattr(dr, "_MAX_SNAPSHOT_UNCOMPRESSED_BYTES", 10)
        assert (
            dr._seed_remote_snapshot_to_workspace(
                tmp_path / "ws_wire_cap",
                index_service_url=base_url,
                repo_id=10,
                base_sha=sha,
            )
            is False
        )
        # Wire size under cap, decompressed zstd/gzip exceeds cap
        monkeypatch.setattr(dr, "_MAX_SNAPSHOT_UNCOMPRESSED_BYTES", max(len(zstd_bytes), len(gzip_bytes)) + 5)
        assert (
            dr._seed_remote_snapshot_to_workspace(
                tmp_path / "ws_zstd_bomb",
                index_service_url=base_url,
                repo_id=10,
                base_sha=sha,
            )
            is False
        )
        state["mode"] = "gzip_fallback"
        assert (
            dr._seed_remote_snapshot_to_workspace(
                tmp_path / "ws_gzip_bomb",
                index_service_url=base_url,
                repo_id=10,
                base_sha=sha,
            )
            is False
        )
        monkeypatch.setattr(dr, "_MAX_SNAPSHOT_UNCOMPRESSED_BYTES", 512 * 1024 * 1024)

        # 5. Atomic replace OSError cleans up partial temp file and fails open
        state["mode"] = "zstd"
        ws_oserr = tmp_path / "ws_oserr"

        def _boom_replace(_src: object, _dst: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", _boom_replace)
        assert (
            dr._seed_remote_snapshot_to_workspace(
                ws_oserr,
                index_service_url=base_url,
                repo_id=11,
                base_sha=sha,
            )
            is False
        )
        cache_dir = ws_oserr / "eidos" / ".cache"
        assert not (cache_dir / "index.db").exists()
        assert list(cache_dir.glob(".index.db.*.tmp")) == []
        monkeypatch.undo()

        # 6. Network timeout / URLError fail open cleanly
        for exc_to_raise in (TimeoutError("timed out"), urllib.error.URLError("connection refused")):

            def _raise_urlopen(_req: object, *, timeout: float = 15.0, _exc: BaseException = exc_to_raise) -> object:
                raise _exc

            monkeypatch.setattr(urllib.request, "urlopen", _raise_urlopen)
            assert (
                dr._seed_remote_snapshot_to_workspace(
                    tmp_path / "ws_neterr",
                    index_service_url=base_url,
                    repo_id=12,
                    base_sha=sha,
                )
                is False
            )
    finally:
        server.shutdown()
        server.server_close()


def test_runner_index_env_injection_redaction_and_cache_sync_exclusion(tmp_path: Path) -> None:
    """Verify index env forwarding (never FACTORY_API_TOKEN), log redaction, seeding, and eidos/.cache exclusion."""
    import hashlib
    import http.server
    import threading

    from compression import zstd
    from pydantic import ValidationError

    from factory_core.runner.docker_runner import (
        _resolve_base_sha,
        _sync_sandbox_worktree_to_host_clone,
        _write_env_file,
        prepare_isolated_clone,
    )

    # DockerRunConfig rejects FACTORY_API_TOKEN and forbidden control-plane/host secrets as index_read_token_env
    for forbidden_env in (
        "FACTORY_API_TOKEN",
        "DATABASE_URL",
        "GITHUB_TOKEN",
        "GITLAB_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "LD_PRELOAD",
    ):
        with pytest.raises(ValidationError, match=forbidden_env):
            DockerRunConfig(index_read_token_env=forbidden_env)
    with pytest.raises(ValidationError, match="index_read_token_env"):
        DockerRunConfig(index_read_token_env="123-BAD")
    with pytest.raises(ValidationError, match="index_service_url"):
        DockerRunConfig(index_service_url="ftp://index.local")
    with pytest.raises(ValidationError, match="container image"):
        DockerRunConfig(image="-bad-image")
    with pytest.raises(ValidationError, match="base_ref"):
        DockerRunConfig(base_ref="--bad")
    with pytest.raises(ValidationError, match="resource limit"):
        DockerRunConfig(cpus="abc")
    with pytest.raises(ValidationError, match="--user"):
        DockerRunConfig(user="root")
    cfg_user = DockerRunConfig(user="1000:1000", index_service_url="http://index.local:8081/")
    assert cfg_user.index_service_url == "http://index.local:8081"
    user_cmd = build_docker_command(
        run_id="u01",
        workspace_dir=tmp_path,
        config=cfg_user,
        env_keys=[],
        harness_command=["goose"],
    )
    assert "--user" in user_cmd and "1000:1000" in user_cmd
    with pytest.raises(ValueError, match="Invalid run_id"):
        build_docker_command(run_id="-bad", workspace_dir=tmp_path, config=cfg_user, env_keys=[], harness_command=["g"])
    comma_dir = tmp_path / "a,b"
    comma_dir.mkdir()
    with pytest.raises(ValueError, match="commas"):
        build_docker_command(run_id="ok1", workspace_dir=comma_dir, config=cfg_user, env_keys=[], harness_command=["g"])
    with pytest.raises(ValueError, match="control characters"):
        _write_env_file(tmp_path / "bad.env", {"FOO": "line1\nline2"}, ["FOO"])
    with pytest.raises(RuntimeError, match="Unsafe base_ref"):
        _resolve_base_sha(tmp_path, "--bad")
    with pytest.raises(ValueError, match="base_sha"):
        prepare_isolated_clone(tmp_path, "not-a-sha", tmp_path / "dst")
    with pytest.raises(RuntimeError, match="Failed to create isolated clone"):
        prepare_isolated_clone(tmp_path / "missing-repo", "a" * 40, tmp_path / "dst2")

    # End-to-end LocalDockerRunner with live local snapshot HTTP server
    sqlite_payload = b"SQLite format 3\x00" + (b"\xaa\xbb" * 64)
    zstd_bytes = zstd.compress(sqlite_payload)
    expected_sha256 = hashlib.sha256(sqlite_payload).hexdigest()
    wire_sha256 = hashlib.sha256(zstd_bytes).hexdigest()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(zstd_bytes)))
            self.send_header("X-Eidos-Snapshot-Encoding", "zstd")
            self.send_header("X-Eidos-Snapshot-SHA256", expected_sha256)
            self.send_header("X-Eidos-Snapshot-Wire-SHA256", wire_sha256)
            self.end_headers()
            self.wfile.write(zstd_bytes)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        repo = tmp_path / "repo_idx"
        _init_repo(repo)
        artifacts = tmp_path / "art_idx"
        index_url = f"http://127.0.0.1:{port}"
        read_secret = "idx-read-only-secret-7777"
        admin_secret = "factory-admin-secret-9999"
        llm_secret = "sk-llm-secret-8888"

        fake_docker = _write_fake_docker(
            tmp_path / "idx_docker.py",
            f"""
import json, pathlib, sys
args = sys.argv[1:]
if args[0] in ("kill", "rm"):
    sys.exit(0)
assert args[0] == "run"
assert {read_secret!r} not in " ".join(args)
assert {admin_secret!r} not in " ".join(args)
env_file = pathlib.Path(args[args.index("--env-file") + 1])
env_text = env_file.read_text(encoding="utf-8")
assert "EIDOS_FACTORY_URL=" + {index_url!r} in env_text
assert "EIDOS_FACTORY_INDEX_TOKEN=" + {read_secret!r} in env_text
assert "FACTORY_API_TOKEN" not in env_text
assert {admin_secret!r} not in env_text
mount_val = args[args.index("--mount") + 1]
src_part = [p for p in mount_val.split(",") if p.startswith("source=")][0]
ws = pathlib.Path(src_part.split("=", 1)[1])
seeded = ws / "eidos" / ".cache" / "index.db"
assert seeded.is_file() and seeded.read_bytes().startswith(b"SQLite format 3\\x00")
# Also mutate a regular file and write an extra file under eidos/.cache/
(ws / "eidos" / ".cache" / "extra.tmp").write_text("cache-only", encoding="utf-8")
(ws / "app.py").write_text("def greet():\\n    return 'indexed'\\n", encoding="utf-8")
for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        res = {{"protocolVersion": 1}}
    elif method == "session/new":
        res = {{"sessionId": "s-idx"}}
    else:
        sys.stderr.write("leaked-stderr:" + {read_secret!r} + "\\n")
        sys.stderr.flush()
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "method": "session/update", "params": {{"update": {{"content": {{"text": "token=" + {read_secret!r}}}}}}}}}) + "\\n")
        res = {{"stopReason": "end_turn"}}
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
    sys.stdout.flush()
""",
        )

        cfg = DockerRunConfig(
            image="eidos-worker:test",
            base_ref="main",
            docker_binary=fake_docker,
            artifact_dir=artifacts,
            index_service_url=index_url,
            index_read_token_env="INDEX_READ_TOKEN",
            index_repo_id=5,
        )
        runner = LocalDockerRunner(adapter=GooseAdapter(), config=cfg)
        req = AdapterRequest(
            prompt="Use remote index",
            workspace=repo,
            provider="anthropic",
            model="claude-sonnet-4-6",
            api_key_env="ANTHROPIC_API_KEY",
        )
        host_env = {
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": llm_secret,
            "INDEX_READ_TOKEN": read_secret,
            "FACTORY_API_TOKEN": admin_secret,
        }

        plan = runner.plan_run(req, host_env=host_env, run_id="idxplan01")
        assert "EIDOS_FACTORY_URL" in plan.forwarded_env_keys
        assert "EIDOS_FACTORY_INDEX_TOKEN" in plan.forwarded_env_keys
        assert "FACTORY_API_TOKEN" not in plan.forwarded_env_keys

        res = runner.run(req, host_env=host_env, run_id="idxrun01")
        assert res.exit_code == 0
        # eidos/.cache/* MUST NOT leak into changed_files or patch.diff
        assert res.changed_files == ["app.py"]
        patch_text = Path(res.patch_path).read_text(encoding="utf-8")
        assert "eidos/.cache" not in patch_text
        # EIDOS_FACTORY_INDEX_TOKEN redacted from stdout and stderr logs
        stdout_text = Path(res.stdout_path).read_text(encoding="utf-8")
        stderr_text = Path(res.stderr_path).read_text(encoding="utf-8")
        assert read_secret not in stdout_text and "[REDACTED]" in stdout_text
        assert read_secret not in stderr_text and "[REDACTED]" in stderr_text

        # Direct _sync_sandbox_worktree_to_host_clone edge checks: pre-existing host dir cleanup & eidos/.cache file skip
        sandbox_d = tmp_path / "sb_sync"
        host_d = tmp_path / "host_sync"
        (sandbox_d / "eidos").mkdir(parents=True)
        (sandbox_d / "eidos" / ".cache").write_text("file-sentinel", encoding="utf-8")
        (sandbox_d / "keep.txt").write_text("ok", encoding="utf-8")
        (host_d / ".git").mkdir(parents=True)
        (host_d / "old_dir").mkdir()
        (host_d / "old_dir" / "stale.txt").write_text("stale", encoding="utf-8")
        _sync_sandbox_worktree_to_host_clone(sandbox_d, host_d)
        assert not (host_d / "old_dir").exists()
        assert (host_d / "keep.txt").read_text(encoding="utf-8") == "ok"
        assert not (host_d / "eidos" / ".cache").exists()

        # Directory symlink and nested .git file in sandbox rejected
        bad_dir_link = tmp_path / "sb_dirlink"
        bad_dir_link.mkdir()
        (bad_dir_link / "linked_dir").symlink_to(tmp_path)
        with pytest.raises(RuntimeError, match="directory symlink"):
            _sync_sandbox_worktree_to_host_clone(bad_dir_link, host_d)

        bad_nested_git_file = tmp_path / "sb_gitfile"
        (bad_nested_git_file / "sub").mkdir(parents=True)
        (bad_nested_git_file / "sub" / ".git").write_text("gitdir: /etc", encoding="utf-8")
        with pytest.raises(RuntimeError, match=r"nested \.git entry"):
            _sync_sandbox_worktree_to_host_clone(bad_nested_git_file, host_d)
    finally:
        server.shutdown()
        server.server_close()
