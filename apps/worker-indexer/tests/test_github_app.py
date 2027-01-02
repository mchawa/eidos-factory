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
from typing import Any, cast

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


def _der_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_int(val: int) -> bytes:
    if val == 0:
        return b"\x02\x01\x00"
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return b"\x02" + _der_len(len(raw)) + raw


def _wrap_pkcs1_pem(der: bytes) -> str:
    dashes = "-" * 5
    b64 = base64.b64encode(der).decode("ascii")
    return f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\n{b64}\n{dashes}END RSA PRIVATE KEY{dashes}"


def _encode_pkcs1_ints(ints: list[int]) -> bytes:
    body = b"".join(_der_int(v) for v in ints)
    return b"\x30" + _der_len(len(body)) + body


def test_rsa_key_sizes_bom_malformed_der_and_invalid_math(tmp_path: Path) -> None:
    """Verify 3072/4096-bit keys, UTF-8 BOM PEM, encrypted PKCS#1 rejection, malformed DER, and RSA/CRT math checks."""
    fixed_now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)

    # 3072-bit & 4096-bit keys (PKCS#8 and PKCS#1) sign valid OpenSSL-verified RS256 JWTs
    for bits in (3072, 4096):
        p8, p1, pub = _generate_ephemeral_rsa_keys(tmp_path, bits=bits)
        for pem in (p8, p1):
            jwt_tok = sign_rs256_jwt(777, pem, now=fixed_now)
            header, payload = _verify_rs256_jwt_with_math_and_openssl(jwt_tok, pem, pub, tmp_path)
            assert header["alg"] == "RS256" and payload["iss"] == "777"

    # UTF-8 BOM prefix accepted cleanly; oversized PEM (>64 KiB) rejected
    p8_2k, p1_2k, pub_2k = _generate_ephemeral_rsa_keys(tmp_path, bits=2048)
    bom_jwt = sign_rs256_jwt(42, "\ufeff" + p8_2k, now=fixed_now)
    _verify_rs256_jwt_with_math_and_openssl(bom_jwt, p8_2k, pub_2k, tmp_path)

    with pytest.raises(GitHubAppAuthError, match="maximum allowed size"):
        parse_rsa_private_key_pem(p8_2k + (" " * 70_000))

    # Encrypted PKCS#1 PEM (Proc-Type / DEK-Info) rejected
    dashes = "-" * 5
    enc_pkcs1 = (
        f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\n"
        "Proc-Type: 4,ENCRYPTED\n"
        "DEK-INFO: AES-128-CBC,00112233445566778899AABBCCDDEEFF\n\n"
        "AAAA\n"
        f"{dashes}END RSA PRIVATE KEY{dashes}"
    )
    with pytest.raises(GitHubAppAuthError, match="Encrypted"):
        parse_rsa_private_key_pem(enc_pkcs1)

    # Malformed DER cases: indefinite length (0x80), non-minimal length, leading-zero length, negative int, non-canonical int
    malformed_ders = [
        b"\x30\x80\x02\x01\x00\x00\x00",  # indefinite length 0x80
        b"\x30\x81\x03\x02\x01\x00",  # non-minimal long length (<0x80)
        b"\x30\x82\x00\x03\x02\x01\x00",  # non-canonical leading zero in length
        b"\x30\x03\x02\x01\x80",  # negative INTEGER (high bit set)
        b"\x30\x04\x02\x02\x00\x01",  # non-canonical INTEGER leading zero padding
    ]
    for bad_der in malformed_ders:
        with pytest.raises(GitHubAppAuthError, match="Malformed"):
            parse_rsa_private_key_pem(_wrap_pkcs1_pem(bad_der))

    # Decode real 2048-bit PKCS#1 integers to craft invalid RSA math / CRT mutations
    from worker_indexer.services.github_app import MAX_RSA_KEY_BITS, _parse_der_integer, _read_der_tlv

    raw_p1_der = base64.b64decode("".join(line.strip() for line in p1_2k.splitlines()[1:-1]))
    _, seq_body, _ = _read_der_tlv(raw_p1_der, 0)
    pos = 0
    real_ints: list[int] = []
    for _ in range(9):
        _, val, pos = _read_der_tlv(seq_body, pos)
        real_ints.append(_parse_der_integer(val))
    version, n, e, d, p, q, dp, dq, qinv = real_ints

    # Bad dp, dq, qinv rejected
    for mutated in (
        [version, n, e, d, p, q, dp + 1, dq, qinv],
        [version, n, e, d, p, q, dp, dq + 1, qinv],
        [version, n, e, d, p, q, dp, dq, (qinv + 1) % p or 1],
    ):
        with pytest.raises(GitHubAppAuthError, match="CRT"):
            parse_rsa_private_key_pem(_wrap_pkcs1_pem(_encode_pkcs1_ints(mutated)))

    # p == q rejected
    n_sq = p * p
    phi_sq = p - 1
    d_sq = pow(e, -1, phi_sq)
    with pytest.raises(GitHubAppAuthError, match="primes"):
        parse_rsa_private_key_pem(_wrap_pkcs1_pem(_encode_pkcs1_ints([0, n_sq, e, d_sq, p, p, d_sq, d_sq, 1])))

    # Even p rejected
    even_p = 1 << 1024
    odd_q = q
    n_even = even_p * odd_q
    with pytest.raises(GitHubAppAuthError, match="primes"):
        parse_rsa_private_key_pem(_wrap_pkcs1_pem(_encode_pkcs1_ints([0, n_even, e, d, even_p, odd_q, 1, 1, 1])))

    # Oversized modulus (> MAX_RSA_KEY_BITS) rejected cleanly
    huge_n = (1 << MAX_RSA_KEY_BITS) + 1
    with pytest.raises(GitHubAppAuthError, match=str(MAX_RSA_KEY_BITS)):
        parse_rsa_private_key_pem(_wrap_pkcs1_pem(_encode_pkcs1_ints([0, huge_n, e, d, p, q, dp, dq, qinv])))

    # Reject bool / non-int / overflow / NaN / inf arguments on sign_rs256_jwt and GitHubAppTokenManager
    with pytest.raises(GitHubAppAuthError):
        sign_rs256_jwt(cast(Any, True), p8_2k, now=fixed_now)
    with pytest.raises(GitHubAppAuthError):
        sign_rs256_jwt(9_223_372_036_854_775_808, p8_2k, now=fixed_now)
    with pytest.raises(GitHubAppAuthError):
        sign_rs256_jwt(1, p8_2k, now=fixed_now, iat_skew_seconds=cast(Any, True))
    with pytest.raises(GitHubAppAuthError):
        sign_rs256_jwt(1, p8_2k, now=fixed_now, ttl_seconds=cast(Any, True))
    with pytest.raises(GitHubAppAuthError):
        sign_rs256_jwt(1, p8_2k, now=fixed_now, ttl_seconds=cast(Any, 1.5))

    for bad_timeout in (0, -1.0, float("nan"), float("inf"), float("-inf"), True):
        with pytest.raises(ValueError, match="timeout_seconds"):
            GitHubAppTokenManager(timeout_seconds=cast(Any, bad_timeout))
    for bad_skew in (-1, True, 1.5):
        with pytest.raises(ValueError, match="refresh_skew_seconds"):
            GitHubAppTokenManager(refresh_skew_seconds=cast(Any, bad_skew))


