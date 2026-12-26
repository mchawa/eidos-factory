"""Unit tests for KubernetesSandboxRunner, manifest hardening, git bundles, and KubernetesStageSandboxRunner."""

from __future__ import annotations

import asyncio
import base64
import subprocess
from pathlib import Path

import httpx
import orjson
import pytest
from pydantic import ValidationError

from factory_core.adapters.base import AdapterRequest
from factory_core.runner.k8s_runner import (
    K8sRunConfig,
    KubernetesSandboxRunner,
    _build_git_bundle,
    _extract_seed_state,
    _resolve_in_cluster_connection,
    build_k8s_job_manifest,
    parse_k8s_patch_output,
)
from worker.services.executor import KubernetesStageSandboxRunner


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-m", "initial")
    return path


def test_k8s_run_config_validation_and_ipv6_in_cluster_url(tmp_path: Path) -> None:
    """Validate K8sRunConfig hardening guards, IPv6 KUBERNETES_SERVICE_HOST bracketing, and fail-closed inputs."""
    cfg = K8sRunConfig()
    assert cfg.namespace == "eidos-factory"
    assert cfg.image == "ghcr.io/mchawa/eidos-factory/worker:0.1"
    assert cfg.runtime_class_name == "gvisor"
    assert cfg.run_as_user == 1000

    # IPv6 KUBERNETES_SERVICE_HOST is bracketed cleanly.
    token_file = tmp_path / "sa-token"
    token_file.write_text("tok-v1\n", encoding="utf-8")
    ipv6_cfg = K8sRunConfig(sa_token_path=token_file)
    base_url, tok, _ = _resolve_in_cluster_connection(
        ipv6_cfg, env={"KUBERNETES_SERVICE_HOST": "fd00::1", "KUBERNETES_SERVICE_PORT": "6443"}
    )
    assert base_url == "https://[fd00::1]:6443"
    assert tok == "tok-v1"

    with pytest.raises(ValidationError):
        K8sRunConfig(namespace="INVALID_NS")
    with pytest.raises(ValidationError):
        K8sRunConfig(image="bad image with spaces")
    with pytest.raises(ValidationError):
        K8sRunConfig(base_ref="../escape")
    with pytest.raises(ValidationError):
        K8sRunConfig(runtime_class_name="Bad_Class")
    with pytest.raises(ValidationError):
        K8sRunConfig(worker_secret_name="eidos-factory-control-secrets")
    with pytest.raises(ValidationError):
        K8sRunConfig(run_as_user=0)
    with pytest.raises(ValidationError):
        K8sRunConfig(repo_clone_url="http://example.com/repo.git")
    with pytest.raises(ValidationError):
        K8sRunConfig(repo_clone_url="https://user:pass@example.com/repo.git")
    with pytest.raises(ValidationError):
        K8sRunConfig(api_server_url="http://10.0.0.1:8080")
    with pytest.raises(ValidationError):
        K8sRunConfig(memory_limit="4GB-invalid")


