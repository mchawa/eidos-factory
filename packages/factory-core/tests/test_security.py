"""Tests for INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD: SSRF clone URL checks, secret-env denylist/allowlist, and redaction."""

from __future__ import annotations

from typing import Any, cast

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
        "https://[::ffff:0:169.254.169.254]/latest",  # RFC 2765 SIIT IPv4-translated IPv6
        "https://[::ffff:0:127.0.0.1]/repo.git",
        "https://[::ffff:0:10.0.0.1]/repo.git",
        "https://[::ffff:0:8.8.8.8]/repo.git",
        "https://sub.metadata.google.internal/computeMetadata/v1/",
        "https://a.b.metadata.google.internal./computeMetadata/v1/",
        "https://sub.metadata.goog/computeMetadata/v1/",
        "https://sub.metadata.azure.com/metadata",
        "https://sub.metadata.ec2.internal/latest",
        "https://sub.instance-data.ec2.internal/latest",
        "https://255.255.255.255/repo.git",
        "https://0xffffffff/repo.git",
        "https://[::ffff:255.255.255.255]/repo.git",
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

    # Even with allow_private_host=True, SIIT IPv6, metadata subdomains, broadcast, public 6to4, and mixed Teredo are blocked
    for always_blocked in (
        "http://[2002:0808:0808::1]/repo.git",
        "http://[2001:0000:0808:0808:0000:0000:f5ff:fffe]/repo.git",
        "https://[::ffff:0:169.254.169.254]/latest",
        "http://[::ffff:0:10.0.0.1]/repo.git",
        "https://[::ffff:0:8.8.8.8]/repo.git",
        "https://sub.metadata.google.internal/computeMetadata/v1/",
        "http://sub.metadata.google.internal/computeMetadata/v1/",
        "https://sub.metadata.ec2.internal/latest",
        "https://255.255.255.255/repo.git",
        "http://255.255.255.255/repo.git",
        "https://0xffffffff/repo.git",
        "https://[::ffff:255.255.255.255]/repo.git",
    ):
        with pytest.raises(ValueError):
            validate_clone_url(always_blocked, allow_private_host=True, allow_loopback=True)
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
    for expected_prefix in (
        "AWS_",
        "GOOGLE_",
        "AZURE_",
        "PG",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "API_INDEX_",
        "CONSOLE_",
        "ADMIN_",
    ):
        assert expected_prefix in FORBIDDEN_SECRET_ENV_PREFIXES
    assert validate_secret_env_ref("GITHUB_TOKEN", label="token_env") == "GITHUB_TOKEN"
    assert validate_secret_env_ref(None, label="token_env") is None
    assert validate_secret_env_ref("   ", label="token_env") is None

    for denied in (
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "ADMIN_CUSTOM_SECRET",
        "EMBED_INTERNAL_TOKEN",
        "EMBED_UPSTREAM_API_KEY",
        "EMBED_CUSTOM_SECRET",
        "CONSOLE_SESSION_SECRET",
        "CONSOLE_COOKIE_KEY",
        "API_INDEX_INTERNAL_KEY",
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
        "PGPASSWORD",
        "PGHOST",
        "PGUSER",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AZURE_CLIENT_SECRET",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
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


def test_redact_secrets_github_refresh_and_pem_headers() -> None:
    """Verify L-API-5: redact_secrets scrubs ghr_ refresh tokens, full PEM blocks, and truncated PEM headers."""
    import time

    from factory_core.security import redact_secrets

    dashes = "-" * 5
    full_pem = f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\nMIIEowIBAAKCAQEA1234/+=abc\n{dashes}END RSA PRIVATE KEY{dashes}"
    escaped_pem = full_pem.replace("\n", "\\n")
    truncated_pem = f"{dashes}BEGIN OPENSSH PRIVATE KEY{dashes}\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU"
    header_only_pem = f"{dashes}BEGIN EC PRIVATE KEY{dashes}"
    partial_header_pem = f"{dashes}BEGIN PRIVATE KEY---"
    encrypted_pem = (
        f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\n"
        "Proc-Type: 4,ENCRYPTED\n"
        "DEK-Info: AES-128-CBC,AABBCCDD\n\n"
        "MIIEowIBAAKCAQEA1234\n"
        f"{dashes}END RSA PRIVATE KEY{dashes}"
    )

    msg = "refresh=ghr_RefreshSecretToken_0123456789 ok=yes"
    scrubbed_ghr = redact_secrets(msg, ())
    assert "ghr_RefreshSecretToken" not in scrubbed_ghr
    assert scrubbed_ghr == "refresh=[REDACTED] ok=yes"

    scrubbed_full = redact_secrets(f"before {full_pem}\nafter text", ())
    assert "BEGIN RSA PRIVATE KEY" not in scrubbed_full
    assert "MIIEowIBAAKCAQEA" not in scrubbed_full
    assert scrubbed_full == "before [REDACTED]\nafter text"

    scrubbed_escaped = redact_secrets(f"key='{escaped_pem}' done", ())
    assert "BEGIN RSA PRIVATE KEY" not in scrubbed_escaped
    assert "MIIEowIBAAKCAQEA" not in scrubbed_escaped
    assert scrubbed_escaped == "key='[REDACTED]' done"

    scrubbed_trunc = redact_secrets(f"err: {truncated_pem}", ())
    assert "BEGIN OPENSSH PRIVATE KEY" not in scrubbed_trunc
    assert "b3BlbnNzaC1rZXktdjE" not in scrubbed_trunc
    assert scrubbed_trunc == "err: [REDACTED]"

    scrubbed_hdr = redact_secrets(f"saw {header_only_pem} in payload", ())
    assert "BEGIN EC PRIVATE KEY" not in scrubbed_hdr
    assert scrubbed_hdr == "saw [REDACTED] in payload"

    scrubbed_partial = redact_secrets(f"cut {partial_header_pem}", ())
    assert "BEGIN PRIVATE KEY" not in scrubbed_partial
    assert scrubbed_partial == "cut [REDACTED]"

    scrubbed_enc = redact_secrets(f"enc={encrypted_pem} tail", ())
    assert "Proc-Type" not in scrubbed_enc and "MIIEowIBAAKCAQEA" not in scrubbed_enc
    assert scrubbed_enc == "enc=[REDACTED] tail"

    # Linear-time guarantee on repeated BEGIN headers without END markers (no quadratic ReDoS)
    pathological = (f"{dashes}BEGIN PRIVATE KEY{dashes} " * 500) + "tail"
    t0 = time.perf_counter()
    res = redact_secrets(pathological, ())
    assert (time.perf_counter() - t0) < 0.2
    assert "BEGIN PRIVATE KEY" not in res and res.endswith("tail")


def test_validate_safe_regex_redos_and_discovery_validators() -> None:
    """Verify M21: validate_safe_regex blocks nullable-{1} bypasses, polynomial/exponential ReDoS, and keeps safe filters fast."""
    import time

    from factory_core.db import (
        compile_safe_regex,
        validate_discovery_bounds,
        validate_discovery_forge,
        validate_org_or_group,
        validate_safe_regex,
        validate_topic_filter,
    )

    assert validate_safe_regex(None) is None
    assert validate_safe_regex("   ") is None
    assert compile_safe_regex("   ") is None

    # Dangerous patterns: nullable {1} bypasses, repeated nullable groups, possessive quantifiers,
    # exponential nested quantifiers, quantified alternations, and polynomial backtracking.
    dangerous_patterns = (
        # Nullable-group {1} consecutive unbounded bypasses (M21)
        "^a*(){1}a*b",
        "^a*(?:){1}a*b",
        r"^a*(\b){1}a*b",
        "^a*(?:^){1}a*b",
        "^a*(?P<empty>){1}a*b",
        "^a*(?:x{0}){1}a*b",
        "^a*(?:(?#comment)){1}a*b",
        # Repeated nullable groups
        "()+",
        "(?:){2}",
        r"(\b)+",
        "(?:^){1,3}",
        # Polynomial backtracking (unbounded + excessive branching)
        "a*a{1,32}b",
        "a{1,32}a*b",
        "a+a{0,31}b",
        "a*a{0,1}a{0,1}a{0,1}a{0,1}a{0,1}b",
        "a*(?:a|aa)(?:a|aa)(?:a|aa)(?:a|aa)(?:a|aa)b",
        "^a*a{1,32}a*b",
        "^a*a{1,5}a*a{1,5}b",
        "^a*(?:a|aa)(?:a|aa)(?:a|aa)a*b",
        # Exponential / nested / consecutive unbounded / possessive / unsupported extensions
        ".*.*",
        "(a+)+$",
        "(a*)*",
        "(a?)+",
        "(?:a?)+b",
        "(a|aa)+",
        "(a|a?)+",
        "(.*a){10}",
        "a++",
        "a*+",
        "a?+",
        "a{1,2}+",
        r"(?P=foo)",
        r"\1",
        "(?=foo)bar",
        "(?<=foo)bar",
        "(?>foo)",
        "(?(1)a|b)",
        "(?i)foo",
        "(?<bad)",
        "(?Pbad)",
        "(?P<unclosed",
        "(?#unclosed",
        "(?",
        "a\nb",
        "a" * 257,
        "foo\\",
        "[unclosed",
        "[bad\\",
        "(unclosed",
        "unmatched)",
        "*leading",
        "a{65}",
        "a{1,65}",
        "a{3,1}",
        "^.*a.*b",
        "^[a-z]+-[a-z]+-[a-z]+$",
        "a*aa*b",
        "a{1,20}a{1,20}b",
        "(a|b)(c|d)(e|f)(g|h)(i|j)(k|l)",
    )
    for bad in dangerous_patterns:
        with pytest.raises(ValueError):
            validate_safe_regex(bad)

    with pytest.raises(ValueError):
        validate_safe_regex(cast(Any, 123))

    # Legitimate repo filter regexes remain fast (< 10ms on 512-char adversarial target)
    safe_patterns = (
        "^acme/(api|web|core)-[a-z0-9_-]+$",
        r"^(?P<team>[a-z]+)/svc-[0-9]{1,3}$",
        "^acme/.*-svc$",
        r"\Aacme/[a-z]+/[a-z]+\Z",
        "^acme/(api|web)-[a-z]+/[a-z]+$",
        "^acme/(api|web|core|docs)-[a-z]+/[a-z]+$",
        "^org/[a-z0-9_-]+/[a-z0-9_-]+$",
        "^a*aa*b",
        ".*-deprecated$",
        "[]a]-svc",
        "^acme/(?#note)foo$",
        r"^acme/svc-\d{1,2}?$",
    )
    for pat in safe_patterns:
        compiled = compile_safe_regex(pat)
        assert compiled is not None
        t0 = time.perf_counter()
        compiled.search("a" * 512)
        assert (time.perf_counter() - t0) < 0.01

    # Discovery validator coverage
    assert validate_discovery_forge("github") == "github"
    assert validate_discovery_forge("gitlab") == "gitlab"
    with pytest.raises(ValueError):
        validate_discovery_forge("bare_git")
    assert validate_org_or_group("github", "/Acme-Org/") == "acme-org"
    assert validate_org_or_group("gitlab", "/Group/Sub_Group/Team/") == "group/sub_group/team"
    for bad_forge, bad_org in (
        ("github", ""),
        ("github", "org/sub"),
        ("github", "org..bad"),
        ("gitlab", "group/bad.git"),
        ("gitlab", "group//sub"),
    ):
        with pytest.raises(ValueError):
            validate_org_or_group(bad_forge, bad_org)
    with pytest.raises(ValueError):
        validate_org_or_group("github", cast(Any, 123))
    assert validate_topic_filter(None) == ()
    assert validate_topic_filter([" Eidos ", "core", "eidos", ""]) == ("eidos", "core")
    with pytest.raises(ValueError):
        validate_topic_filter("eidos")
    with pytest.raises(ValueError):
        validate_topic_filter([123])
    with pytest.raises(ValueError):
        validate_topic_filter(["bad topic!"])
    with pytest.raises(ValueError):
        validate_topic_filter([f"t{i}" for i in range(33)])
    validate_discovery_bounds(sync_interval_seconds=0)
    validate_discovery_bounds(sync_interval_seconds=300)
    with pytest.raises(ValueError):
        validate_discovery_bounds(sync_interval_seconds=30)
