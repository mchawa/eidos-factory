"""Hardened Kubernetes ephemeral Job sandbox runner (gVisor / agent-sandbox compatible)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_core.adapters.base import AdapterRequest, HarnessAdapter
from factory_core.adapters.goose import GooseAdapter
from factory_core.config.schema import validate_sandbox_env_key
from factory_core.contracts.mcp import validate_clone_url
from factory_core.runner.docker_runner import (
    _IMAGE_REF_RE,
    _SAFE_GIT_CONFIG_FLAGS,
    _minimal_git_env,
    _validate_index_http_url,
)

_DNS_LABEL_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_DNS_SUBDOMAIN_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
_K8S_QTY_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?(?:[numkMGTPE]|Ki|Mi|Gi|Ti|Pi|Ei)?\Z")
_SAFE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40,64}\Z")

_DEFAULT_SA_TOKEN_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_DEFAULT_SA_CA_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
_MAX_CONFIGMAP_BUNDLE_BYTES = 786_432  # 768 KiB safely under K8s 1 MiB ConfigMap limit
_CONTAINER_TMP_DIR = "/tmp"  # noqa: S108 -- isolated per-Pod emptyDir mount path inside sandbox container
_SECRET_REF_SENTINEL = "__eidos_k8s_secret_ref_sentinel__"
_MAX_CONTAINER_STDOUT_BYTES = 262_144
_MAX_CONTAINER_STDERR_BYTES = 32_768
_SEED_BASE_REF = "refs/eidos-factory/seed-base"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class K8sRunConfig(_StrictModel):
    """Resource, RBAC, and hardening settings for ephemeral Kubernetes sandbox Jobs."""

    namespace: str = Field(default="eidos-factory", min_length=1, max_length=63)
    image: str = Field(default="ghcr.io/mchawa/eidos-factory/worker:0.1", min_length=1)
    base_ref: str = Field(default="origin/main", min_length=1)
    runtime_class_name: str | None = Field(default="gvisor")
    worker_secret_name: str = Field(default="eidos-factory-worker-secrets", min_length=1, max_length=253)
    repo_clone_url: str | None = Field(default=None)
    index_service_url: str | None = Field(default=None)
    index_read_secret_name: str | None = Field(default=None, max_length=253)
    index_repo_id: int | None = Field(default=None, ge=1)
    cpu_request: str = Field(default="1", min_length=1)
    cpu_limit: str = Field(default="2", min_length=1)
    memory_request: str = Field(default="2Gi", min_length=1)
    memory_limit: str = Field(default="4Gi", min_length=1)
    ephemeral_storage_limit: str = Field(default="10Gi", min_length=1)
    run_as_user: int = Field(default=1000, ge=1)
    run_as_group: int = Field(default=1000, ge=1)
    api_server_url: str | None = Field(default=None)
    bearer_token: str | None = Field(default=None, repr=False)
    ca_cert_path: Path | None = Field(default=None)
    sa_token_path: Path | None = Field(default=None)
    poll_interval_seconds: float = Field(default=2.0, gt=0.0, le=60.0)
    ttl_seconds_after_finished: int = Field(default=300, ge=0, le=86400)
    max_log_bytes: int = Field(default=2_000_000, ge=4096, le=10_000_000)

    @field_validator("namespace")
    @classmethod
    def _validate_namespace(cls, value: str) -> str:
        if not _DNS_LABEL_RE.fullmatch(value):
            raise ValueError(f"Invalid Kubernetes namespace '{value}'.")
        return value

    @field_validator("image")
    @classmethod
    def _validate_image(cls, value: str) -> str:
        if not _IMAGE_REF_RE.fullmatch(value):
            raise ValueError(f"Invalid container image reference: '{value}'.")
        return value

    @field_validator("base_ref")
    @classmethod
    def _validate_base_ref(cls, value: str) -> str:
        if not _SAFE_REF_RE.fullmatch(value) or ".." in value:
            raise ValueError(f"Invalid git base_ref: '{value}'.")
        return value

    @field_validator("runtime_class_name")
    @classmethod
    def _validate_runtime_class(cls, value: str | None) -> str | None:
        if value is not None and not _DNS_LABEL_RE.fullmatch(value):
            raise ValueError(f"Invalid runtimeClassName '{value}'.")
        return value

    @field_validator("worker_secret_name")
    @classmethod
    def _validate_worker_secret(cls, value: str) -> str:
        if not _DNS_SUBDOMAIN_RE.fullmatch(value):
            raise ValueError(f"Invalid Kubernetes secret name '{value}'.")
        if "control" in value.lower():
            raise ValueError("Worker sandboxes must never reference control-plane Secrets.")
        return value

    @field_validator("index_read_secret_name")
    @classmethod
    def _validate_index_read_secret(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _DNS_SUBDOMAIN_RE.fullmatch(value):
            raise ValueError(f"Invalid Kubernetes index read secret name '{value}'.")
        if "control" in value.lower():
            raise ValueError("Worker sandboxes must never reference control-plane Secrets.")
        return value

    @field_validator("index_service_url")
    @classmethod
    def _validate_index_service_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_index_http_url(value)

    @field_validator("repo_clone_url")
    @classmethod
    def _validate_clone_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_clone_url(value.strip(), allow_private_host=False, allow_loopback=False)

    @field_validator("api_server_url")
    @classmethod
    def _validate_api_server_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        parsed = urlsplit(cleaned)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("api_server_url must use https://.")
        return cleaned

    @field_validator("cpu_request", "cpu_limit", "memory_request", "memory_limit", "ephemeral_storage_limit")
    @classmethod
    def _validate_qty(cls, value: str) -> str:
        if not _K8S_QTY_RE.fullmatch(value):
            raise ValueError(f"Invalid Kubernetes resource quantity '{value}'.")
        return value


class K8sJobResult(_StrictModel):
    """Normalized execution output from an ephemeral Kubernetes sandbox Job."""

    job_name: str
    namespace: str
    exit_code: int
    timed_out: bool
    stdout: str = ""
    stderr: str = ""
    patch_text: str = ""
    duration_seconds: float = Field(ge=0.0)


def _section_markers(section: str, nonce: str) -> tuple[str, str]:
    return (
        f"---EIDOS-FACTORY-{section}-BEGIN-{nonce}---",
        f"---EIDOS-FACTORY-{section}-END-{nonce}---",
    )


def _extract_marked_section(raw_log: str, section: str, nonce: str, *, required: bool = False) -> str | None:
    begin_marker, end_marker = _section_markers(section, nonce)
    begin_idx = raw_log.rfind(begin_marker)
    if begin_idx == -1:
        if required:
            raise RuntimeError(f"Missing {section.lower()} begin marker in Kubernetes sandbox pod log (truncated).")
        return None
    after_begin = begin_idx + len(begin_marker)
    if after_begin < len(raw_log) and raw_log[after_begin] == "\n":
        after_begin += 1
    end_idx = raw_log.find(end_marker, after_begin)
    if end_idx == -1:
        raise RuntimeError(f"Truncated {section.lower()} output from Kubernetes sandbox pod (missing end marker).")
    return raw_log[after_begin:end_idx]


def _parse_k8s_structured_log(raw_log: str, *, nonce: str, expect_patch: bool) -> tuple[str, str, str]:
    """Parse bounded stdout, isolated stderr, and optional patch sections using per-run nonce markers."""
    stdout_sec = _extract_marked_section(raw_log, "STDOUT", nonce, required=False)
    stderr_sec = _extract_marked_section(raw_log, "STDERR", nonce, required=False)
    patch_sec = _extract_marked_section(raw_log, "PATCH", nonce, required=expect_patch)

    if stdout_sec is not None:
        stdout = stdout_sec.rstrip("\n")
    else:
        begin_patch, _ = _section_markers("PATCH", nonce)
        patch_idx = raw_log.rfind(begin_patch)
        stdout = raw_log[:patch_idx].rstrip("\n") if patch_idx != -1 else raw_log
    stderr = (stderr_sec or "").rstrip("\n")
    patch_text = patch_sec or ""
    return stdout, stderr, patch_text


def parse_k8s_patch_output(raw_log: str, *, nonce: str) -> tuple[str, str]:
    """Split combined pod logs into (harness_stdout, patch_text) using a per-run random nonce."""
    stdout, _, patch_text = _parse_k8s_structured_log(raw_log, nonce=nonce, expect_patch=False)
    return stdout, patch_text


def _build_git_bundle(repo_path: Path, base_ref: str) -> bytes:
    """Create a self-contained single-commit root git bundle of base_ref^{tree} within ConfigMap limits."""
    git_env = _minimal_git_env()
    with tempfile.TemporaryDirectory(prefix="eidos-k8s-bundle-") as tmp:
        tmp_path = Path(tmp)
        stage_repo = tmp_path / "stage"
        bundle_path = tmp_path / "repo.bundle"
        rev_proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(repo_path.resolve()),
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{base_ref}^{{tree}}",
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if rev_proc.returncode != 0:
            raise RuntimeError(f"Cannot resolve base_ref '{base_ref}' for git bundle.")
        tree_sha = rev_proc.stdout.strip()
        clone_proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "clone",
                "--no-hardlinks",
                "--no-checkout",
                "--quiet",
                str(repo_path.resolve()),
                str(stage_repo),
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if clone_proc.returncode != 0:
            raise RuntimeError(f"git clone for bundle failed: {clone_proc.stderr.strip()[:300]}")
        commit_env = {
            **git_env,
            "GIT_AUTHOR_NAME": "eidos-factory",
            "GIT_AUTHOR_EMAIL": "eidos-factory@local",
            "GIT_COMMITTER_NAME": "eidos-factory",
            "GIT_COMMITTER_EMAIL": "eidos-factory@local",
        }
        commit_proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(stage_repo),
                "commit-tree",
                tree_sha,
                "-m",
                "eidos-factory sandbox snapshot",
            ],
            env=commit_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if commit_proc.returncode != 0:
            raise RuntimeError(f"git commit-tree for bundle failed: {commit_proc.stderr.strip()[:300]}")
        root_sha = commit_proc.stdout.strip()
        ref_proc = subprocess.run(
            ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(stage_repo), "update-ref", "refs/heads/sandbox", root_sha],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if ref_proc.returncode != 0:
            raise RuntimeError(f"git update-ref for bundle failed: {ref_proc.stderr.strip()[:300]}")
        head_proc = subprocess.run(
            ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(stage_repo), "symbolic-ref", "HEAD", "refs/heads/sandbox"],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if head_proc.returncode != 0:
            raise RuntimeError(f"git symbolic-ref for bundle failed: {head_proc.stderr.strip()[:300]}")
        proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(stage_repo),
                "bundle",
                "create",
                str(bundle_path),
                "HEAD",
                "refs/heads/sandbox",
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git bundle create failed: {(proc.stderr.strip() or proc.stdout.strip())[:300]}")
        data = bundle_path.read_bytes()
    if len(data) > _MAX_CONFIGMAP_BUNDLE_BYTES:
        raise RuntimeError(
            f"Repository git bundle ({len(data)} bytes) exceeds {_MAX_CONFIGMAP_BUNDLE_BYTES}-byte ConfigMap limit; "
            "configure --k8s-repo-clone-url for large repositories."
        )
    return data


def _extract_seed_state(repo_path: Path, base_ref: str) -> tuple[str, bytes]:
    """Return (clone_base_sha, seed_diff_bytes) using refs/eidos-factory/seed-base when present."""
    git_env = _minimal_git_env()
    resolved = str(repo_path.resolve())
    target_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-C",
            resolved,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{base_ref}^{{commit}}",
        ],
        env=git_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
        check=False,
    )
    if target_proc.returncode != 0:
        raise RuntimeError(f"Cannot resolve base_ref '{base_ref}' in workspace.")
    target_sha = target_proc.stdout.strip()

    seed_base_proc = subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", resolved, "rev-parse", "--verify", f"{_SEED_BASE_REF}^{{commit}}"],
        env=git_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
        check=False,
    )
    if seed_base_proc.returncode != 0:
        return target_sha, b""

    seed_base_sha = seed_base_proc.stdout.strip()
    if seed_base_sha == target_sha:
        return seed_base_sha, b""

    diff_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-C",
            resolved,
            "diff",
            "--no-ext-diff",
            "--binary",
            f"{seed_base_sha}..{target_sha}",
        ],
        env=git_env,
        capture_output=True,
        shell=False,
        timeout=60,
        check=False,
    )
    if diff_proc.returncode != 0:
        err = diff_proc.stderr.decode("utf-8", errors="replace").strip()[:300]
        raise RuntimeError(f"Failed to compute seed diff for Kubernetes sandbox workspace: {err}")
    if len(diff_proc.stdout) > _MAX_CONFIGMAP_BUNDLE_BYTES:
        raise RuntimeError(
            f"Staged seed diff ({len(diff_proc.stdout)} bytes) exceeds {_MAX_CONFIGMAP_BUNDLE_BYTES}-byte ConfigMap limit."
        )
    return seed_base_sha, diff_proc.stdout


def build_k8s_job_manifest(
    request: AdapterRequest,
    *,
    config: K8sRunConfig,
    adapter: HarnessAdapter | None = None,
    job_name: str,
    patch_nonce: str,
    bundle_configmap_name: str | None = None,
    seed_configmap_name: str | None = None,
    acp_configmap_name: str | None = None,
    clone_base_sha: str | None = None,
) -> dict[str, Any]:
    """Build a hardened batch/v1 Job manifest running ACP via /opt/eidos/bin/eidos_acp_runner.py with declared secretKeyRef keys."""
    if not _DNS_LABEL_RE.fullmatch(job_name):
        raise ValueError(f"Invalid Kubernetes job name '{job_name}'.")
    if not re.fullmatch(r"\A[0-9a-f]{16,64}\Z", patch_nonce):
        raise ValueError("patch_nonce must be a 16-64 char lowercase hex string.")
    if "control" in config.worker_secret_name.lower():
        raise ValueError("Worker sandboxes must never reference control-plane Secrets.")
    if config.index_read_secret_name is not None:
        if not _DNS_SUBDOMAIN_RE.fullmatch(config.index_read_secret_name):
            raise ValueError(f"Invalid Kubernetes index read secret name '{config.index_read_secret_name}'.")
        if "control" in config.index_read_secret_name.lower():
            raise ValueError("Worker sandboxes must never reference control-plane Secrets.")
    if bundle_configmap_name is not None and not _DNS_SUBDOMAIN_RE.fullmatch(bundle_configmap_name):
        raise ValueError(f"Invalid bundle ConfigMap name '{bundle_configmap_name}'.")
    if seed_configmap_name is not None and not _DNS_SUBDOMAIN_RE.fullmatch(seed_configmap_name):
        raise ValueError(f"Invalid seed ConfigMap name '{seed_configmap_name}'.")
    if acp_configmap_name is not None and not _DNS_SUBDOMAIN_RE.fullmatch(acp_configmap_name):
        raise ValueError(f"Invalid ACP request ConfigMap name '{acp_configmap_name}'.")
    if clone_base_sha is not None and not _HEX_SHA_RE.fullmatch(clone_base_sha):
        raise ValueError(f"Invalid clone_base_sha '{clone_base_sha}'.")

    api_key_env = validate_sandbox_env_key(request.api_key_env, allow_api_key=True)
    active_adapter = adapter or GooseAdapter()
    harness_cmd = list(active_adapter.build_command(request))
    if not harness_cmd:
        raise ValueError("Harness adapter returned an empty command.")

    # Populate non-secret harness configuration env vars while binding ONLY the active provider key
    # (plus GOOGLE_API_KEY alias for GEMINI_API_KEY) and explicitly declared MCP auth_token_env keys
    # via kubelet secretKeyRef (zero envFrom, zero control-plane Secret refs).
    host_sentinels: dict[str, str] = {api_key_env: _SECRET_REF_SENTINEL}
    secret_env_to_key: dict[str, str] = {api_key_env: api_key_env}
    if api_key_env == "GEMINI_API_KEY" and active_adapter.name == "goose":
        secret_env_to_key["GOOGLE_API_KEY"] = api_key_env
    for srv in request.mcp_servers:
        if srv.auth_token_env:
            validated_mcp_env = validate_sandbox_env_key(srv.auth_token_env, allow_api_key=True)
            if validated_mcp_env not in secret_env_to_key:
                host_sentinels[validated_mcp_env] = _SECRET_REF_SENTINEL
                secret_env_to_key[validated_mcp_env] = validated_mcp_env

    adapter_env = active_adapter.build_env(request, host_env=host_sentinels)

    fixed_paths: dict[str, str] = {
        "HOME": "/home/worker",
        "XDG_CONFIG_HOME": "/home/worker/.config",
        "XDG_DATA_HOME": "/home/worker/.local/share",
        "XDG_CACHE_HOME": "/home/worker/.cache",
        "TMPDIR": _CONTAINER_TMP_DIR,
    }
    container_env: list[dict[str, Any]] = [{"name": k, "value": v} for k, v in fixed_paths.items()]
    emitted_keys: set[str] = set(fixed_paths)
    for key in sorted(adapter_env):
        if key in emitted_keys:
            continue
        if key in secret_env_to_key:
            container_env.append(
                {
                    "name": key,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": config.worker_secret_name,
                            "key": secret_env_to_key[key],
                        }
                    },
                }
            )
            emitted_keys.add(key)
        else:
            val = adapter_env[key]
            if val == _SECRET_REF_SENTINEL:
                raise ValueError(f"Refusing to emit literal secret sentinel for env key '{key}'.")
            container_env.append({"name": key, "value": val})
            emitted_keys.add(key)
    for key in sorted(secret_env_to_key):
        if key not in emitted_keys:
            container_env.append(
                {
                    "name": key,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": config.worker_secret_name,
                            "key": secret_env_to_key[key],
                        }
                    },
                }
            )
            emitted_keys.add(key)

    if config.index_service_url is not None and "EIDOS_FACTORY_URL" not in emitted_keys:
        container_env.append({"name": "EIDOS_FACTORY_URL", "value": config.index_service_url})
        emitted_keys.add("EIDOS_FACTORY_URL")
    if (
        config.index_service_url is not None
        and config.index_read_secret_name is not None
        and "EIDOS_FACTORY_INDEX_TOKEN" not in emitted_keys
    ):
        container_env.append(
            {
                "name": "EIDOS_FACTORY_INDEX_TOKEN",
                "valueFrom": {
                    "secretKeyRef": {
                        "name": config.index_read_secret_name,
                        "key": "INDEX_READ_TOKEN",
                        "optional": True,
                    }
                },
            }
        )
        emitted_keys.add("EIDOS_FACTORY_INDEX_TOKEN")

    runner_cmd = ["python3", "/opt/eidos/bin/eidos_acp_runner.py", "/acp-req/request.json"]

    stdout_begin, stdout_end = _section_markers("STDOUT", patch_nonce)
    stderr_begin, stderr_end = _section_markers("STDERR", patch_nonce)
    patch_begin, patch_end = _section_markers("PATCH", patch_nonce)
    base_capture = (
        'set -u; cd /workspace; "$@" >/tmp/harness.out 2>/tmp/harness.err; rc=$?; '
        f"printf '\\n{stdout_begin}\\n'; tail -c {_MAX_CONTAINER_STDOUT_BYTES} /tmp/harness.out; printf '\\n{stdout_end}\\n'; "
        f"printf '{stderr_begin}\\n'; tail -c {_MAX_CONTAINER_STDERR_BYTES} /tmp/harness.err; printf '\\n{stderr_end}\\n'; "
    )
    if request.read_only:
        main_script = f'{base_capture}exit "$rc"'
    else:
        main_script = (
            f"{base_capture}"
            'if [ "$rc" -eq 0 ] && [ -d /workspace/.git ]; then '
            "git -c core.hooksPath=/dev/null -c core.fsmonitor=false ls-files --others --exclude-standard -z "
            "-- . ':(exclude)eidos/.cache' ':(exclude)eidos/.cache/**' "
            '| while IFS= read -r -d "" f; do [ ! -L "$f" ] && [ -f "$f" ] && '
            'git -c core.hooksPath=/dev/null add -N -- "$f" || true; done; '
            "git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.quotepath=false "
            "-c diff.mnemonicPrefix=false -c diff.noprefix=false diff --no-ext-diff --binary HEAD "
            "-- . ':(exclude)eidos/.cache' ':(exclude)eidos/.cache/**' "
            ">/tmp/patch.diff 2>/tmp/git.err; diff_rc=$?; "
            'if [ "$diff_rc" -ne 0 ]; then exit "$diff_rc"; fi; '
            f"printf '{patch_begin}\\n'; cat /tmp/patch.diff; printf '{patch_end}\\n'; "
            'fi; exit "$rc"'
        )

    container_security: dict[str, Any] = {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    volumes: list[dict[str, Any]] = [
        {"name": "workspace", "emptyDir": {"sizeLimit": config.ephemeral_storage_limit}},
        {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}},
        {"name": "worker-home", "emptyDir": {"sizeLimit": "1Gi"}},
    ]
    base_mounts: list[dict[str, Any]] = [
        {"name": "workspace", "mountPath": "/workspace"},
        {"name": "tmp", "mountPath": _CONTAINER_TMP_DIR},
        {"name": "worker-home", "mountPath": "/home/worker"},
    ]

    init_containers: list[dict[str, Any]] = []
    if bundle_configmap_name is not None:
        volumes.append({"name": "repo-bundle", "configMap": {"name": bundle_configmap_name}})
        init_containers.append(
            {
                "name": "seed-workspace",
                "image": config.image,
                "command": [
                    "sh",
                    "-c",
                    (
                        "set -eu; "
                        "git -c protocol.ext.allow=never -c protocol.file.allow=always "
                        "clone --quiet /bundle/repo.bundle /workspace; "
                        "git -C /workspace remote remove origin || true"
                    ),
                ],
                "env": [
                    {"name": "HOME", "value": "/home/worker"},
                    {"name": "TMPDIR", "value": _CONTAINER_TMP_DIR},
                ],
                "securityContext": container_security,
                "resources": {
                    "requests": {"cpu": "100m", "memory": "128Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
                "volumeMounts": [
                    *base_mounts,
                    {"name": "repo-bundle", "mountPath": "/bundle", "readOnly": True},
                ],
            }
        )
    elif config.repo_clone_url is not None:
        init_mounts = list(base_mounts)
        init_env: list[dict[str, Any]] = [
            {"name": "HOME", "value": "/home/worker"},
            {"name": "TMPDIR", "value": _CONTAINER_TMP_DIR},
            {"name": "REPO_CLONE_URL", "value": config.repo_clone_url},
        ]
        if clone_base_sha is not None:
            init_env.append({"name": "REPO_BASE_SHA", "value": clone_base_sha})
            seed_script = (
                "set -eu; "
                "git -c protocol.ext.allow=never -c protocol.file.allow=never init -q /workspace; "
                'git -C /workspace remote add origin "$REPO_CLONE_URL"; '
                "(git -c protocol.ext.allow=never -c protocol.file.allow=never -C /workspace fetch --depth 1 origin "
                '"$REPO_BASE_SHA" || git -c protocol.ext.allow=never -c protocol.file.allow=never -C /workspace '
                "fetch --depth 1 origin); "
                'git -C /workspace checkout --quiet --detach "$REPO_BASE_SHA"; '
            )
        else:
            seed_script = (
                "set -eu; "
                "git -c protocol.ext.allow=never -c protocol.file.allow=never "
                'clone --depth 1 -- "$REPO_CLONE_URL" /workspace; '
            )
        if seed_configmap_name is not None:
            volumes.append({"name": "repo-seed", "configMap": {"name": seed_configmap_name}})
            init_mounts.append({"name": "repo-seed", "mountPath": "/seed", "readOnly": True})
            seed_script += (
                "git -c core.hooksPath=/dev/null -C /workspace apply --index /seed/seed.diff; "
                "git -c core.hooksPath=/dev/null -c user.name=eidos-factory -c user.email=eidos-factory@local "
                '-C /workspace commit --quiet --no-gpg-sign -m "eidos-factory seed"; '
            )
        seed_script += "git -C /workspace remote remove origin || true"
        init_containers.append(
            {
                "name": "seed-workspace",
                "image": config.image,
                "command": ["sh", "-c", seed_script],
                "env": init_env,
                "securityContext": container_security,
                "resources": {
                    "requests": {"cpu": "100m", "memory": "128Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
                "volumeMounts": init_mounts,
            }
        )

    if config.index_service_url is not None and config.index_repo_id is not None:
        snap_env: list[dict[str, Any]] = [
            {"name": "HOME", "value": "/home/worker"},
            {"name": "TMPDIR", "value": _CONTAINER_TMP_DIR},
            {"name": "EIDOS_FACTORY_URL", "value": config.index_service_url},
            {"name": "EIDOS_INDEX_REPO_ID", "value": str(config.index_repo_id)},
            {"name": "EIDOS_INDEX_SHA", "value": clone_base_sha or "latest"},
        ]
        if config.index_read_secret_name is not None:
            snap_env.append(
                {
                    "name": "EIDOS_FACTORY_INDEX_TOKEN",
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": config.index_read_secret_name,
                            "key": "INDEX_READ_TOKEN",
                            "optional": True,
                        }
                    },
                }
            )
        seed_index_py = (
            "import hashlib, os, pathlib, urllib.request, zlib\n"
            "from compression import zstd\n"
            "def _main():\n"
            "  MAX = 536870912\n"
            "  CHUNK = 65536\n"
            "  OUT_MAX = 262144\n"
            "  base = os.environ['EIDOS_FACTORY_URL'].rstrip('/')\n"
            "  rid = os.environ['EIDOS_INDEX_REPO_ID']\n"
            "  sha = os.environ.get('EIDOS_INDEX_SHA') or 'latest'\n"
            "  tok = os.environ.get('EIDOS_FACTORY_INDEX_TOKEN', '').strip()\n"
            "  hdrs = {'Accept': 'application/octet-stream'}\n"
            "  if tok: hdrs['Authorization'] = f'Bearer {tok}'\n"
            "  p = pathlib.Path('/workspace/eidos/.cache')\n"
            "  t = p / '.index.db.tmp'\n"
            "  for s in (sha, 'latest'):\n"
            "    committed = False\n"
            "    try:\n"
            "      req = urllib.request.Request(f'{base}/v1/repos/{rid}/index-snapshot?sha={s}&encoding=zstd', headers=hdrs)\n"
            "      with urllib.request.urlopen(req, timeout=15) as r:\n"
            "        rh = {k.lower(): v.strip() for k, v in r.headers.items()}\n"
            "        ew = rh.get('x-eidos-snapshot-wire-sha256', '').lower()\n"
            "        es = rh.get('x-eidos-snapshot-sha256', '').lower()\n"
            "        enc = rh.get('x-eidos-snapshot-encoding', 'zstd').lower()\n"
            "        if len(es) != 64 or enc not in ('zstd', 'gzip'): continue\n"
            "        p.mkdir(parents=True, exist_ok=True)\n"
            "        wh = hashlib.sha256(); uh = hashlib.sha256()\n"
            "        wlen = 0; ulen = 0; magic = bytearray()\n"
            "        dec = zstd.ZstdDecompressor() if enc == 'zstd' else zlib.decompressobj(16 + zlib.MAX_WBITS)\n"
            "        with t.open('wb') as fh:\n"
            "          def emit(buf):\n"
            "            nonlocal ulen\n"
            "            if not buf: return\n"
            "            ulen += len(buf)\n"
            "            if ulen > MAX: raise ValueError('too large')\n"
            "            if len(magic) < 16: magic.extend(buf[:16 - len(magic)])\n"
            "            uh.update(buf); fh.write(buf)\n"
            "          while True:\n"
            "            ck = r.read(CHUNK)\n"
            "            if not ck: break\n"
            "            wlen += len(ck)\n"
            "            if wlen > MAX: raise ValueError('wire too large')\n"
            "            wh.update(ck)\n"
            "            if enc == 'zstd':\n"
            "              emit(dec.decompress(ck, max_length=OUT_MAX))\n"
            "              while not dec.needs_input and not dec.eof:\n"
            "                part = dec.decompress(b'', max_length=OUT_MAX)\n"
            "                if not part: break\n"
            "                emit(part)\n"
            "            else:\n"
            "              emit(dec.decompress(ck, OUT_MAX))\n"
            "              while dec.unconsumed_tail:\n"
            "                part = dec.decompress(dec.unconsumed_tail, OUT_MAX)\n"
            "                if not part: break\n"
            "                emit(part)\n"
            "          if enc == 'gzip':\n"
            "            emit(dec.flush(OUT_MAX))\n"
            "        if not dec.eof: continue\n"
            "        if ew and wh.hexdigest() != ew: continue\n"
            "        if uh.hexdigest() == es and bytes(magic) == b'SQLite format 3\\x00':\n"
            "          os.replace(t, p / 'index.db'); committed = True; break\n"
            "    except (OSError, EOFError, zlib.error, zstd.ZstdError, ValueError, Exception):\n"
            "      continue\n"
            "    finally:\n"
            "      if not committed:\n"
            "        try: t.unlink(missing_ok=True)\n"
            "        except OSError: pass\n"
            "_main()\n"
        )
        init_containers.append(
            {
                "name": "seed-index-snapshot",
                "image": config.image,
                "command": ["python3", "-c", seed_index_py],
                "env": snap_env,
                "securityContext": container_security,
                "resources": {
                    "requests": {"cpu": "100m", "memory": "128Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
                "volumeMounts": list(base_mounts),
            }
        )

    worker_mounts = list(base_mounts)
    if acp_configmap_name is not None:
        volumes.append({"name": "acp-req", "configMap": {"name": acp_configmap_name}})
        worker_mounts.append({"name": "acp-req", "mountPath": "/acp-req", "readOnly": True})

    pod_spec: dict[str, Any] = {
        "automountServiceAccountToken": False,
        "restartPolicy": "Never",
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": config.run_as_user,
            "runAsGroup": config.run_as_group,
            "fsGroup": config.run_as_group,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [
            {
                "name": "worker",
                "image": config.image,
                "command": ["bash", "-c", main_script, "--", *runner_cmd],
                "workingDir": "/workspace",
                "env": container_env,
                "securityContext": container_security,
                "resources": {
                    "requests": {
                        "cpu": config.cpu_request,
                        "memory": config.memory_request,
                    },
                    "limits": {
                        "cpu": config.cpu_limit,
                        "memory": config.memory_limit,
                        "ephemeral-storage": config.ephemeral_storage_limit,
                    },
                },
                "volumeMounts": worker_mounts,
            }
        ],
        "volumes": volumes,
    }
    if init_containers:
        pod_spec["initContainers"] = init_containers
    if config.runtime_class_name is not None:
        pod_spec["runtimeClassName"] = config.runtime_class_name

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": job_name,
            "namespace": config.namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "eidos-factory",
                "app.kubernetes.io/component": "worker-sandbox",
                "eidos.factory/job": job_name,
            },
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": request.timeout_seconds,
            "ttlSecondsAfterFinished": config.ttl_seconds_after_finished,
            "template": {
                "metadata": {
                    "labels": {
                        "app.kubernetes.io/managed-by": "eidos-factory",
                        "app.kubernetes.io/component": "worker-sandbox",
                        "eidos.factory/job": job_name,
                    }
                },
                "spec": pod_spec,
            },
        },
    }


def _read_bearer_token(config: K8sRunConfig) -> str:
    if config.bearer_token is not None:
        token = config.bearer_token.strip()
    else:
        token_path = config.sa_token_path or _DEFAULT_SA_TOKEN_PATH
        if token_path.is_file():
            token = token_path.read_text(encoding="utf-8").strip()
        else:
            raise RuntimeError("Kubernetes ServiceAccount bearer token is not configured.")
    if not token:
        raise RuntimeError("Kubernetes ServiceAccount bearer token is empty.")
    return token


def _resolve_in_cluster_connection(
    config: K8sRunConfig,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str, Path | None]:
    active_env = os.environ if env is None else env
    if config.api_server_url is not None:
        base_url = config.api_server_url
    else:
        host = active_env.get("KUBERNETES_SERVICE_HOST", "").strip()
        port = active_env.get("KUBERNETES_SERVICE_PORT", "443").strip() or "443"
        if not host:
            raise RuntimeError("Kubernetes API server URL is unset and KUBERNETES_SERVICE_HOST is not present.")
        formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        base_url = f"https://{formatted_host}:{port}"

    token = _read_bearer_token(config)
    ca_path = config.ca_cert_path
    if ca_path is None and _DEFAULT_SA_CA_PATH.is_file():
        ca_path = _DEFAULT_SA_CA_PATH
    return base_url, token, ca_path


class _DynamicBearerAuth(httpx.Auth):
    """Per-request Bearer auth that re-reads projected Kubernetes SA tokens across kubelet rotations."""

    def __init__(self, config: K8sRunConfig) -> None:
        self._config = config

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        token = _read_bearer_token(self._config)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


class KubernetesSandboxRunner:
    """Executes ephemeral hardened Kubernetes Jobs over HTTPS and cleans up Jobs + ConfigMaps."""

    def __init__(
        self,
        adapter: HarnessAdapter | None = None,
        *,
        config: K8sRunConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        self._adapter = adapter or GooseAdapter()
        self._config = config or K8sRunConfig()
        self._transport = transport
        self._host_env = host_env
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    async def _get_client(self) -> tuple[httpx.AsyncClient, str]:
        base_url, _, ca_path = _resolve_in_cluster_connection(self._config, env=self._host_env)
        loop = asyncio.get_running_loop()
        if self._client is not None and not self._client.is_closed and self._client_loop is loop:
            return self._client, base_url
        if self._client is not None and not self._client.is_closed:
            with contextlib.suppress(Exception):
                await self._client.aclose()
        verify: bool | str = str(ca_path) if ca_path is not None else True
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Accept": "application/json"},
            auth=_DynamicBearerAuth(self._config),
            verify=verify,
            timeout=httpx.Timeout(30.0),
            transport=self._transport,
        )
        self._client_loop = loop
        return self._client, base_url

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._client_loop = None

    async def __aenter__(self) -> KubernetesSandboxRunner:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def run(
        self,
        request: AdapterRequest,
        *,
        base_ref: str | None = None,
        index_repo_id: int | None = None,
    ) -> K8sJobResult:
        """Create an ephemeral Kubernetes Job, wait for completion, extract patch/logs, and delete resources."""
        started = time.monotonic()
        effective_config = (
            self._config.model_copy(update={"index_repo_id": index_repo_id})
            if index_repo_id is not None
            else self._config
        )
        active_base_ref = base_ref or effective_config.base_ref
        if not _SAFE_REF_RE.fullmatch(active_base_ref) or ".." in active_base_ref:
            raise ValueError(f"Invalid git base_ref: '{active_base_ref}'.")

        run_id = uuid.uuid4().hex[:12]
        job_name = f"eidos-sandbox-{run_id}"
        patch_nonce = uuid.uuid4().hex
        ns = effective_config.namespace

        bundle_cm_name: str | None = None
        bundle_bytes: bytes | None = None
        seed_cm_name: str | None = None
        seed_bytes: bytes | None = None
        clone_base_sha: str | None = None
        if (request.workspace / ".git").exists():
            if effective_config.repo_clone_url is None:
                bundle_bytes = await asyncio.to_thread(_build_git_bundle, request.workspace, active_base_ref)
                bundle_cm_name = f"eidos-bundle-{run_id}"
            else:
                clone_base_sha, extracted_seed = await asyncio.to_thread(
                    _extract_seed_state, request.workspace, active_base_ref
                )
                if extracted_seed:
                    seed_bytes = extracted_seed
                    seed_cm_name = f"eidos-seed-{run_id}"

        client, _ = await self._get_client()
        created_configmaps: list[str] = []
        job_created = False
        try:
            if bundle_cm_name is not None and bundle_bytes is not None:
                cm_body = {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": bundle_cm_name,
                        "namespace": ns,
                        "labels": {
                            "app.kubernetes.io/managed-by": "eidos-factory",
                            "eidos.factory/job": job_name,
                        },
                    },
                    "binaryData": {"repo.bundle": base64.b64encode(bundle_bytes).decode("ascii")},
                }
                cm_resp = await client.post(f"/api/v1/namespaces/{ns}/configmaps", json=cm_body)
                if cm_resp.status_code not in (200, 201):
                    raise RuntimeError(f"Kubernetes ConfigMap create failed (HTTP {cm_resp.status_code}).")
                created_configmaps.append(bundle_cm_name)

            if seed_cm_name is not None and seed_bytes is not None:
                seed_body = {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": seed_cm_name,
                        "namespace": ns,
                        "labels": {
                            "app.kubernetes.io/managed-by": "eidos-factory",
                            "eidos.factory/job": job_name,
                        },
                    },
                    "binaryData": {"seed.diff": base64.b64encode(seed_bytes).decode("ascii")},
                }
                seed_resp = await client.post(f"/api/v1/namespaces/{ns}/configmaps", json=seed_body)
                if seed_resp.status_code not in (200, 201):
                    raise RuntimeError(f"Kubernetes seed ConfigMap create failed (HTTP {seed_resp.status_code}).")
                created_configmaps.append(seed_cm_name)

            acp_cm_name = f"eidos-acp-{run_id}"
            acp_payload = orjson.dumps(
                {
                    "command": list(self._adapter.build_command(request)),
                    "prompt": request.prompt,
                    "session_cwd": "/workspace",
                    "timeout_seconds": request.timeout_seconds,
                    "read_only": request.read_only,
                    "allowed_builtins": list(request.allowed_builtins),
                    "allowed_tool_kinds": list(request.allowed_tool_kinds),
                    "mcp_servers": [srv.model_dump(mode="json") for srv in request.mcp_servers],
                    "secret_env_keys": sorted(
                        {
                            request.api_key_env,
                            *(("GOOGLE_API_KEY",) if request.api_key_env == "GEMINI_API_KEY" else ()),
                            *(
                                ("EIDOS_FACTORY_INDEX_TOKEN",)
                                if effective_config.index_service_url and effective_config.index_read_secret_name
                                else ()
                            ),
                            *(srv.auth_token_env for srv in request.mcp_servers if srv.auth_token_env),
                        }
                    ),
                }
            )
            if len(acp_payload) > _MAX_CONFIGMAP_BUNDLE_BYTES:
                raise RuntimeError(
                    f"ACP request payload ({len(acp_payload)} bytes) exceeds {_MAX_CONFIGMAP_BUNDLE_BYTES}-byte ConfigMap limit."
                )
            acp_body = {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {
                    "name": acp_cm_name,
                    "namespace": ns,
                    "labels": {
                        "app.kubernetes.io/managed-by": "eidos-factory",
                        "eidos.factory/job": job_name,
                    },
                },
                "data": {"request.json": acp_payload.decode("utf-8")},
            }
            acp_resp = await client.post(f"/api/v1/namespaces/{ns}/configmaps", json=acp_body)
            if acp_resp.status_code not in (200, 201):
                raise RuntimeError(f"Kubernetes ACP request ConfigMap create failed (HTTP {acp_resp.status_code}).")
            created_configmaps.append(acp_cm_name)

            manifest = build_k8s_job_manifest(
                request,
                config=effective_config,
                adapter=self._adapter,
                job_name=job_name,
                patch_nonce=patch_nonce,
                bundle_configmap_name=bundle_cm_name,
                seed_configmap_name=seed_cm_name,
                acp_configmap_name=acp_cm_name,
                clone_base_sha=clone_base_sha,
            )
            job_resp = await client.post(f"/apis/batch/v1/namespaces/{ns}/jobs", json=manifest)
            if job_resp.status_code not in (200, 201):
                raise RuntimeError(f"Kubernetes Job create failed (HTTP {job_resp.status_code}).")
            job_created = True

            deadline = started + request.timeout_seconds + 30.0
            exit_code = 1
            timed_out = False
            while True:
                status_resp = await client.get(f"/apis/batch/v1/namespaces/{ns}/jobs/{job_name}")
                if status_resp.status_code != 200:
                    raise RuntimeError(f"Kubernetes Job status poll failed (HTTP {status_resp.status_code}).")
                job_status = status_resp.json().get("status") or {}
                if int(job_status.get("succeeded") or 0) >= 1:
                    exit_code = 0
                    break
                if int(job_status.get("failed") or 0) >= 1:
                    exit_code = 1
                    conditions = job_status.get("conditions") or []
                    if any(c.get("reason") == "DeadlineExceeded" for c in conditions if isinstance(c, dict)):
                        timed_out = True
                        exit_code = 124
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    exit_code = 124
                    break
                await asyncio.sleep(self._config.poll_interval_seconds)

            raw_log = ""
            pods_resp = await client.get(
                f"/api/v1/namespaces/{ns}/pods",
                params={"labelSelector": f"job-name={job_name}"},
            )
            if pods_resp.status_code != 200:
                if not timed_out:
                    raise RuntimeError(f"Kubernetes Pod list failed (HTTP {pods_resp.status_code}).")
            else:
                items = pods_resp.json().get("items") or []
                if not items:
                    if not timed_out:
                        raise RuntimeError(f"Kubernetes Job '{job_name}' completed without any discoverable Pod.")
                else:
                    pod = items[0]
                    pod_name = pod.get("metadata", {}).get("name")
                    for c_status in pod.get("status", {}).get("containerStatuses") or []:
                        if c_status.get("name") == "worker":
                            terminated = (c_status.get("state") or {}).get("terminated") or {}
                            if isinstance(terminated.get("exitCode"), int) and not timed_out:
                                exit_code = terminated["exitCode"]
                    if not isinstance(pod_name, str) or not pod_name:
                        if not timed_out:
                            raise RuntimeError(f"Kubernetes Pod for Job '{job_name}' is missing metadata.name.")
                    else:
                        log_resp = await client.get(
                            f"/api/v1/namespaces/{ns}/pods/{pod_name}/log",
                            params={"container": "worker", "limitBytes": str(self._config.max_log_bytes)},
                        )
                        if log_resp.status_code != 200:
                            if not timed_out:
                                raise RuntimeError(f"Kubernetes Pod log fetch failed (HTTP {log_resp.status_code}).")
                        else:
                            raw_log = log_resp.text

            expect_patch = (
                not request.read_only
                and not timed_out
                and exit_code == 0
                and (bundle_cm_name is not None or self._config.repo_clone_url is not None)
            )
            if timed_out:
                stdout, stderr, patch_text = raw_log, "", ""
            else:
                stdout, stderr, patch_text = _parse_k8s_structured_log(
                    raw_log, nonce=patch_nonce, expect_patch=expect_patch
                )
                if request.read_only:
                    patch_text = ""

            return K8sJobResult(
                job_name=job_name,
                namespace=ns,
                exit_code=exit_code,
                timed_out=timed_out,
                stdout=stdout,
                stderr=stderr,
                patch_text=patch_text,
                duration_seconds=max(0.0, time.monotonic() - started),
            )
        finally:
            if job_created:
                with contextlib.suppress(Exception):
                    await client.delete(
                        f"/apis/batch/v1/namespaces/{ns}/jobs/{job_name}",
                        params={"propagationPolicy": "Background"},
                    )
            for cm_name in created_configmaps:
                with contextlib.suppress(Exception):
                    await client.delete(f"/api/v1/namespaces/{ns}/configmaps/{cm_name}")
