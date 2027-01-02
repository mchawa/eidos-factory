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
    assert "PORTAL_SIGNING_SECRET" in DEFAULT_FORBIDDEN_SECRET_ENVS
    assert "EMBED_UPSTREAM_API_KEY" in DEFAULT_FORBIDDEN_SECRET_ENVS
    assert "S3_" in FORBIDDEN_SECRET_ENV_PREFIXES
    assert "EMBED_" in FORBIDDEN_SECRET_ENV_PREFIXES
    assert "PORTAL_" in FORBIDDEN_SECRET_ENV_PREFIXES
    assert validate_secret_env_ref("GITHUB_TOKEN", label="token_env") == "GITHUB_TOKEN"
    assert validate_secret_env_ref(None, label="token_env") is None
    assert validate_secret_env_ref("   ", label="token_env") is None

    for denied in (
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "EMBED_INTERNAL_TOKEN",
        "EMBED_UPSTREAM_API_KEY",
        "EMBED_CUSTOM_SECRET",
        "CONSOLE_SESSION_SECRET",
        "PORTAL_SIGNING_SECRET",
        "PORTAL_TICKET_TTL_SECONDS",
        "PORTAL_CUSTOM_SECRET",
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
    for bad_branch in (
        "",
        "-bad",
        "a..b",
        "bad~1",
        "bad.lock",
        "a.lock/b",
        "a/.hidden",
        "a/b.lock/c",
        "bad]name",
        "bad[name",
        "café",
        "feat/🚀",
        "bad\x7fname",
        "bad/",
        "a//b",
        "bad@{1}",
    ):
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


@pytest.mark.invariant
def test_branch_pattern_validation_and_glob_matching() -> None:
    """Verify INV-SECURITY-BRANCH-PATTERN-GLOB: validation bounds, case sensitivity, slash boundaries, and ReDoS safety."""
    from factory_core.security import (
        MAX_TRACKED_BRANCHES,
        match_branch_pattern,
        match_tracked_branches,
        validate_branch_pattern,
        validate_tracked_branches,
    )

    # Validation
    assert validate_branch_pattern("main") == "main"
    assert validate_branch_pattern("release/*") == "release/*"
    assert validate_branch_pattern("release/**") == "release/**"
    assert validate_branch_pattern("release/**/hotfix") == "release/**/hotfix"
    assert validate_branch_pattern("release/v?.x") == "release/v?.x"
    assert validate_branch_pattern("**") == "**"
    for bad in (
        "",
        "   ",
        "-bad",
        "/leading",
        "trailing/",
        ".hidden",
        "a/.hidden",
        "bad.",
        "bad.lock",
        "a.lock/b",
        "a/b.lock/c",
        "a..b",
        "a//b",
        "a@{1}",
        "release/***",
        "release/[12]",
        "release/bad]1",
        "release/bad~1",
        "release/bad^1",
        "release/bad:1",
        "release\\sub",
        "release with space",
        "release/café",
        "feat/🚀/*",
        "bad\x7f/*",
        "a" * 256,
    ):
        with pytest.raises(ValueError):
            validate_branch_pattern(bad)

    assert validate_tracked_branches(None, default_branch="trunk") == ("trunk",)
    assert validate_tracked_branches([], default_branch="trunk") == ("trunk",)
    assert validate_tracked_branches(["  ", ""], default_branch="main") == ("main",)
    assert validate_tracked_branches(["main", "release/*", "main"], default_branch="main") == (
        "main",
        "release/*",
    )
    with pytest.raises(ValueError, match="list"):
        validate_tracked_branches("main")
    with pytest.raises(ValueError, match=str(MAX_TRACKED_BRANCHES)):
        validate_tracked_branches([f"release/v{i}" for i in range(MAX_TRACKED_BRANCHES + 1)])

    # Exact & case-sensitive matching
    assert match_branch_pattern("main", "main") is True
    assert match_branch_pattern("Main", "main") is False
    assert match_branch_pattern("main2", "main") is False
    assert match_branch_pattern("Release/2.x", "release/*") is False

    # Slash boundary: * and ? MUST NOT cross '/'; ** crosses '/'
    assert match_branch_pattern("release/2.x", "release/*") is True
    assert match_branch_pattern("release/2.x/hotfix", "release/*") is False
    assert match_branch_pattern("release", "release/*") is False
    assert match_branch_pattern("release", "release/**") is False
    assert match_branch_pattern("release/2.x", "release/**") is True
    assert match_branch_pattern("release/2.x/hotfix", "release/**") is True
    assert match_branch_pattern("release/hotfix", "release/**/hotfix") is True
    assert match_branch_pattern("release/2.x/hotfix", "release/**/hotfix") is True
    assert match_branch_pattern("release/2.x/sub/hotfix", "release/**/hotfix") is True
    assert match_branch_pattern("release/hotfix/extra", "release/**/hotfix") is False
    assert match_branch_pattern("main", "**") is True
    assert match_branch_pattern("release/2.x", "**") is True
    assert match_branch_pattern("release/v2.x", "release/v?.x") is True
    assert match_branch_pattern("release/v10.x", "release/v?.x") is False
    assert match_branch_pattern("release/v/.x", "release/v?.x") is False

    # Inline ** matches across slashes AND combines cleanly with /**/ zero-segment semantics
    assert match_branch_pattern("rel/2.x/rc1", "rel**rc1") is True
    assert match_branch_pattern("rel-rc1", "rel**rc1") is True
    assert match_branch_pattern("rel/2.x/rc2", "rel**rc1") is False
    assert match_branch_pattern("release/foo", "release/**/foo**") is True
    assert match_branch_pattern("release/foo-bar", "release/**/foo**") is True
    assert match_branch_pattern("release/v1/foo-bar/baz", "release/**/foo**") is True
    assert match_branch_pattern("release/bar", "release/**/foo**") is False
    assert match_branch_pattern("a/b", "**/b**") is True
    assert match_branch_pattern("b-extra", "**/b**") is True
    assert match_branch_pattern("a/x/b/c", "**/b**") is True
    assert match_branch_pattern("release/foo", "release/**/foo/**") is False
    assert match_branch_pattern("release/foo/x", "release/**/foo/**") is True

    # Regex metacharacters matched literally ('.' must NOT match 'a')
    assert match_branch_pattern("release/2.0", "release/2.0") is True
    assert match_branch_pattern("release/2a0", "release/2.0") is False
    assert match_branch_pattern("release/2a0", "release/2.*") is False
    assert match_branch_pattern("release/2.x", "release/2.*") is True
    assert match_branch_pattern("feat+1(test)", "feat+1(test)") is True

    # ReDoS-safe worst-case inputs (including mixed /**/ and inline **) execute in milliseconds
    import time

    adversarial_pat = "*".join(["a"] * 25)
    adversarial_branch = "a" * 120 + "b"
    start = time.monotonic()
    assert match_branch_pattern(adversarial_branch, adversarial_pat) is False
    assert match_branch_pattern("a/" * 25 + "b", "**/a/**/a/**/a/**/a/**/a**c") is False
    assert (time.monotonic() - start) < 0.2

    assert match_tracked_branches("release/2.x", ("main", "release/*")) is True
    assert match_tracked_branches("feature/x", ("main", "release/*")) is False
    assert match_tracked_branches("", ("main",)) is False
    assert match_tracked_branches("main", ()) is False