@pytest.mark.invariant
def test_k8s_job_manifest_hardening_and_single_secret_ref(tmp_path: Path) -> None:
    """Verify INV-K8S-SANDBOX-ISOLATION: non-root, readOnlyRootFilesystem, seccomp, adapter env, single secretKeyRef, and control-plane Secret rejection."""
    req = AdapterRequest(
        prompt="Fix bug",
        workspace=tmp_path,
        provider="google",
        model="gemini-2.5-pro",
        api_key_env="GEMINI_API_KEY",
        timeout_seconds=120,
        max_turns=25,
        max_tool_repetitions=6,
        read_only=False,
        extra_env={"CUSTOM_FLAG": "yes"},
    )
    cfg = K8sRunConfig(namespace="factory-ns", runtime_class_name="gvisor")
    nonce = "0123456789abcdef0123456789abcdef"
    manifest = build_k8s_job_manifest(
        req,
        config=cfg,
        job_name="eidos-sandbox-abc123",
        patch_nonce=nonce,
        bundle_configmap_name="eidos-bundle-abc123",
    )

    assert manifest["kind"] == "Job"
    assert manifest["spec"]["backoffLimit"] == 0
    assert manifest["spec"]["activeDeadlineSeconds"] == 120

    pod_spec = manifest["spec"]["template"]["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    assert pod_spec["runtimeClassName"] == "gvisor"
    assert pod_spec["securityContext"]["runAsNonRoot"] is True
    assert pod_spec["securityContext"]["runAsUser"] == 1000
    assert pod_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}

    worker = pod_spec["containers"][0]
    assert "envFrom" not in worker
    assert worker["command"][0] == "bash"
    assert f"---EIDOS-FACTORY-STDOUT-BEGIN-{nonce}---" in worker["command"][2]
    assert f"---EIDOS-FACTORY-STDERR-BEGIN-{nonce}---" in worker["command"][2]
    assert f"---EIDOS-FACTORY-PATCH-BEGIN-{nonce}---" in worker["command"][2]
    assert worker["securityContext"]["allowPrivilegeEscalation"] is False
    assert worker["securityContext"]["readOnlyRootFilesystem"] is True
    assert worker["securityContext"]["capabilities"] == {"drop": ["ALL"]}

    plain_env = {e["name"]: e["value"] for e in worker["env"] if "value" in e}
    assert plain_env["GOOSE_PROVIDER"] == "google"
    assert plain_env["GOOSE_MODEL"] == "gemini-2.5-pro"
    assert plain_env["GOOSE_MODE"] == "auto"
    assert plain_env["GOOSE_MAX_TURNS"] == "25"
    assert plain_env["GOOSE_MAX_TOOL_REPETITIONS"] == "6"
    assert plain_env["CUSTOM_FLAG"] == "yes"
    assert "__eidos_k8s_secret_ref_sentinel__" not in str(manifest)

    secret_env = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in worker["env"] if "valueFrom" in e}
    assert set(secret_env) == {"GEMINI_API_KEY", "GOOGLE_API_KEY"}
    assert secret_env["GEMINI_API_KEY"] == {"name": "eidos-factory-worker-secrets", "key": "GEMINI_API_KEY"}
    assert secret_env["GOOGLE_API_KEY"] == {"name": "eidos-factory-worker-secrets", "key": "GEMINI_API_KEY"}
    assert {m["mountPath"] for m in worker["volumeMounts"]} == {"/workspace", "/tmp", "/home/worker"}

    init = pod_spec["initContainers"][0]
    assert init["name"] == "seed-workspace"
    assert "/bundle/repo.bundle" in init["command"][2]
    assert init["securityContext"]["readOnlyRootFilesystem"] is True

    # Read-only mode sets GOOSE_MODE=smart_approve, omits patch markers; clone URL + seed ConfigMap pins REPO_BASE_SHA.
    ro_req = AdapterRequest(
        prompt="Review",
        workspace=tmp_path,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
        read_only=True,
    )
    clone_cfg = K8sRunConfig(repo_clone_url="https://github.com/acme/repo.git", runtime_class_name=None)
    base_sha = "a" * 40
    ro_manifest = build_k8s_job_manifest(
        ro_req,
        config=clone_cfg,
        job_name="eidos-sandbox-ro1",
        patch_nonce=nonce,
        seed_configmap_name="eidos-seed-ro1",
        clone_base_sha=base_sha,
    )
    ro_pod = ro_manifest["spec"]["template"]["spec"]
    assert "runtimeClassName" not in ro_pod
    ro_worker = ro_pod["containers"][0]
    ro_plain_env = {e["name"]: e["value"] for e in ro_worker["env"] if "value" in e}
    assert ro_plain_env["GOOSE_MODE"] == "smart_approve"
    assert "PATCH-BEGIN" not in ro_worker["command"][2]
    ro_secret_env = {e["name"] for e in ro_worker["env"] if "valueFrom" in e}
    assert ro_secret_env == {"ANTHROPIC_API_KEY"}
    ro_init = ro_pod["initContainers"][0]
    assert "/seed/seed.diff" in ro_init["command"][2]
    assert any(e == {"name": "REPO_BASE_SHA", "value": base_sha} for e in ro_init["env"])
    assert any(v["name"] == "repo-seed" for v in ro_pod["volumes"])

    # Defense-in-depth: reject control-plane Secrets, forbidden control-plane api_key_env; support ACP + MCP secretKeyRef.
    from factory_core.adapters import McpServerSpec

    with pytest.raises(ValidationError):
        K8sRunConfig(worker_secret_name="eidos-factory-control-secrets")
    bypassed_cfg = K8sRunConfig.model_construct(worker_secret_name="eidos-factory-control-secrets")
    with pytest.raises(ValueError, match="control-plane Secrets"):
        build_k8s_job_manifest(req, config=bypassed_cfg, job_name="eidos-sandbox-1", patch_nonce=nonce)
    for bad_key in ("GITHUB_TOKEN", "DATABASE_URL"):
        bad_req = req.model_copy(update={"api_key_env": bad_key})
        with pytest.raises(ValueError):
            build_k8s_job_manifest(bad_req, config=cfg, job_name="eidos-sandbox-1", patch_nonce=nonce)
    acp_mcp_req = req.model_copy(
        update={
            "mode": "acp",
            "mcp_servers": (
                McpServerSpec(
                    slug="docs",
                    transport="streamable_http",
                    url="https://docs.example.com/mcp",
                    auth_header_name="Authorization",
                    auth_token_env="DOCS_API_KEY",
                    allowed_tools=("search",),
                ),
            ),
        }
    )
    acp_manifest = build_k8s_job_manifest(
        acp_mcp_req,
        config=cfg,
        job_name="eidos-sandbox-acp1",
        patch_nonce=nonce,
        acp_configmap_name="eidos-acp-1",
    )
    acp_worker = acp_manifest["spec"]["template"]["spec"]["containers"][0]
    assert "/opt/eidos/bin/eidos_acp_runner.py" in acp_worker["command"]
    acp_secrets = {e["name"] for e in acp_worker["env"] if "valueFrom" in e}
    assert acp_secrets == {"GEMINI_API_KEY", "GOOGLE_API_KEY", "DOCS_API_KEY"}
    assert any(m["mountPath"] == "/acp-req" and m["readOnly"] is True for m in acp_worker["volumeMounts"])
    with pytest.raises(ValueError, match="Invalid Kubernetes job name"):
        build_k8s_job_manifest(req, config=cfg, job_name="BAD_JOB", patch_nonce=nonce)
    with pytest.raises(ValueError, match="patch_nonce"):
        build_k8s_job_manifest(req, config=cfg, job_name="eidos-sandbox-1", patch_nonce="short")


