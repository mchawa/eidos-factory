"""Tests for INV-AUTH-TOKEN-SCOPED-AND-HASHED: SHA-256 token auth, scoping, expiry, revocation, and rate limits."""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from api_index.services.auth import (
    ADMIN_TOKEN_PREFIX,
    BOOTSTRAP_ADMIN_PRINCIPAL_ID,
    READ_TOKEN_PREFIX,
    AuthError,
    TokenAuthenticator,
    TokenRateLimiter,
    extract_bearer_token,
    generate_api_token,
    hash_api_token,
    verify_api_token_hash,
)

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


@pytest.mark.invariant
def test_token_hashing_scoping_expiry_revocation_and_rate_limit() -> None:
    """Verify INV-AUTH-TOKEN-SCOPED-AND-HASHED across generation, SHA-256 verify, bootstrap admin, scoping, debounce, and rate limits."""
    read_plain, read_prefix, read_hash = generate_api_token("read")
    admin_plain, admin_prefix, admin_hash = generate_api_token("admin")
    assert read_plain.startswith(READ_TOKEN_PREFIX)
    assert admin_plain.startswith(ADMIN_TOKEN_PREFIX)
    assert read_prefix == read_plain[:16]
    assert admin_prefix == admin_plain[:16]
    assert len(read_hash) == 64 and read_hash == hash_api_token(read_plain)
    assert verify_api_token_hash(read_plain, read_hash) is True
    assert verify_api_token_hash(read_plain + "x", read_hash) is False
    with pytest.raises(ValueError, match="Unsupported token role"):
        generate_api_token(cast(Any, "superadmin"))

    assert extract_bearer_token("Bearer abc123") == "abc123"
    assert extract_bearer_token("bearer xyz") == "xyz"
    for bad_header in (None, "", "Basic abc", "Bearer", "Bearer ", "Bearer a b", "Bearer tok\nen"):
        with pytest.raises(AuthError) as exc_info:
            extract_bearer_token(bad_header)
        assert exc_info.value.status_code == 401

    async def _run() -> None:
        now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
        mono = [1000.0]

        store = InMemoryApiIndexRepository(clock=lambda: now)
        repo_a = await store.create_repo(forge="github", slug="acme/alpha")
        repo_b = await store.create_repo(forge="github", slug="acme/beta")

        with pytest.raises(ValueError, match="all_repos"):
            await store.create_api_token(
                name="bad-admin",
                token_prefix=admin_prefix,
                token_hash=admin_hash,
                role="admin",
                scope_mode="selected_repos",
                repo_ids=[repo_a.id],
            )

        scoped_rec = await store.create_api_token(
            name="ci-alpha",
            token_prefix=read_prefix,
            token_hash=read_hash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo_a.id],
            rate_limit_rpm=60,
            expires_at=now + timedelta(hours=1),
        )
        all_plain, all_prefix, all_hash = generate_api_token("read")
        await store.create_api_token(
            name="dev-all",
            token_prefix=all_prefix,
            token_hash=all_hash,
            role="read",
            scope_mode="all_repos",
        )
        exp_plain, exp_prefix, exp_hash = generate_api_token("read")
        await store.create_api_token(
            name="expired",
            token_prefix=exp_prefix,
            token_hash=exp_hash,
            role="read",
            scope_mode="all_repos",
            expires_at=now - timedelta(seconds=1),
        )
        await store.create_api_token(
            name="db-admin",
            token_prefix=admin_prefix,
            token_hash=admin_hash,
            role="admin",
            scope_mode="all_repos",
        )

        fetched = await store.get_api_token(scoped_rec.id)
        assert fetched is not None
        assert fetched.token_hash == read_hash
        assert read_plain not in repr(fetched)

        auth = TokenAuthenticator(
            store,
            host_env={"ADMIN_API_TOKEN": "bootstrap-secret-value-123456"},
            touch_debounce_seconds=60.0,
            max_debounce_entries=2,
            monotonic_clock=lambda: mono[0],
        )

        boot = await auth.authenticate_bearer("Bearer bootstrap-secret-value-123456", now=now)
        assert boot.is_bootstrap is True
        assert boot.role == "admin"
        assert boot.rate_limit_key == BOOTSTRAP_ADMIN_PRINCIPAL_ID
        assert boot.actor_label == "bootstrap-admin"
        assert boot.can_access_repo(repo_a.id) and boot.can_access_repo(repo_b.id)
        boot.require_admin()
        boot.require_repo_access(repo_b.id)

        scoped_p = await auth.authenticate_bearer(f"Bearer {read_plain}", now=now)
        assert scoped_p.token_id == scoped_rec.id
        assert scoped_p.rate_limit_key == f"token:{scoped_rec.id}"
        assert scoped_p.actor_label == f"token:{scoped_rec.id}:ci-alpha"
        assert scoped_p.can_access_repo(repo_a.id) is True
        assert scoped_p.can_access_repo(repo_b.id) is False
        scoped_p.require_repo_access(repo_a.id)
        with pytest.raises(AuthError) as exc_repo:
            scoped_p.require_repo_access(repo_b.id)
        assert exc_repo.value.status_code == 403
        with pytest.raises(AuthError) as exc_admin:
            scoped_p.require_admin()
        assert exc_admin.value.status_code == 403

        tok_after_1 = await store.get_api_token(scoped_rec.id)
        assert tok_after_1 is not None and tok_after_1.last_used_at == now
        mono[0] = 1020.0
        await auth.authenticate_token(read_plain, now=now + timedelta(seconds=20))
        tok_after_2 = await store.get_api_token(scoped_rec.id)
        assert tok_after_2 is not None and tok_after_2.last_used_at == now
        mono[0] = 1065.0
        await auth.authenticate_token(read_plain, now=now + timedelta(seconds=65))
        tok_after_3 = await store.get_api_token(scoped_rec.id)
        assert tok_after_3 is not None and tok_after_3.last_used_at == now + timedelta(seconds=65)

        async def _flaky_touch(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("transient db error")

        orig_touch = store.touch_token_last_used
        store.touch_token_last_used = _flaky_touch  # type: ignore[method-assign]
        mono[0] = 1200.0
        resilient_p = await auth.authenticate_token(all_plain, now=now + timedelta(seconds=200))
        assert resilient_p.can_access_repo(repo_b.id) is True
        store.touch_token_last_used = orig_touch  # type: ignore[method-assign]

        await auth.authenticate_token(admin_plain, now=now + timedelta(seconds=201))
        assert len(auth._last_touch) <= 2

        with pytest.raises(AuthError) as exc_exp:
            await auth.authenticate_token(exp_plain, now=now)
        assert exc_exp.value.status_code == 401
        assert "expired" in exc_exp.value.message.lower()

        for invalid in ("eidos_rk_unknown", "", "tok\x00bad"):
            with pytest.raises(AuthError) as exc_inv:
                await auth.authenticate_token(invalid, now=now)
            assert exc_inv.value.status_code == 401

        revoked = await store.revoke_api_token(scoped_rec.id)
        assert revoked is not None and revoked.revoked_at is not None
        with pytest.raises(AuthError) as exc_rev:
            await auth.authenticate_token(read_plain, now=now + timedelta(seconds=10))
        assert exc_rev.value.status_code == 401
        assert "revoked" in exc_rev.value.message.lower()

    asyncio.run(_run())

    t_mono = [100.0]
    limiter = TokenRateLimiter(max_buckets=3, stale_seconds=10.0, monotonic_clock=lambda: t_mono[0])
    d1 = limiter.check("token:1", limit_rpm=2)
    d2 = limiter.check("token:1", limit_rpm=2)
    d3 = limiter.check("token:1", limit_rpm=2)
    assert d1.allowed is True and d1.remaining == 1
    assert d2.allowed is True and d2.remaining == 0
    assert d3.allowed is False and d3.remaining == 0 and d3.retry_after_seconds > 0

    t_mono[0] = 130.0
    d4 = limiter.check("token:1", limit_rpm=2)
    assert d4.allowed is True

    for i in range(10):
        limiter.check(f"token:extra-{i}", limit_rpm=10, now_monotonic=130.0 + i * 0.1)
    assert limiter.bucket_count <= 3

    with pytest.raises(ValueError, match="principal_key"):
        limiter.check("  ", limit_rpm=10)
    with pytest.raises(ValueError, match="limit_rpm"):
        limiter.check("token:1", limit_rpm=0)
    with pytest.raises(ValueError, match="cost"):
        limiter.check("token:1", limit_rpm=10, cost=0.0)
    with pytest.raises(ValueError, match="max_buckets"):
        TokenRateLimiter(max_buckets=0)
