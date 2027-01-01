"""Tests binding INV-INDEXER-GITHUB-APP-TOKEN-AUTH: RS256 JWT signing, caching, refresh, redaction, and GIT_ASKPASS."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import orjson
import pytest

from factory_core.db.types import RepoRecord
from factory_core.security import GitHubAppAuthConfig
from worker_indexer.services.github_app import (
    DEFAULT_GITHUB_API_VERSION,
    GitHubAppAuthError,
    GitHubAppTokenManager,
    parse_rsa_private_key_pem,
    sign_rs256_jwt,
)
from worker_indexer.services.mirror_cache import MirrorCache, MirrorCacheError

_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _generate_ephemeral_rsa_keys(root: Path, *, bits: int = 2048) -> tuple[str, str, Path]:
    """Generate ephemeral PKCS#8 + PKCS#1 RSA private keys and public key file via OpenSSL (zero static PEMs)."""
    pkcs8_path = root / f"app-{bits}-pkcs8.pem"
    pkcs1_path = root / f"app-{bits}-pkcs1.pem"
    pub_path = root / f"app-{bits}-pub.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", f"rsa_keygen_bits:{bits}", "-out", str(pkcs8_path)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "rsa", "-in", str(pkcs8_path), "-traditional", "-out", str(pkcs1_path)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(pkcs8_path), "-pubout", "-out", str(pub_path)],
        check=True,
        capture_output=True,
    )
    return pkcs8_path.read_text(encoding="utf-8"), pkcs1_path.read_text(encoding="utf-8"), pub_path


def _verify_rs256_jwt_with_math_and_openssl(
    jwt_token: str, pem_text: str, pub_path: Path, tmp_path: Path
) -> tuple[dict, dict]:
    parts = jwt_token.split(".")
    assert len(parts) == 3
    header = orjson.loads(_b64url_decode(parts[0]))
    payload = orjson.loads(_b64url_decode(parts[1]))
    signature = _b64url_decode(parts[2])

    # Mathematical PKCS#1 v1.5 verification
    key = parse_rsa_private_key_pem(pem_text)
    k = (key.n.bit_length() + 7) // 8
    assert len(signature) == k
    sig_int = int.from_bytes(signature, "big")
    recovered = pow(sig_int, key.e, key.n).to_bytes(k, "big")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    expected_di = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(signing_input).digest()
    expected_em = b"\x00\x01" + b"\xff" * (k - len(expected_di) - 3) + b"\x00" + expected_di
    assert recovered == expected_em

    # Cross-verify against OpenSSL CLI when available
    if shutil.which("openssl"):
        msg_file = tmp_path / "jwt_input.bin"
        sig_file = tmp_path / "jwt_sig.bin"
        msg_file.write_bytes(signing_input)
        sig_file.write_bytes(signature)
        res = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(pub_path), "-signature", str(sig_file), str(msg_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert "Verified OK" in res.stdout
    return header, payload


def _make_github_repo(
    repo_id: int,
    slug: str,
    *,
    clone_url: str | None = None,
    token_env: str | None = None,
    app_id: int | None = None,
    installation_id: int | None = None,
    private_key_env: str | None = None,
    private_key_file: str | None = None,
) -> RepoRecord:
    return RepoRecord(
        id=repo_id,
        forge="github",
        slug=slug,
        default_branch="main",
        clone_url=clone_url,
        token_env=token_env,
        webhook_secret_env=None,
        enabled=True,
        index_enabled=True,
        history_depth=None,
        max_snapshots=None,
        poll_interval_seconds=None,
        github_app_id=app_id,
        github_app_installation_id=installation_id,
        github_app_private_key_env=private_key_env,
        github_app_private_key_file=private_key_file,
    )


def test_rs256_jwt_signing_and_pem_validation(tmp_path: Path) -> None:
    """Verify PKCS#1 and PKCS#8 RS256 JWT signing, claim bounds, OpenSSL parity, and malformed-key rejections."""
    pkcs8_pem, pkcs1_pem, pub_path = _generate_ephemeral_rsa_keys(tmp_path, bits=2048)
    fixed_now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)

    for pem in (pkcs8_pem, pkcs1_pem):
        jwt_tok = sign_rs256_jwt(12345, pem, now=fixed_now)
        header, payload = _verify_rs256_jwt_with_math_and_openssl(jwt_tok, pem, pub_path, tmp_path)
        assert header == {"alg": "RS256", "typ": "JWT"}
        assert payload["iss"] == "12345"
        assert payload["iat"] == int(fixed_now.timestamp()) - 60
        assert payload["exp"] == int(fixed_now.timestamp()) + 480
        assert payload["exp"] - payload["iat"] == 540
        assert "RSAPrivateKey(bits=2048)" in repr(parse_rsa_private_key_pem(pem))

    # Reject invalid JWT parameters
    with pytest.raises(GitHubAppAuthError, match="app_id"):
        sign_rs256_jwt(0, pkcs8_pem, now=fixed_now)
    with pytest.raises(GitHubAppAuthError, match="600"):
        sign_rs256_jwt(1, pkcs8_pem, now=fixed_now, iat_skew_seconds=60, ttl_seconds=541)
    with pytest.raises(GitHubAppAuthError, match="ttl_seconds"):
        sign_rs256_jwt(1, pkcs8_pem, now=fixed_now, ttl_seconds=0)

    # Reject weak 1024-bit RSA key
    weak_pkcs8, _weak_pkcs1, _weak_pub = _generate_ephemeral_rsa_keys(tmp_path, bits=1024)
    with pytest.raises(GitHubAppAuthError, match="2048"):
        parse_rsa_private_key_pem(weak_pkcs8)

    # Reject encrypted PEM, EC key, malformed base64, empty PEM, and trailing DER bytes
    dashes = "-" * 5
    encrypted_marker = f"{dashes}BEGIN ENCRYPTED PRIVATE KEY{dashes}\nAAAA\n{dashes}END ENCRYPTED PRIVATE KEY{dashes}"
    with pytest.raises(GitHubAppAuthError, match="Encrypted"):
        parse_rsa_private_key_pem(encrypted_marker)

    ec_path = tmp_path / "ec.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(ec_path)],
        check=True,
        capture_output=True,
    )
    with pytest.raises(GitHubAppAuthError, match="RSA"):
        parse_rsa_private_key_pem(ec_path.read_text(encoding="utf-8"))

    # Trailing DER byte rejected
    b64_lines = [line.strip() for line in pkcs1_pem.splitlines() if line.strip()][1:-1]
    raw_der = base64.b64decode("".join(b64_lines))
    tampered_b64 = base64.b64encode(raw_der + b"\x00").decode("ascii")
    tampered_pem = f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\n{tampered_b64}\n{dashes}END RSA PRIVATE KEY{dashes}"
    with pytest.raises(GitHubAppAuthError, match="trailing"):
        parse_rsa_private_key_pem(tampered_pem)

    for bad_pem in (
        "",
        "not a pem",
        f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\n!!!bad!!!\n{dashes}END RSA PRIVATE KEY{dashes}",
    ):
        with pytest.raises(GitHubAppAuthError):
            parse_rsa_private_key_pem(bad_pem)


