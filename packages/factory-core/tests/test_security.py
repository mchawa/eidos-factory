"""Tests for INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD: SSRF clone URL checks, secret-env denylist/allowlist, and redaction."""

from __future__ import annotations

import pytest

from factory_core.security import (
    DEFAULT_FORBIDDEN_SECRET_ENVS,
    FORBIDDEN_SECRET_ENV_NAMES,
    FORBIDDEN_SECRET_ENV_PREFIXES,
    default_clone_url_for_repo,
    parse_allowed_secret_envs,
    redact_secret,
    resolve_secret_env,
    validate_branch_name,
    validate_clone_url,
    validate_repo_slug,
    validate_secret_env_ref,
)


@pytest.mark.invariant
def test_ssrf_and_secret_env_guards() -> None:
    """Verify INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD across SSRF URL checks, secret-env policy, branch/slug validation, and redaction."""
    # 1. SSRF-hardened validate_clone_url (including CGNAT, fec0::/10, IMDSv2 IPv6, mixed Teredo, file://, non-canonical IPv4)
    assert (
        validate_clone_url("https://github.com/acme/widgets.git", forge="github")
        == "https://github.com/acme/widgets.git"
    )
    assert (
        validate_clone_url("https://gitlab.example.com/group/sub/repo.git", forge="gitlab")
        == "https://gitlab.example.com/group/sub/repo.git"
    )
    assert validate_clone_url("https://8.8.8.8/org/repo.git") == "https://8.8.8.8/org/repo.git"

    blocked_urls = (
        "",
        "  https://github.com/acme/r.git",
        "file:///etc/passwd",
        "/tmp/local/repo",
        "ssh://git@github.com/acme/r.git",
        "git://github.com/acme/r.git",
        "http://github.com/acme/r.git",
        "https://user:pass@github.com/acme/r.git",
        "https://github.com/acme/r.git?foo=bar",
        "https://github.com/acme/r.git#frag",
        "https://github.com/acme\\r.git",
        "https://github.com/acme\nr.git",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://100.100.100.200/latest",
        "https://168.63.129.16/metadata",
        "https://[fd00:ec2::254]/latest",
        "https://[fec0::1]/repo.git",
        "https://100.64.0.1/repo.git",  # CGNAT trap
        "https://10.0.0.1/repo.git",
        "https://127.0.0.1/repo.git",
        "https://[::1]/repo.git",
        "https://[::169.254.169.254]/repo.git",  # deprecated IPv4-compatible IPv6
        "https://localhost/repo.git",
        "https://sub.localhost/repo.git",
        "https://0.0.0.1/repo.git",
        "https://2130706433/repo.git",  # 1-part decimal 127.0.0.1
        "https://127.1/repo.git",  # 2-part shorthand 127.0.0.1
        "https://127.0.1/repo.git",  # 3-part shorthand 127.0.0.1
        "https://0177.0.0.1/repo.git",  # octal 127.0.0.1
        "https://0x7f.0.0.1/repo.git",  # hex 127.0.0.1
        "https://[::ffff:169.254.169.254]/repo.git",
        "https://[64:ff9b::169.254.169.254]/repo.git",
        "https://[2001:0000:0808:0808:0000:0000:f5ff:fffe]/repo.git",  # mixed Teredo public+private trap
        "https://git.internal/org/repo.git",
        "https://gitea/org/repo.git",
        "https://gitea.default.svc.cluster.local/org/repo.git",
        "https://exämple.com/org/repo.git",
    )
    for bad_url in blocked_urls:
        with pytest.raises(ValueError):
            validate_clone_url(bad_url, forge="bare_git")

    # Even with allow_private_host=True, http:// to public 6to4 or mixed Teredo is rejected; private IP/host is allowed
    with pytest.raises(ValueError):
        validate_clone_url("http://[2002:0808:0808::1]/repo.git", allow_private_host=True)
    with pytest.raises(ValueError):
        validate_clone_url("http://[2001:0000:0808:0808:0000:0000:f5ff:fffe]/repo.git", allow_private_host=True)
    assert validate_clone_url("http://10.1.2.3/org/repo.git", allow_private_host=True) == "http://10.1.2.3/org/repo.git"
    assert (
        validate_clone_url("http://gitea.internal/org/repo.git", allow_private_host=True)
        == "http://gitea.internal/org/repo.git"
    )
    assert validate_clone_url("http://127.0.0.1:8080/repo.git", allow_loopback=True) == "http://127.0.0.1:8080/repo.git"
    assert validate_clone_url("http://localhost:8080/repo.git", allow_loopback=True) == "http://localhost:8080/repo.git"
    assert validate_clone_url("/tmp/bare-repo", forge="bare_git", allow_local_paths=True) == "/tmp/bare-repo"
    for bad_local in ("relative/repo", "/tmp/../etc/passwd", "-upload-pack=evil"):
        with pytest.raises(ValueError):
            validate_clone_url(bad_local, forge="bare_git", allow_local_paths=True)
    with pytest.raises(ValueError):
        validate_clone_url("/tmp/bare-repo", forge="github", allow_local_paths=True)

    # 2. Built-in secret-env denylist + ALLOWED_SECRET_ENVS allowlist
    assert DEFAULT_FORBIDDEN_SECRET_ENVS == FORBIDDEN_SECRET_ENV_NAMES
    assert "S3_" in FORBIDDEN_SECRET_ENV_PREFIXES
    assert validate_secret_env_ref("GITHUB_TOKEN", label="token_env") == "GITHUB_TOKEN"
    assert validate_secret_env_ref(None, label="token_env") is None
    assert validate_secret_env_ref("   ", label="token_env") is None

    for denied in (
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "EMBED_INTERNAL_TOKEN",
        "CONSOLE_SESSION_SECRET",
        "PATH",
        "LD_PRELOAD",
        "PYTHONPATH",
        "UV_CACHE_DIR",
        "S3_SECRET_ACCESS_KEY",
        "RUSTFS_SECRET_KEY",
        "POSTGRES_PASSWORD",
        "EIDOS_API_KEY",
        "INDEXER_WORK_DIR",
        "KUBERNETES_SERVICE_HOST",
    ):
        # Hard denylist ALWAYS wins even when listed in allowed_envs!
        with pytest.raises(ValueError, match="forbidden"):
            validate_secret_env_ref(denied, label="token_env", allowed_envs={denied, "GITHUB_TOKEN"})

    for invalid_ref in ("ghp_rawtoken123", "lowercase_var", "123BAD", "BAD-NAME"):
        with pytest.raises(ValueError):
            validate_secret_env_ref(invalid_ref, label="token_env")

    allowed = parse_allowed_secret_envs("GITHUB_TOKEN, GITLAB_TOKEN")
    assert allowed == frozenset({"GITHUB_TOKEN", "GITLAB_TOKEN"})
    assert parse_allowed_secret_envs("   ") is None
    with pytest.raises(ValueError, match="ALLOWED_SECRET_ENVS"):
        parse_allowed_secret_envs("BAD-ENV-NAME")
    assert validate_secret_env_ref("GITHUB_TOKEN", allowed_envs=allowed) == "GITHUB_TOKEN"
    with pytest.raises(ValueError, match="ALLOWED_SECRET_ENVS"):
        validate_secret_env_ref("OTHER_FORGE_TOKEN", allowed_envs=allowed)

    assert resolve_secret_env("GITHUB_TOKEN", host_env={"GITHUB_TOKEN": " tok-val "}, allowed_envs=allowed) == "tok-val"
    with pytest.raises(KeyError):
        resolve_secret_env("GITHUB_TOKEN", host_env={}, allowed_envs=allowed)
    with pytest.raises(ValueError, match="control"):
        resolve_secret_env("GITHUB_TOKEN", host_env={"GITHUB_TOKEN": "line1\nline2"}, allowed_envs=allowed)

    # 3. Branch, slug, default clone URL, and secret redaction
    assert validate_branch_name("main") == "main"
    assert validate_branch_name("release/v1.2") == "release/v1.2"
    for bad_branch in ("", "-bad", "a..b", "bad~1", "bad.lock", "bad/", "a//b", "bad@{1}"):
        with pytest.raises(ValueError):
            validate_branch_name(bad_branch)

    assert validate_repo_slug("Acme/Widgets") == "acme/widgets"
    assert validate_repo_slug("Group/Sub/Repo") == "group/sub/repo"
    assert validate_repo_slug("Acme/.github") == "acme/.github"
    assert validate_repo_slug("Acme/_internal") == "acme/_internal"
    assert validate_repo_slug("org/_sub/.config") == "org/_sub/.config"
    for bad_slug in (
        "single",
        "org/.",
        "org/..",
        "org/../evil",
        "org/..hidden",
        "org/a..b",
        "org/-upload-pack",
        "-org/repo",
        "org/repo.git",
        "org/sub.git/repo",
        "org/bad space",
        "org/bad\\path",
        "org/bad\x00ctrl",
    ):
        with pytest.raises(ValueError):
            validate_repo_slug(bad_slug)

    assert default_clone_url_for_repo("github", "Acme/App") == "https://github.com/acme/app.git"
    assert default_clone_url_for_repo("gitlab", "G/S/App") == "https://gitlab.com/g/s/app.git"
    assert default_clone_url_for_repo("bare_git", "local/app") is None
    with pytest.raises(ValueError, match="Unsupported forge"):
        default_clone_url_for_repo("bitbucket", "org/app")

    secret = "tok/with+special@chars=1"
    leaked = f"raw={secret} url=https://x:tok%2Fwith%2Bspecial%40chars%3D1@host"
    scrubbed = redact_secret(leaked, secret)
    assert secret not in scrubbed
    assert "tok%2Fwith" not in scrubbed
    assert scrubbed.count("[REDACTED]") == 2
    assert redact_secret("untouched", "") == "untouched"
