"""Tests binding INV-SECURITY-GITHUB-APP-NO-RAW-PEM: PEM rejection, secret-file containment, and profile validation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

from factory_core.security import (
    DEFAULT_ALLOWED_SECRET_FILE_DIRS,
    INT64_MAX,
    MAX_PRIVATE_KEY_BYTES,
    GitHubAppAuthConfig,
    contains_pem_material,
    github_api_base_url,
    normalize_pem_text,
    parse_allowed_secret_file_dirs,
    redact_secrets,
    resolve_pem_secret_env,
    resolve_secret_file,
    validate_github_app_config,
    validate_secret_env_ref,
    validate_secret_file_ref,
)


def _fake_pem_marker(kind: str = "RSA PRIVATE KEY") -> str:
    # Constructed dynamically at runtime so secret scanners never flag static PEM headers in test fixtures.
    dashes = "-" * 5
    return f"{dashes}BEGIN {kind}{dashes}\nMIIBFAKE\n{dashes}END {kind}{dashes}"


@pytest.mark.invariant
def test_github_app_config_pem_rejection_and_secret_file_guards(tmp_path: Path) -> None:
    """Verify INV-SECURITY-GITHUB-APP-NO-RAW-PEM: reject raw PEMs, traversal, symlink escapes, and invalid auth modes."""
    pem_sample = _fake_pem_marker()
    assert contains_pem_material(pem_sample) is True
    assert contains_pem_material("GITHUB_APP_PRIVATE_KEY_FILE") is False
    assert contains_pem_material("/var/run/secrets/eidos-factory/github-app/private-key.pem") is False

    # Raw PEM rejected by env-ref and file-ref validators
    with pytest.raises(ValueError, match="PEM"):
        validate_secret_env_ref(pem_sample, label="token_env")
    with pytest.raises(ValueError, match="PEM"):
        validate_secret_env_ref(pem_sample, label="github_app_private_key_env")
    with pytest.raises(ValueError, match="PEM"):
        validate_secret_file_ref(pem_sample, allowed_dirs=(tmp_path,))

    # Default allowlist is narrowed to dedicated eidos-factory secret subdirs (never exposing k8s SA tokens)
    assert DEFAULT_ALLOWED_SECRET_FILE_DIRS == (
        "/var/run/secrets/eidos-factory",
        "/run/secrets/eidos-factory",
        "/etc/eidos-factory/secrets",
    )
    assert parse_allowed_secret_file_dirs(None) is None
    assert parse_allowed_secret_file_dirs("   ") is None
    parsed_dirs = parse_allowed_secret_file_dirs(
        "/var/run/secrets/eidos-factory/gh, /etc/eidos-factory/secrets/, /var/run/secrets/eidos-factory/gh"
    )
    assert parsed_dirs == ("/var/run/secrets/eidos-factory/gh", "/etc/eidos-factory/secrets")

    for bad_dirs in (
        "relative/dir",
        "/var/run/../etc/secrets",
        "/",
        "/etc",
        "/tmp",
        "/var/run",
        "/var/run/secrets\\bad",
        "https://x",
    ):
        with pytest.raises(ValueError):
            parse_allowed_secret_file_dirs(bad_dirs)

    # Path traversal, disallowed roots (incl. k8s serviceaccount token dir), control chars, URLs, trailing slash rejected
    assert (
        validate_secret_file_ref("/var/run/secrets/eidos-factory/github-app/private-key.pem")
        == "/var/run/secrets/eidos-factory/github-app/private-key.pem"
    )
    assert validate_secret_file_ref(None) is None
    assert validate_secret_file_ref("   ") is None

    for bad_path in (
        "relative/private-key.pem",
        "/etc/passwd",
        "/var/run/secrets/kubernetes.io/serviceaccount/token",
        "/var/run/secrets/eidos-factory",
        "/var/run/secrets/eidos-factory/",
        "/var/run/secrets/eidos-factory/github-app/../../etc/passwd",
        "/var/run/secrets/eidos-factory/github-app/./",
        "/var/run/secrets/eidos-factory/github-app/.",
        " /var/run/secrets/eidos-factory/github-app/key.pem",
        "/var/run/secrets/eidos-factory/github-app/key.pem ",
        "/var/run/secrets/eidos-factory/github-app/key\n.pem",
        "/var/run/secrets/eidos-factory/github-app/key\x00.pem",
        "/var/run/secrets/eidos-factory/github-app\\key.pem",
        "file:///var/run/secrets/eidos-factory/github-app/key.pem",
        "-/var/run/secrets/eidos-factory/github-app/key.pem",
    ):
        with pytest.raises(ValueError):
            validate_secret_file_ref(bad_path)

    # Kubelet-style '..data' symlink inside allowed dir is PERMITTED; symlink escaping root is REJECTED
    secrets_dir = tmp_path / "secrets"
    ts_dir = secrets_dir / "..2027_01_01_00_00_00.123"
    ts_dir.mkdir(parents=True)
    real_pem = ts_dir / "private-key.pem"
    real_pem.write_text(pem_sample, encoding="utf-8")
    os.chmod(real_pem, 0o444)
    data_link = secrets_dir / "..data"
    data_link.symlink_to(ts_dir)
    mounted_pem = secrets_dir / "private-key.pem"
    mounted_pem.symlink_to(Path("..data") / "private-key.pem")

    loaded = resolve_secret_file(str(mounted_pem), allowed_dirs=(secrets_dir,))
    assert loaded == pem_sample

    outside = tmp_path / "outside.pem"
    outside.write_text(pem_sample, encoding="utf-8")
    escape_link = secrets_dir / "escape.pem"
    escape_link.symlink_to(outside)
    with pytest.raises(ValueError, match="outside allowed"):
        resolve_secret_file(str(escape_link), allowed_dirs=(secrets_dir,))

    # World-writable, empty, oversized, FIFO, and non-UTF8 files rejected
    world_writable = secrets_dir / "ww.pem"
    world_writable.write_text(pem_sample, encoding="utf-8")
    os.chmod(world_writable, 0o666)
    with pytest.raises(ValueError, match="world-writable"):
        resolve_secret_file(str(world_writable), allowed_dirs=(secrets_dir,))

    empty_file = secrets_dir / "empty.pem"
    empty_file.write_text("", encoding="utf-8")
    os.chmod(empty_file, 0o400)
    with pytest.raises(ValueError, match="empty"):
        resolve_secret_file(str(empty_file), allowed_dirs=(secrets_dir,))

    big_file = secrets_dir / "big.pem"
    big_file.write_bytes(b"A" * (MAX_PRIVATE_KEY_BYTES + 1))
    os.chmod(big_file, 0o400)
    with pytest.raises(ValueError, match="exceeds maximum"):
        resolve_secret_file(str(big_file), allowed_dirs=(secrets_dir,))

    bad_utf8 = secrets_dir / "binary.pem"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    os.chmod(bad_utf8, 0o400)
    with pytest.raises(ValueError, match="UTF-8"):
        resolve_secret_file(str(bad_utf8), allowed_dirs=(secrets_dir,))

    fifo_path = secrets_dir / "fifo.pem"
    os.mkfifo(fifo_path)
    with pytest.raises(ValueError, match="regular file"):
        resolve_secret_file(str(fifo_path), allowed_dirs=(secrets_dir,))

    # PEM env normalization (supports real CRLF, UTF-8 BOM, and literal '\n', rejects null/empty/oversized/denylisted)
    escaped_pem = pem_sample.replace("\n", "\\n")
    assert normalize_pem_text(escaped_pem) == pem_sample
    assert normalize_pem_text(pem_sample.replace("\n", "\r\n")) == pem_sample
    assert normalize_pem_text("\ufeff" + pem_sample) == pem_sample
    assert (
        resolve_pem_secret_env(
            "GITHUB_APP_KEY",
            host_env={"GITHUB_APP_KEY": escaped_pem},
            allowed_envs={"GITHUB_APP_KEY"},
        )
        == pem_sample
    )
    with pytest.raises(KeyError):
        resolve_pem_secret_env("GITHUB_APP_KEY", host_env={}, allowed_envs={"GITHUB_APP_KEY"})
    with pytest.raises(ValueError, match="null"):
        normalize_pem_text("abc\x00def")
    with pytest.raises(ValueError, match="empty"):
        normalize_pem_text("   ")

    # validate_github_app_config: None when omitted, strict forge / PAT mutual exclusion / XOR / ID validation
    assert validate_github_app_config(forge="github", token_env="GITHUB_TOKEN") is None
    cfg_env = validate_github_app_config(
        forge="github",
        app_id=INT64_MAX,
        installation_id=INT64_MAX,
        private_key_env="GH_APP_KEY",
        allowed_envs={"GH_APP_KEY"},
    )
    assert isinstance(cfg_env, GitHubAppAuthConfig)
    assert cfg_env.key_source_kind == "env" and cfg_env.key_ref == "GH_APP_KEY"

    cfg_file = validate_github_app_config(
        forge="github",
        app_id=42,
        installation_id=99,
        private_key_file=str(mounted_pem),
        allowed_secret_file_dirs=(secrets_dir,),
    )
    assert isinstance(cfg_file, GitHubAppAuthConfig)
    assert cfg_file.key_source_kind == "file" and cfg_file.key_ref == str(mounted_pem)

    # Reject non-github forge, dual PAT + App, missing ID, bool/non-int/zero/>INT64_MAX IDs, both env+file, neither
    bad_configs: list[dict[str, Any]] = [
        {"forge": "gitlab", "app_id": 1, "installation_id": 2, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "token_env": "GITHUB_TOKEN", "app_id": 1, "installation_id": 2, "private_key_env": "K"},
        {"forge": "github", "app_id": None, "installation_id": 2, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": True, "installation_id": 2, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": 0, "installation_id": 2, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": INT64_MAX + 1, "installation_id": 2, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": 1, "installation_id": 0, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": 1, "installation_id": INT64_MAX + 1, "private_key_env": "GH_APP_KEY"},
        {"forge": "github", "app_id": 1, "installation_id": 2},
        {
            "forge": "github",
            "app_id": 1,
            "installation_id": 2,
            "private_key_env": "GH_APP_KEY",
            "private_key_file": str(mounted_pem),
        },
    ]
    for kwargs in bad_configs:
        with pytest.raises(ValueError):
            validate_github_app_config(allowed_secret_file_dirs=(secrets_dir,), **kwargs)

    # Direct DTO guards (non-int, bool, <=0, >INT64_MAX, both/neither key ref)
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(app_id=0, installation_id=1, private_key_env="K")
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(app_id=INT64_MAX + 1, installation_id=1, private_key_env="K")
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(app_id=1, installation_id=INT64_MAX + 1, private_key_env="K")
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(app_id=cast(Any, "123"), installation_id=1, private_key_env="K")
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(app_id=1, installation_id=cast(Any, "123"), private_key_env="K")
    with pytest.raises(ValueError):
        GitHubAppAuthConfig(
            app_id=1,
            installation_id=1,
            private_key_env="K",
            private_key_file="/var/run/secrets/eidos-factory/k",
        )

    # GHES API base URL derivation + SSRF enforcement
    assert github_api_base_url(None) == "https://api.github.com"
    assert github_api_base_url("https://github.com/acme/repo.git") == "https://api.github.com"
    assert github_api_base_url("https://ghe.example.com/acme/repo.git") == "https://ghe.example.com/api/v3"
    assert github_api_base_url("https://ghe.example.com:8443/acme/repo.git") == "https://ghe.example.com:8443/api/v3"
    assert (
        github_api_base_url("http://127.0.0.1:9443/acme/repo.git", allow_loopback=True)
        == "http://127.0.0.1:9443/api/v3"
    )
    with pytest.raises(ValueError):
        github_api_base_url("https://169.254.169.254/acme/repo.git")

    # Multi-secret redaction scrubs longest first AND scrubs truncated JWT / GitHub token patterns
    scrubbed = redact_secrets("leak=abcdef123456 and abcdef", ["abcdef", "abcdef123456"])
    assert "abcdef" not in scrubbed and "123456" not in scrubbed
    assert scrubbed == "leak=[REDACTED] and [REDACTED]"

    pattern_scrubbed = redact_secrets(
        "jwt=eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiIxMjM tok=ghs_secretToken_123 pat=ghp_abc123",
        (),
    )
    assert "eyJhbGciOiJSUzI1NiJ9" not in pattern_scrubbed
    assert "ghs_secretToken_123" not in pattern_scrubbed
    assert "ghp_abc123" not in pattern_scrubbed
    assert pattern_scrubbed == "jwt=[REDACTED] tok=[REDACTED] pat=[REDACTED]"