def test_git_bundle_single_commit_snapshot_and_multi_commit_seed_state(tmp_path: Path) -> None:
    """_build_git_bundle creates a 1-commit root bundle; _extract_seed_state diffs refs/eidos-factory/seed-base..HEAD."""
    repo = _init_repo(tmp_path / "repo")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Unseeded repo returns (HEAD, b"") without misinterpreting existing commits as seed diffs.
    (repo / "existing.py").write_text("base = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "existing tip")
    tip_sha = _git(repo, "rev-parse", "HEAD")
    unseeded_base, unseeded_diff = _extract_seed_state(repo, "HEAD")
    assert unseeded_base == tip_sha and unseeded_diff == b""

    # Seeded repo (2 commits on top of seed-base, matching Stage 3) captures BOTH commits in one diff.
    _git(repo, "update-ref", "refs/eidos-factory/seed-base", base_sha)
    (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "second seeded commit")
    seed_base, seed_diff = _extract_seed_state(repo, "HEAD")
    assert seed_base == base_sha
    assert b"existing.py" in seed_diff and b"src.py" in seed_diff

    bundle = _build_git_bundle(repo, "HEAD")
    bundle_file = tmp_path / "repo.bundle"
    bundle_file.write_bytes(bundle)

    cloned = tmp_path / "cloned"
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "clone", "--quiet", str(bundle_file), str(cloned)],
        check=True,
    )
    assert (cloned / "README.md").read_text(encoding="utf-8") == "# Demo\n"
    assert (cloned / "src.py").read_text(encoding="utf-8") == "x = 1\n"
    assert _git(cloned, "rev-list", "--count", "HEAD") == "1"


def test_parse_k8s_patch_output_nonce_and_fail_closed() -> None:
    """parse_k8s_patch_output isolates patch payload with per-run nonce and rejects truncated output."""
    nonce = "fedcba9876543210fedcba9876543210"
    begin = f"---EIDOS-FACTORY-PATCH-BEGIN-{nonce}---"
    end = f"---EIDOS-FACTORY-PATCH-END-{nonce}---"

    raw = f"spoofed {begin}\nfake\n{end}\nreal log\n{begin}\ndiff --git a/x b/x\n{end}\n"
    stdout, patch = parse_k8s_patch_output(raw, nonce=nonce)
    assert "real log" in stdout
    assert patch == "diff --git a/x b/x\n"

    no_marker_stdout, no_marker_patch = parse_k8s_patch_output("just stdout\n", nonce=nonce)
    assert no_marker_stdout == "just stdout\n"
    assert no_marker_patch == ""

    with pytest.raises(RuntimeError, match="Truncated patch output"):
        parse_k8s_patch_output(f"log\n{begin}\ndiff --git a/x b/x\n", nonce=nonce)