@pytest.mark.invariant
def test_github_app_token_cache_refresh_redaction_and_git_askpass(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify INV-INDEXER-GITHUB-APP-TOKEN-AUTH: caching, stampede safety, proactive refresh, PEM rotation,
    strict redaction, GHES isolation, 0o700 GIT_ASKPASS (x-access-token), 401 retry, and PAT compatibility.
    """
    pkcs8_pem, pkcs1_pem, pub_path = _generate_ephemeral_rsa_keys(tmp_path, bits=2048)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    key_file = secrets_dir / "private-key.pem"
    key_file.write_text(pkcs8_pem, encoding="utf-8")
    os.chmod(key_file, 0o440)

    now_holder = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
    lock = threading.Lock()
    mint_calls: list[dict[str, object]] = []
    seen_jwts: list[str] = []
    minted_tokens: list[str] = []
    next_status: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        # Small delay ensures concurrent callers genuinely contend on the per-key lock.
        time.sleep(0.03)
        auth = request.headers.get("authorization", "")
        assert auth.startswith("Bearer ")
        jwt_tok = auth[len("Bearer ") :]
        assert request.headers.get("accept") == "application/vnd.github+json"
        assert request.headers.get("x-github-api-version") == DEFAULT_GITHUB_API_VERSION
        with lock:
            status_override = next_status.pop(0) if next_status else 201
            idx = len(mint_calls) + 1
            tok = f"ghs_ephemeral_installation_token_{idx:04d}"
            seen_jwts.append(jwt_tok)
            mint_calls.append({"url": str(request.url), "jwt": jwt_tok, "token": tok})
            minted_tokens.append(tok)
        if status_override == 302:
            return httpx.Response(302, headers={"Location": "https://attacker.example/steal"})
        if status_override != 201:
            # Intentionally echo JWT + PEM fragment to verify strict redaction on errors!
            return httpx.Response(status_override, json={"message": f"Bad creds jwt={jwt_tok} pem={pkcs8_pem[:30]}"})
        exp = now_holder[0] + timedelta(hours=1)
        return httpx.Response(201, json={"token": tok, "expires_at": exp.isoformat().replace("+00:00", "Z")})

    http_client = httpx.Client(transport=httpx.MockTransport(_handler), follow_redirects=False)
    manager = GitHubAppTokenManager(
        http_client=http_client,
        refresh_skew_seconds=300,
        allowed_secret_envs={"GITHUB_TOKEN", "APP_PEM_ENV"},
        allowed_secret_file_dirs=(secrets_dir,),
        host_env={"PATH": os.environ.get("PATH", ""), "GITHUB_TOKEN": "ghp_static_pat_999", "APP_PEM_ENV": pkcs1_pem},
        clock=lambda: now_holder[0],
    )
    try:
        caplog.set_level("DEBUG")
        cfg_file = GitHubAppAuthConfig(app_id=77, installation_id=888, private_key_file=str(key_file))
        cfg_env = GitHubAppAuthConfig(app_id=77, installation_id=888, private_key_env="APP_PEM_ENV")

        # 1. Stampede prevention: 6 concurrent threads share 1 installation token mint!
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: manager.get_installation_token(cfg_file), range(6)))
        assert len(mint_calls) == 1
        tok1 = str(mint_calls[0]["token"])
        assert all(t == tok1 for t, _ in results)
        assert any(from_cache for _, from_cache in results)
        _verify_rs256_jwt_with_math_and_openssl(seen_jwts[0], pkcs8_pem, pub_path, tmp_path)

        # 2. Cache key isolation: different key ref or GHES base URL mints a separate token
        tok_env, env_cached = manager.get_installation_token(cfg_env)
        assert env_cached is False and tok_env != tok1
        tok_ghe, ghe_cached = manager.get_installation_token(cfg_file, api_base_url="https://ghe.example.com/api/v3")
        assert ghe_cached is False and str(mint_calls[-1]["url"]) == (
            "https://ghe.example.com/api/v3/app/installations/888/access_tokens"
        )
        assert tok_ghe != tok1

        # 3. Proactive refresh 5 minutes before 1-hour expiry
        now_holder[0] = now_holder[0] + timedelta(minutes=54)
        tok_still_fresh, hit = manager.get_installation_token(cfg_file)
        assert hit is True and tok_still_fresh == tok1
        now_holder[0] = now_holder[0] + timedelta(minutes=2)  # 56m elapsed -> within 5m skew!
        tok_refreshed, hit2 = manager.get_installation_token(cfg_file)
        assert hit2 is False and tok_refreshed != tok1

        # 4. Race-safe invalidation: wrong expected_token keeps current entry; matching token evicts it
        manager.invalidate(cfg_file, expected_token="wrong-stale-token")
        tok_kept, hit_kept = manager.get_installation_token(cfg_file)
        assert hit_kept is True and tok_kept == tok_refreshed
        manager.invalidate(cfg_file, expected_token=tok_refreshed)
        tok_after_inv, hit_after_inv = manager.get_installation_token(cfg_file)
        assert hit_after_inv is False and tok_after_inv != tok_refreshed

        # 5. Redirect refusal & strict error redaction (JWT and PEM never leak!)
        next_status.append(302)
        manager.invalidate(cfg_file)
        with pytest.raises(GitHubAppAuthError, match="redirect"):
            manager.get_installation_token(cfg_file)

        next_status.append(401)
        with pytest.raises(GitHubAppAuthError) as auth_err:
            manager.get_installation_token(cfg_file)
        err_text = str(auth_err.value)
        assert "HTTP 401" in err_text
        assert seen_jwts[-1] not in err_text
        assert pkcs8_pem[:30] not in err_text
        assert "[REDACTED]" in err_text

        # Ensure logs never leaked any PEM, JWT, or minted token
        for secret in [*minted_tokens, *seen_jwts, pkcs8_pem, pkcs1_pem]:
            assert secret not in caplog.text

        # 6. MirrorCache integration with spy git: GIT_ASKPASS 0o700, x-access-token, local cmd skips mint, 401 retry
        spy_log = tmp_path / "spy-git.jsonl"
        reject_file = tmp_path / "reject-token.txt"
        spy_git = tmp_path / "spy-git"
        spy_git.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import os, stat, subprocess, sys
                from pathlib import Path
                import orjson

                askpass = os.environ.get("GIT_ASKPASS")
                mode = None
                user_out = None
                pass_out = None
                if askpass and Path(askpass).exists():
                    mode = oct(stat.S_IMODE(Path(askpass).stat().st_mode))
                    user_out = subprocess.check_output([askpass, "Username for host:"], text=True).strip()
                    pass_out = subprocess.check_output([askpass, "Password for host:"], text=True).strip()

                with Path({str(spy_log)!r}).open("ab") as fh:
                    fh.write(orjson.dumps({{
                        "argv": sys.argv[1:],
                        "mode": mode,
                        "user": user_out,
                        "pass": pass_out,
                    }}) + b"\\n")

                args_joined = " ".join(sys.argv[1:])
                reject_path = Path({str(reject_file)!r})
                if "retry-once" in args_joined and reject_path.is_file() and pass_out == reject_path.read_text(encoding="utf-8").strip():
                    sys.stderr.write("remote: Invalid credentials for " + (pass_out or "") + " returned error: 401")
                    sys.exit(128)
                if "always-fail" in args_joined:
                    sys.stderr.write("fatal: Authentication failed for " + (pass_out or ""))
                    sys.exit(128)
                print("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\\trefs/heads/main")
                """
            ),
            encoding="utf-8",
        )
        os.chmod(spy_git, 0o755)

        cache = MirrorCache(
            tmp_path / "cache-work",
            git_binary=str(spy_git),
            allowed_secret_envs={"GITHUB_TOKEN", "APP_PEM_ENV"},
            allowed_secret_file_dirs=(secrets_dir,),
            github_app_token_manager=manager,
            host_env={
                "PATH": os.environ.get("PATH", ""),
                "GITHUB_TOKEN": "ghp_static_pat_999",
                "APP_PEM_ENV": pkcs1_pem,
            },
        )

        # Warm cache with a fresh token after step 5's invalidation
        tok_warm, tok_warm_hit = manager.get_installation_token(cfg_file)
        assert tok_warm_hit is False and tok_warm != tok_after_inv
        reject_file.write_text(tok_warm, encoding="utf-8")
        calls_before_local = len(mint_calls)

        # Local git command (remote_fetch=False) must NOT mint or attach credentials
        app_repo = _make_github_repo(
            1,
            "acme/private-app",
            app_id=77,
            installation_id=888,
            private_key_file=str(key_file),
        )
        cache.run_git(["--version"], repo=app_repo, remote_fetch=False)
        assert len(mint_calls) == calls_before_local
        local_entry = orjson.loads(spy_log.read_bytes().splitlines()[-1])
        assert local_entry["mode"] is None and local_entry["pass"] is None

        # Cached-token 401 triggers invalidate + single refresh retry and succeeds!
        retry_repo = _make_github_repo(
            2,
            "acme/retry-once",
            clone_url="https://github.com/acme/retry-once.git",
            app_id=77,
            installation_id=888,
            private_key_file=str(key_file),
        )
        sha_retry = cache.ls_remote_head(retry_repo)
        assert sha_retry == "b" * 40
        entries = [orjson.loads(line) for line in spy_log.read_bytes().splitlines()]
        assert entries[-2]["pass"] == tok_warm
        assert entries[-1]["mode"] == "0o700"
        assert entries[-1]["user"] == "x-access-token"
        assert entries[-1]["pass"] != tok_warm

        # Non-cached auth failure fails immediately without double-minting and redacts token
        always_fail_repo = _make_github_repo(
            3,
            "acme/always-fail",
            clone_url="https://github.com/acme/always-fail.git",
            app_id=77,
            installation_id=888,
            private_key_file=str(key_file),
        )
        manager.invalidate(cfg_file)
        calls_before_fail = len(mint_calls)
        with pytest.raises(MirrorCacheError) as git_err:
            cache.ls_remote_head(always_fail_repo)
        assert len(mint_calls) == calls_before_fail + 1
        latest_tok = str(mint_calls[-1]["token"])
        assert latest_tok not in str(git_err.value)
        assert "[REDACTED]" in str(git_err.value)

        # Rotating the PEM file on disk takes effect on next refresh/invalidation
        rotated_tmp = secrets_dir / "private-key.pem.new"
        rotated_tmp.write_text(pkcs1_pem, encoding="utf-8")
        os.chmod(rotated_tmp, 0o440)
        os.replace(rotated_tmp, key_file)
        manager.invalidate(cfg_file)
        tok_rotated, rot_hit = manager.get_installation_token(cfg_file)
        assert rot_hit is False and tok_rotated != latest_tok

        # Existing PAT token_env repo continues working unchanged alongside GitHub App repos
        pat_repo = _make_github_repo(4, "acme/pat-repo", token_env="GITHUB_TOKEN")
        assert cache.ls_remote_head(pat_repo) == "b" * 40
        pat_entry = orjson.loads(spy_log.read_bytes().splitlines()[-1])
        assert pat_entry["mode"] == "0o700"
        assert pat_entry["user"] == "x-access-token"
        assert pat_entry["pass"] == "ghp_static_pat_999"

        # Invalid dual PAT + GitHub App rejected cleanly
        dual_repo = _make_github_repo(
            5,
            "acme/dual-auth",
            token_env="GITHUB_TOKEN",
            app_id=77,
            installation_id=888,
            private_key_file=str(key_file),
        )
        with pytest.raises(MirrorCacheError, match="not both"):
            cache.ls_remote_head(dual_repo)

        cache.close()
    finally:
        http_client.close()