def test_github_app_http_errors_ssrf_monotonic_and_mirror_cache_403_behavior(tmp_path: Path) -> None:
    """Verify HTTP failure/size/redaction edge cases, direct SSRF refusal, monotonic freshness, sync_mirror fetch,
    attempt-1 403 non-eviction of fresh org token, and TimeoutExpired non-chaining."""
    pkcs8_pem, _pkcs1_pem, _pub = _generate_ephemeral_rsa_keys(tmp_path, bits=2048)
    cfg = GitHubAppAuthConfig(app_id=55, installation_id=66, private_key_env="APP_PEM")
    host_env = {"PATH": os.environ.get("PATH", ""), "APP_PEM": pkcs8_pem}
    wall_now = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
    mono_now = [1000.0]

    # 1. Direct SSRF refusal + uppercase HTTPS normalization + explicit loopback opt-in
    calls_urls: list[str] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        calls_urls.append(str(request.url))
        exp = (wall_now[0] + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        return httpx.Response(201, json={"token": f"ghs_tok_{len(calls_urls)}", "expires_at": exp})

    ok_client = httpx.Client(transport=httpx.MockTransport(_ok_handler), follow_redirects=False)
    mgr_strict = GitHubAppTokenManager(
        http_client=ok_client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        clock=lambda: wall_now[0],
        monotonic_clock=lambda: mono_now[0],
    )
    try:
        for blocked_url in (
            "https://169.254.169.254/latest",
            "https://10.0.0.1/api/v3",
            "http://127.0.0.1:9443/api/v3",
            "https://api.github.com/bad path",
            "https://api.github.com\r\n",
            "file:///etc/passwd",
        ):
            with pytest.raises(GitHubAppAuthError):
                mgr_strict.get_installation_token(cfg, api_base_url=blocked_url)

        # Uppercase HTTPS:// accepted and shares normalized cache key with lowercase https://
        tok_upper, hit_upper = mgr_strict.get_installation_token(cfg, api_base_url="HTTPS://API.GITHUB.COM/")
        assert hit_upper is False and calls_urls[-1].startswith("https://api.github.com/")
        tok_lower, hit_lower = mgr_strict.get_installation_token(cfg, api_base_url="https://api.github.com")
        assert hit_lower is True and tok_lower == tok_upper

        # Backward NTP wall-clock jump still triggers proactive refresh via monotonic clock!
        wall_now[0] = wall_now[0] - timedelta(minutes=30)  # wall clock jumped backward
        mono_now[0] += 3350.0  # 3350s elapsed out of 3600s -> within 300s refresh_skew!
        tok_after_ntp, hit_ntp = mgr_strict.get_installation_token(cfg)
        assert hit_ntp is False and tok_after_ntp != tok_upper
    finally:
        ok_client.close()

    # Loopback opt-in works on GitHubAppTokenManager
    loop_client = httpx.Client(transport=httpx.MockTransport(_ok_handler), follow_redirects=False)
    mgr_loop = GitHubAppTokenManager(
        http_client=loop_client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        allow_loopback=True,
        clock=lambda: wall_now[0],
        monotonic_clock=lambda: mono_now[0],
    )
    try:
        tok_lb, hit_lb = mgr_loop.get_installation_token(cfg, api_base_url="http://127.0.0.1:9443/api/v3")
        assert hit_lb is False and tok_lb.startswith("ghs_tok_")
    finally:
        loop_client.close()

    # 2. HTTP failure edge cases: timeout, PEM-in-HTTPError redaction, truncated JWT & ghs_ redaction,
    # non-JSON 500, oversized Content-Length & chunked body, invalid JSON, empty token, expired expires_at
    dashes = "-" * 5
    fake_pem_leak = f"{dashes}BEGIN RSA PRIVATE KEY{dashes} leak"
    responses_queue: list[object] = [
        httpx.ReadTimeout("timed out sending eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiI1NSJ9 and ghs_leakedToken99"),
        httpx.ConnectError(f"boom {fake_pem_leak}"),
        httpx.Response(500, text="<html>500 eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiI1NSJ9 ghs_errTok77</html>"),
        httpx.Response(201, content=b"x" * 10, headers={"content-length": "999999"}),
        httpx.Response(201, content=b"x" * (65 * 1024)),
        httpx.Response(201, content=b"not-valid-json"),
        httpx.Response(201, json=["not-an-object"]),
        httpx.Response(201, json={"token": "   ", "expires_at": "2027-01-01T13:00:00Z"}),
        httpx.Response(201, json={"token": "ghs_valid_tok", "expires_at": "2027-01-01T11:00:00Z"}),
    ]

    def _err_handler(_request: httpx.Request) -> httpx.Response:
        nxt = responses_queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        assert isinstance(nxt, httpx.Response)
        return nxt

    err_client = httpx.Client(transport=httpx.MockTransport(_err_handler), follow_redirects=False)
    mgr_err = GitHubAppTokenManager(
        http_client=err_client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        clock=lambda: datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC),
    )
    try:
        # ReadTimeout with truncated JWT + ghs_ token scrubbed
        with pytest.raises(GitHubAppAuthError) as e_timeout:
            mgr_err.get_installation_token(cfg)
        assert "eyJhbGciOiJSUzI1NiJ9" not in str(e_timeout.value)
        assert "ghs_leakedToken99" not in str(e_timeout.value)
        assert "[REDACTED]" in str(e_timeout.value)

        # ConnectError containing PEM material scrubbed
        with pytest.raises(GitHubAppAuthError) as e_pem_http:
            mgr_err.get_installation_token(cfg)
        assert "BEGIN RSA PRIVATE KEY" not in str(e_pem_http.value)
        assert "[REDACTED]" in str(e_pem_http.value)

        # Non-JSON 500 error body with truncated JWT + ghs_ token scrubbed
        with pytest.raises(GitHubAppAuthError) as e_500:
            mgr_err.get_installation_token(cfg)
        assert "HTTP 500" in str(e_500.value)
        assert "eyJhbGciOiJSUzI1NiJ9" not in str(e_500.value)
        assert "ghs_errTok77" not in str(e_500.value)

        # Oversized Content-Length and oversized streaming body rejected
        with pytest.raises(GitHubAppAuthError, match="maximum allowed size"):
            mgr_err.get_installation_token(cfg)
        with pytest.raises(GitHubAppAuthError, match="maximum allowed size"):
            mgr_err.get_installation_token(cfg)

        # Invalid JSON, non-object payload, empty token, and already-expired token rejected
        with pytest.raises(GitHubAppAuthError, match="invalid JSON"):
            mgr_err.get_installation_token(cfg)
        with pytest.raises(GitHubAppAuthError, match="non-object"):
            mgr_err.get_installation_token(cfg)
        with pytest.raises(GitHubAppAuthError, match="empty token"):
            mgr_err.get_installation_token(cfg)
        with pytest.raises(GitHubAppAuthError, match="already expired"):
            mgr_err.get_installation_token(cfg)
    finally:
        err_client.close()

    # 3. MirrorCache: sync_mirror git fetch uses GitHub App auth, attempt-1 403 does NOT evict fresh org token,
    # and TimeoutExpired raises MirrorCacheError without chaining __cause__.
    mint_count = 0

    def _mint_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal mint_count
        mint_count += 1
        exp = (datetime(2027, 1, 1, 13, 0, 0, tzinfo=UTC)).isoformat().replace("+00:00", "Z")
        return httpx.Response(201, json={"token": f"ghs_org_token_{mint_count}", "expires_at": exp})

    mc_client = httpx.Client(transport=httpx.MockTransport(_mint_handler), follow_redirects=False)
    mc_mgr = GitHubAppTokenManager(
        http_client=mc_client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        clock=lambda: datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC),
    )
    try:
        spy_log = tmp_path / "spy-fetch.jsonl"
        spy_git = tmp_path / "spy-fetch-git"
        spy_git.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import os, subprocess, sys, time
                from pathlib import Path
                import orjson

                askpass = os.environ.get("GIT_ASKPASS")
                pass_out = subprocess.check_output([askpass, "Password:"], text=True).strip() if askpass else None
                argv = sys.argv[1:]
                with Path({str(spy_log)!r}).open("ab") as fh:
                    fh.write(orjson.dumps({{"argv": argv, "pass": pass_out}}) + b"\\n")

                joined = " ".join(argv)
                if "hang-timeout" in joined:
                    sys.stderr.write("secret=" + (pass_out or ""))
                    sys.stderr.flush()
                    time.sleep(5)
                if "repo-403" in joined:
                    sys.stderr.write("fatal: unable to access repo: The requested URL returned error: 403 " + (pass_out or ""))
                    sys.exit(128)
                if "init" in argv and "--bare" in argv:
                    target = Path(argv[-1])
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "HEAD").write_text("ref: refs/heads/main\\n", encoding="utf-8")
                    sys.exit(0)
                if "rev-parse" in argv:
                    print("a" * 40)
                    sys.exit(0)
                if "ls-remote" in argv:
                    print("a" * 40 + "\\trefs/heads/main")
                    sys.exit(0)
                sys.exit(0)
                """
            ),
            encoding="utf-8",
        )
        os.chmod(spy_git, 0o755)

        cache = MirrorCache(
            tmp_path / "mc-work",
            git_binary=str(spy_git),
            git_timeout_seconds=1,
            allowed_secret_envs={"APP_PEM"},
            github_app_token_manager=mc_mgr,
            host_env=host_env,
        )

        # a) sync_mirror git fetch attaches freshly minted GitHub App token via GIT_ASKPASS
        fetch_repo = _make_github_repo(
            10,
            "acme/fetch-app",
            clone_url="https://github.com/acme/fetch-app.git",
            app_id=55,
            installation_id=66,
            private_key_env="APP_PEM",
        )
        _, sha, is_default, _ = cache.sync_mirror(fetch_repo)
        assert sha == "a" * 40 and is_default is True
        assert mint_count == 1
        logged = [orjson.loads(line) for line in spy_log.read_bytes().splitlines()]
        fetch_call = next(entry for entry in logged if "fetch" in entry["argv"])
        assert fetch_call["pass"] == "ghs_org_token_1"

        # b) Cached token hitting 403 on repo-403 invalidates attempt-0 and mints fresh token #2;
        # attempt-1 403 MUST NOT evict fresh token #2 from the shared org cache!
        forbidden_repo = _make_github_repo(
            11,
            "acme/repo-403",
            clone_url="https://github.com/acme/repo-403.git",
            app_id=55,
            installation_id=66,
            private_key_env="APP_PEM",
        )
        with pytest.raises(MirrorCacheError) as err_403:
            cache.ls_remote_head(forbidden_repo)
        assert mint_count == 2
        assert "ghs_org_token_2" not in str(err_403.value)

        # Sibling healthy repo gets a CACHE HIT on ghs_org_token_2 (zero extra mint!)
        sibling_tok, sibling_cached = mc_mgr.get_installation_token(cfg)
        assert sibling_cached is True and sibling_tok == "ghs_org_token_2"
        assert mint_count == 2

        # Cold-cache (from_cache=False) 403 ALSO must not evict freshly minted token #3
        mc_mgr.invalidate(cfg)
        with pytest.raises(MirrorCacheError):
            cache.ls_remote_head(forbidden_repo)
        assert mint_count == 3
        kept_tok, kept_cached = mc_mgr.get_installation_token(cfg)
        assert kept_cached is True and kept_tok == "ghs_org_token_3"

        # c) TimeoutExpired raises MirrorCacheError with __cause__ is None (never retaining unredacted stderr)
        hang_repo = _make_github_repo(
            12,
            "acme/hang-timeout",
            clone_url="https://github.com/acme/hang-timeout.git",
            app_id=55,
            installation_id=66,
            private_key_env="APP_PEM",
        )
        with pytest.raises(MirrorCacheError, match="timed out") as timeout_err:
            cache.ls_remote_head(hang_repo, timeout=1)
        assert timeout_err.value.__cause__ is None
        assert "ghs_org_token_3" not in str(timeout_err.value)
        cache.close()
    finally:
        mc_client.close()


def test_github_app_permission_scoping_and_dns_ssrf_validation(tmp_path: Path) -> None:
    """Verify L-WORKER-2 (scoped installation permissions & cache key isolation) and M16 (DNS-resolved IP SSRF guard)."""
    import socket

    from worker_indexer.services.github_app import (
        GITHUB_APP_PERMISSIONS_READ,
        GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN,
        validate_resolved_url_ips,
    )

    pkcs8_pem, _pkcs1_pem, _pub = _generate_ephemeral_rsa_keys(tmp_path, bits=2048)
    cfg = GitHubAppAuthConfig(app_id=88, installation_id=99, private_key_env="APP_PEM")
    host_env = {"APP_PEM": pkcs8_pem}
    now = datetime(2027, 1, 2, 0, 0, 0, tzinfo=UTC)

    sent_payloads: list[dict[str, object]] = []

    def _perm_handler(request: httpx.Request) -> httpx.Response:
        body = orjson.loads(request.content)
        sent_payloads.append(body)
        idx = len(sent_payloads)
        return httpx.Response(
            201,
            json={
                "token": f"ghs_scoped_{idx}",
                "expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(_perm_handler), follow_redirects=False)
    mgr = GitHubAppTokenManager(
        http_client=client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        clock=lambda: now,
    )
    try:
        tok_read, hit1 = mgr.get_installation_token(cfg)
        assert hit1 is False and tok_read == "ghs_scoped_1"
        assert sent_payloads[-1] == {"permissions": dict(GITHUB_APP_PERMISSIONS_READ)}

        # Separate webhook admin scope mints a distinct cached token!
        tok_wh, hit2 = mgr.get_installation_token(cfg, permissions=GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN)
        assert hit2 is False and tok_wh == "ghs_scoped_2" and tok_wh != tok_read
        assert sent_payloads[-1] == {"permissions": dict(GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN)}

        # Read cache still hits tok_read; invalidating webhook scope preserves read cache!
        mgr.invalidate(cfg, permissions=GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN)
        assert mgr.get_installation_token(cfg) == (tok_read, True)
        tok_wh2, hit3 = mgr.get_installation_token(cfg, permissions=GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN)
        assert hit3 is False and tok_wh2 == "ghs_scoped_3"
    finally:
        client.close()

    # M16: DNS-resolved IP SSRF validation blocks private/loopback/metadata/SIIT-IPv6 and respects allowlists!
    def _make_resolver(*ips: str):
        def _resolve(_host: str, port: int, **_kw):
            return [
                (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips
            ]

        return _resolve

    # Public IP passes
    validate_resolved_url_ips("https://api.github.com/app", resolver=_make_resolver("140.82.121.6"))

    # Cloud metadata, private, loopback, SIIT IPv6, and mixed public+private all blocked by default!
    for blocked_ips in (
        ("169.254.169.254",),
        ("10.0.0.5",),
        ("127.0.0.1",),
        ("140.82.121.6", "10.0.0.5"),
        ("fd00:ec2::254",),
        ("::ffff:0:169.254.169.254",),
    ):
        with pytest.raises(ValueError, match=r"blocked|private|localhost|SSRF"):
            validate_resolved_url_ips("https://rebind.example.com/app", resolver=_make_resolver(*blocked_ips))

    # allow_private_host=True allows RFC1918 private IPs while STILL blocking cloud metadata!
    validate_resolved_url_ips(
        "https://ghe.corp.example/api/v3",
        allow_private_host=True,
        resolver=_make_resolver("10.1.2.3"),
    )
    with pytest.raises(ValueError, match=r"blocked|SSRF"):
        validate_resolved_url_ips(
            "https://ghe.corp.example/api/v3",
            allow_private_host=True,
            resolver=_make_resolver("169.254.169.254"),
        )

    # GitHubAppTokenManager blocks DNS rebinding to metadata IP BEFORE sending HTTP request!
    def _must_not_send(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("Token exchange must not fire when DNS resolves to metadata IP!")

    ssrf_client = httpx.Client(transport=httpx.MockTransport(_must_not_send), follow_redirects=False)
    ssrf_mgr = GitHubAppTokenManager(
        http_client=ssrf_client,
        host_env=host_env,
        allowed_secret_envs={"APP_PEM"},
        dns_resolver=_make_resolver("169.254.169.254"),
    )
    try:
        with pytest.raises(GitHubAppAuthError, match="DNS SSRF"):
            ssrf_mgr.get_installation_token(cfg, api_base_url="https://rebind.example.com")
    finally:
        ssrf_client.close()

    # Exercise _SSRFValidatingSyncTransport, _SSRFValidatingAsyncTransport, and invalid permission/DNS edge cases!
    import asyncio as _asyncio

    from worker_indexer.services.github_app import (
        _normalize_permissions,
        _SSRFValidatingAsyncTransport,
        _SSRFValidatingSyncTransport,
    )

    with pytest.raises(GitHubAppAuthError, match="non-empty mapping"):
        _normalize_permissions({})
    with pytest.raises(GitHubAppAuthError, match="invalid entries"):
        _normalize_permissions({"contents": "read\n"})

    def _dns_error(_h: str, _p: int, **_kw):
        raise OSError("NXDOMAIN")

    with pytest.raises(ValueError, match="DNS resolution failed"):
        validate_resolved_url_ips("https://nxdomain.example.com/x", resolver=_dns_error)
    with pytest.raises(ValueError, match="no IP addresses"):
        validate_resolved_url_ips("https://empty.example.com/x", resolver=lambda _h, _p, **_kw: [])
    # Literal public IP skips DNS resolver cleanly
    validate_resolved_url_ips("https://140.82.121.6/app", resolver=_dns_error)

    sync_transport = _SSRFValidatingSyncTransport(resolver=_make_resolver("169.254.169.254"))
    try:
        with pytest.raises(httpx.ConnectError, match="SSRF DNS validation"):
            sync_transport.handle_request(httpx.Request("GET", "https://rebind.example.com/app"))
    finally:
        sync_transport.close()

    async def _check_async_transport() -> None:
        async_transport = _SSRFValidatingAsyncTransport(resolver=_make_resolver("10.0.0.1"))
        try:
            with pytest.raises(httpx.ConnectError, match="SSRF DNS validation"):
                await async_transport.handle_async_request(httpx.Request("GET", "https://rebind.example.com/app"))
        finally:
            await async_transport.aclose()

    _asyncio.run(_check_async_transport())