def test_k8s_sandbox_runner_http_lifecycle_token_rotation_and_stderr_isolation(tmp_path: Path) -> None:
    """Verify full lifecycle: bundle CM, Job, SA token rotation, stderr isolation, patch extraction, and cleanup."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add app")

    token_file = tmp_path / "sa-token"
    token_file.write_text("sa-token-v1", encoding="utf-8")

    events: list[tuple[str, str]] = []
    seen_auth_headers: list[str] = []
    poll_count = {"n": 0}
    captured_nonce = {"val": ""}
    read_only_run = {"flag": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        events.append((request.method, path))
        seen_auth_headers.append(request.headers.get("Authorization", ""))
        if request.method == "POST" and path.endswith("/configmaps"):
            body = orjson.loads(request.content)
            cm_name = body["metadata"]["name"]
            if cm_name.startswith("eidos-acp-"):
                assert "request.json" in body["data"]
                parsed = orjson.loads(body["data"]["request.json"])
                assert parsed["command"] == ["goose", "acp"]
                assert parsed["session_cwd"] == "/workspace"
                assert parsed["secret_env_keys"] == ["ANTHROPIC_API_KEY"]
                assert "sk-ant" not in body["data"]["request.json"]
            else:
                assert "repo.bundle" in body["binaryData"]
                assert base64.b64decode(body["binaryData"]["repo.bundle"]).startswith(b"# v2 git bundle")
            return httpx.Response(201, json={"metadata": body["metadata"]})
        if request.method == "POST" and path.endswith("/jobs"):
            body = orjson.loads(request.content)
            script = body["spec"]["template"]["spec"]["containers"][0]["command"][2]
            marker_prefix = "---EIDOS-FACTORY-STDOUT-BEGIN-"
            start = script.index(marker_prefix) + len(marker_prefix)
            captured_nonce["val"] = script[start : start + 32]
            read_only_run["flag"] = "PATCH-BEGIN" not in script
            return httpx.Response(201, json={"metadata": body["metadata"]})
        if request.method == "GET" and "/jobs/" in path:
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                # Simulate kubelet projected SA token rotation mid-Job!
                token_file.write_text("sa-token-v2", encoding="utf-8")
                return httpx.Response(200, json={"status": {"active": 1}})
            return httpx.Response(200, json={"status": {"succeeded": 1}})
        if request.method == "GET" and path.endswith("/pods"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {"name": "eidos-sandbox-pod-1"},
                            "status": {
                                "containerStatuses": [{"name": "worker", "state": {"terminated": {"exitCode": 0}}}]
                            },
                        }
                    ]
                },
            )
        if request.method == "GET" and path.endswith("/log"):
            assert request.url.params.get("container") == "worker"
            assert request.url.params.get("limitBytes") == "2000000"
            n = captured_nonce["val"]
            if read_only_run["flag"]:
                text = (
                    f"---EIDOS-FACTORY-STDOUT-BEGIN-{n}---\n"
                    '{"approved": true, "reason": "clean"}\n'
                    f"---EIDOS-FACTORY-STDOUT-END-{n}---\n"
                    f"---EIDOS-FACTORY-STDERR-BEGIN-{n}---\n"
                    "WARNING: noisy goose stderr line\n"
                    f"---EIDOS-FACTORY-STDERR-END-{n}---\n"
                )
                return httpx.Response(200, text=text)
            patch = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n"
            text = (
                f"---EIDOS-FACTORY-STDOUT-BEGIN-{n}---\n"
                "harness ok\n"
                f"---EIDOS-FACTORY-STDOUT-END-{n}---\n"
                f"---EIDOS-FACTORY-STDERR-BEGIN-{n}---\n"
                "minor stderr warning\n"
                f"---EIDOS-FACTORY-STDERR-END-{n}---\n"
                f"---EIDOS-FACTORY-PATCH-BEGIN-{n}---\n"
                f"{patch}"
                f"---EIDOS-FACTORY-PATCH-END-{n}---\n"
            )
            return httpx.Response(200, text=text)
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(404, json={"message": "unexpected"})

    cfg = K8sRunConfig(
        api_server_url="https://kubernetes.default.svc",
        sa_token_path=token_file,
        poll_interval_seconds=0.01,
    )
    req = AdapterRequest(
        prompt="Update value",
        workspace=repo,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
    )

    async def _run_all() -> None:
        async with KubernetesSandboxRunner(config=cfg, transport=httpx.MockTransport(_handler)) as runner:
            # Runtime base_ref validation rejects traversal before hitting API.
            with pytest.raises(ValueError, match="Invalid git base_ref"):
                await runner.run(req, base_ref="../evil")

            res = await runner.run(req, base_ref="HEAD")
            assert res.exit_code == 0
            assert res.timed_out is False
            assert res.stdout == "harness ok"
            assert res.stderr == "minor stderr warning"
            assert "+value = 2" in res.patch_text

            # Verify KubernetesStageSandboxRunner extracts real FileChange entries & preserves isolated stderr.
            poll_count["n"] = 0
            stage_runner = KubernetesStageSandboxRunner(runner=runner)
            stage_out = await stage_runner.run_stage(
                role="builder",
                prompt="Update value",
                repo_path=repo,
                base_ref="HEAD",
                provider="anthropic",
                model="claude-sonnet-4-6",
                api_key_env="ANTHROPIC_API_KEY",
                read_only=False,
                timeout_seconds=60,
                max_turns=5,
            )
            assert stage_out.exit_code == 0
            assert stage_out.stderr == "minor stderr warning"
            assert len(stage_out.file_changes) == 1
            assert stage_out.file_changes[0].path == "app.py"
            assert stage_out.file_changes[0].content == "value = 2\n"

            # Read-only review stage keeps pure JSON stdout free of stderr noise!
            poll_count["n"] = 0
            ro_out = await stage_runner.run_stage(
                role="reviewer",
                prompt="Review",
                repo_path=repo,
                base_ref="HEAD",
                provider="anthropic",
                model="claude-sonnet-4-6",
                api_key_env="ANTHROPIC_API_KEY",
                read_only=True,
                timeout_seconds=60,
                max_turns=5,
            )
            assert orjson.loads(ro_out.stdout) == {"approved": True, "reason": "clean"}
            assert "noisy goose stderr line" in ro_out.stderr
            assert ro_out.file_changes == ()

    asyncio.run(_run_all())

    # Confirm rotated SA token was picked up seamlessly without restarting the runner.
    assert "Bearer sa-token-v1" in seen_auth_headers
    assert "Bearer sa-token-v2" in seen_auth_headers

    # Confirm Job, bundle ConfigMap, and ACP request ConfigMap deletions happened unconditionally.
    deleted_paths = [p for m, p in events if m == "DELETE"]
    assert any("/jobs/eidos-sandbox-" in p for p in deleted_paths)
    assert any("/configmaps/eidos-bundle-" in p for p in deleted_paths)
    assert any("/configmaps/eidos-acp-" in p for p in deleted_paths)


def test_k8s_sandbox_runner_deadline_exceeded_seed_and_fail_closed_logs(tmp_path: Path) -> None:
    """Verify DeadlineExceeded handling, multi-commit seed ConfigMap cleanup, and fail-closed log/marker errors."""
    repo = _init_repo(tmp_path / "repo")
    base_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/eidos-factory/seed-base", base_sha)
    (repo / "delta.md").write_text("# Seeded Delta\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed delta")

    seen: list[tuple[str, str]] = []

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/configmaps"):
            body = orjson.loads(request.content)
            cm_name = body["metadata"]["name"]
            if cm_name.startswith("eidos-acp-"):
                assert "request.json" in body["data"]
            else:
                assert "seed.diff" in body["binaryData"]
            return httpx.Response(201, json={"metadata": body["metadata"]})
        if request.method == "POST" and request.url.path.endswith("/jobs"):
            return httpx.Response(201, json={"metadata": {"name": "j"}})
        if request.method == "GET" and "/jobs/" in request.url.path:
            return httpx.Response(
                200,
                json={"status": {"failed": 1, "conditions": [{"type": "Failed", "reason": "DeadlineExceeded"}]}},
            )
        if request.method == "GET" and request.url.path.endswith("/pods"):
            return httpx.Response(200, json={"items": []})
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(500)

    cfg = K8sRunConfig(
        api_server_url="https://kubernetes.default.svc",
        bearer_token="sa-token-xyz",
        repo_clone_url="https://github.com/acme/big-repo.git",
        poll_interval_seconds=0.01,
    )
    req = AdapterRequest(
        prompt="Long task",
        workspace=repo,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
    )

    async def _run_timeout() -> None:
        runner = KubernetesSandboxRunner(config=cfg, transport=httpx.MockTransport(_timeout_handler))
        try:
            res = await runner.run(req, base_ref="HEAD")
            assert res.timed_out is True
            assert res.exit_code == 124
            assert res.patch_text == ""
        finally:
            await runner.aclose()

    asyncio.run(_run_timeout())
    deleted = [p for m, p in seen if m == "DELETE"]
    assert any("/jobs/eidos-sandbox-" in p for p in deleted)
    assert any("/configmaps/eidos-seed-" in p for p in deleted)
    assert any("/configmaps/eidos-acp-" in p for p in deleted)

    # Non-200 /log fetch or missing PATCH marker on exit_code=0 fails closed instead of silently returning empty patch.
    def _missing_patch_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(201, json={})
        if request.method == "GET" and "/jobs/" in request.url.path:
            return httpx.Response(200, json={"status": {"succeeded": 1}})
        if request.method == "GET" and request.url.path.endswith("/pods"):
            return httpx.Response(200, json={"items": [{"metadata": {"name": "pod-1"}, "status": {}}]})
        if request.method == "GET" and request.url.path.endswith("/log"):
            return httpx.Response(200, text="truncated output with no markers")
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        return httpx.Response(500)

    async def _run_missing_patch() -> None:
        async with KubernetesSandboxRunner(config=cfg, transport=httpx.MockTransport(_missing_patch_handler)) as runner:
            with pytest.raises(RuntimeError, match="Missing patch begin marker"):
                await runner.run(req, base_ref="HEAD")

    asyncio.run(_run_missing_patch())

    # Error during Job POST still cleans up the already-created seed ConfigMap.
    cm_cleanup: list[str] = []

    def _job_fail_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/configmaps"):
            return httpx.Response(201, json={})
        if request.method == "POST" and request.url.path.endswith("/jobs"):
            return httpx.Response(403, json={"message": "forbidden"})
        if request.method == "DELETE":
            cm_cleanup.append(request.url.path)
            return httpx.Response(200, json={})
        return httpx.Response(500)

    async def _run_fail() -> None:
        async with KubernetesSandboxRunner(config=cfg, transport=httpx.MockTransport(_job_fail_handler)) as runner:
            with pytest.raises(RuntimeError, match="Job create failed"):
                await runner.run(req, base_ref="HEAD")

    asyncio.run(_run_fail())
    assert any("/configmaps/eidos-seed-" in p for p in cm_cleanup)


def test_k8s_streaming_seed_index_snapshot_script_and_per_run_repo_id(tmp_path: Path) -> None:
    """Cover Findings #13 & #27 (streaming K8s snapshot seeding + ZstdError fail-open) and Finding #7 (per-run repo_id)."""
    import gzip
    import hashlib
    import http.server
    import sys
    import threading
    import urllib.parse
    from typing import Any

    from compression import zstd

    # Build a K8s Job manifest with index_service_url + index_repo_id and extract the real initContainer Python script.
    req = AdapterRequest(
        prompt="Run with remote index",
        workspace=tmp_path,
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key_env="ANTHROPIC_API_KEY",
    )
    idx_cfg = K8sRunConfig(
        index_service_url="http://index-service.local:8081",
        index_read_secret_name="eidos-index-read-secret",
        index_repo_id=7,
    )
    manifest = build_k8s_job_manifest(
        req,
        config=idx_cfg,
        job_name="eidos-sandbox-idx1",
        patch_nonce="0123456789abcdef0123456789abcdef",
        clone_base_sha="a" * 40,
    )
    inits = manifest["spec"]["template"]["spec"]["initContainers"]
    seed_init = next(c for c in inits if c["name"] == "seed-index-snapshot")
    raw_script = seed_init["command"][2]
    assert "ZstdDecompressor" in raw_script and "ZstdError" in raw_script
    assert "t.write_bytes(bytes(out))" not in raw_script

    # Execute the generated streaming script against a real local HTTP server for zstd, gzip, and all failure modes.
    sqlite_payload = b"SQLite format 3\x00" + (b"0123456789abcdef" * 20_000)  # >320 KiB to test multi-chunk streaming
    expected_sha256 = hashlib.sha256(sqlite_payload).hexdigest()
    zstd_bytes = zstd.compress(sqlite_payload)
    zstd_wire_sha = hashlib.sha256(zstd_bytes).hexdigest()
    gzip_bytes = gzip.compress(sqlite_payload)
    gzip_wire_sha = hashlib.sha256(gzip_bytes).hexdigest()

    state: dict[str, Any] = {"mode": "zstd", "requests": []}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            sha_param = urllib.parse.parse_qs(parsed.query).get("sha", [""])[0]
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
                    self._send(404, b"miss", {})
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
            elif mode == "corrupt_zstd":
                self._send(
                    200,
                    b"not valid zstd frame",
                    {"X-Eidos-Snapshot-Encoding": "zstd", "X-Eidos-Snapshot-SHA256": expected_sha256},
                )
            elif mode == "truncated_zstd":
                self._send(
                    200,
                    zstd_bytes[:8],
                    {"X-Eidos-Snapshot-Encoding": "zstd", "X-Eidos-Snapshot-SHA256": expected_sha256},
                )
            elif mode == "corrupt_gzip":
                self._send(
                    200,
                    b"not valid gzip data",
                    {"X-Eidos-Snapshot-Encoding": "gzip", "X-Eidos-Snapshot-SHA256": expected_sha256},
                )
            elif mode == "sha_mismatch":
                self._send(
                    200,
                    zstd_bytes,
                    {"X-Eidos-Snapshot-Encoding": "zstd", "X-Eidos-Snapshot-SHA256": "0" * 64},
                )
            elif mode == "wire_mismatch":
                self._send(
                    200,
                    zstd_bytes,
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": expected_sha256,
                        "X-Eidos-Snapshot-Wire-SHA256": "f" * 64,
                    },
                )
            elif mode == "not_sqlite":
                bad_data = b"NOT SQLITE" * 100
                self._send(
                    200,
                    zstd.compress(bad_data),
                    {
                        "X-Eidos-Snapshot-Encoding": "zstd",
                        "X-Eidos-Snapshot-SHA256": hashlib.sha256(bad_data).hexdigest(),
                    },
                )
            else:
                self._send(500, b"err", {})

        def _send(self, code: int, body: bytes, hdrs: dict[str, str]) -> None:
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    def _exec_seed(cache_dir: Path, *, max_bytes: int | None = None) -> subprocess.CompletedProcess[str]:
        script = raw_script.replace("'/workspace/eidos/.cache'", repr(str(cache_dir)))
        if max_bytes is not None:
            script = script.replace("MAX = 536870912", f"MAX = {max_bytes}")
        env = {
            "EIDOS_FACTORY_URL": base_url,
            "EIDOS_INDEX_REPO_ID": "7",
            "EIDOS_INDEX_SHA": "a" * 40,
            "EIDOS_FACTORY_INDEX_TOKEN": "read-tok-k8s",
        }
        return subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=15)

    try:
        # 1. Valid multi-chunk zstd streams directly to disk
        c_zstd = tmp_path / "cache_zstd"
        p1 = _exec_seed(c_zstd)
        assert p1.returncode == 0, p1.stderr
        assert (c_zstd / "index.db").read_bytes() == sqlite_payload
        assert not (c_zstd / ".index.db.tmp").exists()
        assert state["requests"][-1] == ("/v1/repos/7/index-snapshot", "a" * 40, "Bearer read-tok-k8s")

        # 2. Valid multi-chunk gzip with 404->latest fallback
        state["mode"] = "gzip_fallback"
        c_gzip = tmp_path / "cache_gzip"
        p2 = _exec_seed(c_gzip)
        assert p2.returncode == 0, p2.stderr
        assert (c_gzip / "index.db").read_bytes() == sqlite_payload
        assert not (c_gzip / ".index.db.tmp").exists()

        # 3. Corrupt zstd (ZstdError), truncated zstd, corrupt gzip, SHA/wire/magic/HTTP errors all fail open & clean .tmp
        for fail_mode in (
            "corrupt_zstd",
            "truncated_zstd",
            "corrupt_gzip",
            "sha_mismatch",
            "wire_mismatch",
            "not_sqlite",
            "http_500",
        ):
            state["mode"] = fail_mode
            c_fail = tmp_path / f"cache_{fail_mode}"
            pf = _exec_seed(c_fail)
            assert pf.returncode == 0, (fail_mode, pf.stderr)
            assert not (c_fail / "index.db").exists()
            assert not (c_fail / ".index.db.tmp").exists()

        # 4. Oversized uncompressed stream aborted cleanly without writing index.db or leaving .tmp
        state["mode"] = "zstd"
        c_big = tmp_path / "cache_oversized"
        pb = _exec_seed(c_big, max_bytes=100_000)
        assert pb.returncode == 0, pb.stderr
        assert not (c_big / "index.db").exists()
        assert not (c_big / ".index.db.tmp").exists()
    finally:
        server.shutdown()
        server.server_close()

    # Finding #7: Multi-repo KubernetesStageSandboxRunner (index_repo_id=None on base config) propagates per-ticket repo_id
    repo = _init_repo(tmp_path / "k8s_repo")
    seen_job_repo_ids: list[str] = []
    captured_nonce = {"val": ""}

    def _k8s_multi_repo_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/configmaps"):
            return httpx.Response(201, json={"metadata": orjson.loads(request.content)["metadata"]})
        if request.method == "POST" and path.endswith("/jobs"):
            body = orjson.loads(request.content)
            inits_list = body["spec"]["template"]["spec"].get("initContainers", [])
            idx_init = next(c for c in inits_list if c["name"] == "seed-index-snapshot")
            env_map = {e["name"]: e.get("value") for e in idx_init["env"]}
            seen_job_repo_ids.append(str(env_map["EIDOS_INDEX_REPO_ID"]))
            script = body["spec"]["template"]["spec"]["containers"][0]["command"][2]
            prefix = "---EIDOS-FACTORY-STDOUT-BEGIN-"
            start = script.index(prefix) + len(prefix)
            captured_nonce["val"] = script[start : start + 32]
            return httpx.Response(201, json={"metadata": body["metadata"]})
        if request.method == "GET" and "/jobs/" in path:
            return httpx.Response(200, json={"status": {"succeeded": 1}})
        if request.method == "GET" and path.endswith("/pods"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {"name": "pod-multi"},
                            "status": {
                                "containerStatuses": [{"name": "worker", "state": {"terminated": {"exitCode": 0}}}]
                            },
                        }
                    ]
                },
            )
        if request.method == "GET" and path.endswith("/log"):
            n = captured_nonce["val"]
            return httpx.Response(
                200,
                text=(
                    f"---EIDOS-FACTORY-STDOUT-BEGIN-{n}---\nok\n---EIDOS-FACTORY-STDOUT-END-{n}---\n"
                    f"---EIDOS-FACTORY-STDERR-BEGIN-{n}---\n---EIDOS-FACTORY-STDERR-END-{n}---\n"
                ),
            )
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(404)

    multi_cfg = K8sRunConfig(
        api_server_url="https://kubernetes.default.svc",
        bearer_token="sa-tok",
        poll_interval_seconds=0.01,
        index_service_url="http://index-service:8081",
        index_repo_id=None,
    )

    async def _run_multi() -> None:
        async with KubernetesSandboxRunner(
            config=multi_cfg, transport=httpx.MockTransport(_k8s_multi_repo_handler)
        ) as k8s_runner:
            stage_runner = KubernetesStageSandboxRunner(k8s_config=multi_cfg, runner=k8s_runner)
            for rid in (42, 99):
                out = await stage_runner.run_stage(
                    role="reviewer",
                    prompt="Review",
                    repo_path=repo,
                    base_ref="HEAD",
                    provider="anthropic",
                    model="claude-sonnet-4-6",
                    api_key_env="ANTHROPIC_API_KEY",
                    read_only=True,
                    timeout_seconds=60,
                    max_turns=5,
                    repo_id=rid,
                )
                assert out.exit_code == 0

    asyncio.run(_run_multi())
    assert seen_job_repo_ids == ["42", "99"]
