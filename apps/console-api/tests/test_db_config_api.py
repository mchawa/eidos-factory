"""Tests for DB-backed Console Setup/CRUD/Revision/Allocation APIs and dynamic intake."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from starlette.testclient import TestClient

from console_api import create_console_api_app
from factory_core.db import InMemoryFactoryStateStore, seed_factory_defaults
from factory_core.db.types import RuntimeLeaseRecord
from intake import TicketSubmission, create_intake_app

_TOKEN = "console-test-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}", "X-Factory-Actor": "alice"}


class _StubController:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_ticket_workflow(self, **kwargs: Any) -> str:
        self.started.append(kwargs)
        return str(kwargs["workflow_id"])

    async def signal_spec_approval(self, **kwargs: Any) -> None:
        return None

    async def cancel_ticket_workflow(self, **kwargs: Any) -> bool:
        return True

    async def trigger_delta_archive(self, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def trigger_wave_merge(self, **kwargs: Any) -> Any:
        raise NotImplementedError


def _make_store_and_client(
    *,
    env: dict[str, str] | None = None,
) -> tuple[InMemoryFactoryStateStore, TestClient, list[dict[str, Any]]]:
    store = InMemoryFactoryStateStore()
    asyncio.run(seed_factory_defaults(store))
    events: list[dict[str, Any]] = []
    store.add_event_listener(events.append)
    host_env = env if env is not None else {}
    host_env.setdefault("FACTORY_API_TOKEN", _TOKEN)
    app = create_console_api_app(store=store, controller=_StubController(), host_env=host_env)
    return store, TestClient(app), events


def test_secret_env_allowlist_and_no_raw_secrets() -> None:
    """Verify INV-DB-CONFIG-NO-RAW-SECRETS: allowlist enforcement, env-var names only, and repo vs sandbox separation."""
    _, client, _ = _make_store_and_client(
        env={
            "FACTORY_ALLOWED_SECRET_ENVS": "OPENAI_API_KEY,ANTHROPIC_API_KEY,GITHUB_TOKEN,GITHUB_WEBHOOK_SECRET,MCP_DOCS_KEY",
            "FACTORY_MAX_CONCURRENCY_CEILING": "25",
            "OPENAI_API_KEY": "sk-live-SUPER-SECRET-NEVER-LEAK-999999",
        }
    )

    # Secrets allowlist returns env NAMES only, never values
    sec = client.get("/v1/secrets/allowed", headers=_AUTH)
    assert sec.status_code == 200
    assert sec.json()["restricted"] is True
    assert "OPENAI_API_KEY" in sec.json()["allowed_env_names"]
    assert sec.json()["max_concurrency_ceiling"] == 25
    assert "SUPER-SECRET" not in sec.text

    # Setup status starts false with 2 seeded harnesses and 5 starter agents
    status = client.get("/v1/setup/status", headers=_AUTH).json()
    assert status["setup_completed"] is False
    assert status["repo_count"] == 0
    assert status["provider_count"] == 0
    assert status["agent_count"] == 5

    # Reject literal key in provider api_key_env
    bad_lit = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "openai", "api_key_env": "sk-1234567890abcdef1234", "max_concurrent_runs": 10},
    )
    assert bad_lit.status_code == 400

    # Reject env name outside FACTORY_ALLOWED_SECRET_ENVS
    bad_allow = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "google", "api_key_env": "GEMINI_API_KEY", "max_concurrent_runs": 10},
    )
    assert bad_allow.status_code == 400

    # Reject repo secret GITHUB_TOKEN used as provider sandbox api_key_env
    bad_repo_secret = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "openai", "api_key_env": "GITHUB_TOKEN", "max_concurrent_runs": 10},
    )
    assert bad_repo_secret.status_code == 400

    # Reject concurrency above FACTORY_MAX_CONCURRENCY_CEILING
    bad_ceil = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 30},
    )
    assert bad_ceil.status_code == 400

    # Complete Setup Wizard: repo legitimately accepts GITHUB_TOKEN / GITHUB_WEBHOOK_SECRET
    done = client.post(
        "/v1/setup/complete",
        headers=_AUTH,
        json={
            "factory_name": "acme-factory",
            "repository": {
                "slug": "acme/web",
                "forge": "github",
                "token_env": "GITHUB_TOKEN",
                "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
            },
            "provider": {
                "name": "openai",
                "api_key_env": "OPENAI_API_KEY",
                "max_concurrent_runs": 20,
            },
            "model": "gpt-5",
        },
    )
    assert done.status_code == 200, done.text
    assert done.json()["setup_completed"] is True
    assert "SUPER-SECRET" not in done.text

    # Backwards-compat /v1/config reflects live DB state & protected_paths
    cfg = client.get("/v1/config", headers=_AUTH)
    assert cfg.status_code == 200
    assert cfg.json()["name"] == "acme-factory"
    assert (
        "**/Dockerfile*" in cfg.json()["x_eidos"]["protected_paths"]
        or "**/Dockerfile.*" in cfg.json()["x_eidos"]["protected_paths"]
    )
    assert "SUPER-SECRET" not in cfg.text

    # Loopback cannot be bypassed via HTTP API even if caller passes allow_loopback=true
    loopback_mcp = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "loopback-bad",
            "display_name": "Loopback",
            "transport": "streamable_http",
            "url": "http://127.0.0.1:9999/mcp",
            "allow_private_host": True,
            "allow_loopback": True,
            "declared_tools": ["ping"],
        },
    )
    assert loopback_mcp.status_code == 400

    # Valid MCP accepts allowed auth_token_env (never value) and rejects stdio
    stdio_mcp = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={"slug": "bad-stdio", "display_name": "Stdio", "transport": "stdio", "url": "https://x.example/mcp"},
    )
    assert stdio_mcp.status_code == 400
    ok_mcp = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "docs-http",
            "display_name": "Docs MCP",
            "transport": "streamable_http",
            "url": "https://docs.example.com/mcp",
            "auth_header_name": "Authorization",
            "auth_token_env": "MCP_DOCS_KEY",
            "risk_level": "read_only",
            "declared_tools": ["search_docs", "get_page"],
        },
    )
    assert ok_mcp.status_code == 201, ok_mcp.text
    assert ok_mcp.json()["auth_token_env"] == "MCP_DOCS_KEY"


def test_agent_and_mcp_revision_rollback_audit() -> None:
    """Verify INV-DB-REVISION-ROLLBACK-AUDIT: version bump, immutable snapshot, audit_events, and compact pg_notify."""
    store, client, events = _make_store_and_client(env={"FACTORY_MAX_CONCURRENCY_CEILING": "50"})
    assert (
        client.post(
            "/v1/providers",
            headers=_AUTH,
            json={"name": "anthropic", "api_key_env": "ANTHROPIC_API_KEY", "max_concurrent_runs": 20},
        ).status_code
        == 201
    )

    # Create MCP (v1) -> update (v2) -> rollback to v1 (v3)
    mcp_v1 = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "internal-tools",
            "display_name": "Internal Tools",
            "transport": "sse",
            "url": "http://tools.svc.cluster.local:8080/sse",
            "allow_private_host": True,
            "risk_level": "mutating",
            "declared_tools": ["read_issue", "write_comment"],
        },
    )
    assert mcp_v1.status_code == 201, mcp_v1.text
    mcp_id = mcp_v1.json()["id"]
    assert mcp_v1.json()["version"] == 1

    mcp_v2 = client.put(
        f"/v1/mcps/{mcp_id}",
        headers=_AUTH,
        json={"display_name": "Internal Tools v2", "change_summary": "Renamed display name"},
    )
    assert mcp_v2.status_code == 200
    assert mcp_v2.json()["version"] == 2

    mcp_v3 = client.post(f"/v1/mcps/{mcp_id}/rollback", headers=_AUTH, json={"target_version": 1})
    assert mcp_v3.status_code == 200
    assert mcp_v3.json()["version"] == 3
    assert mcp_v3.json()["display_name"] == "Internal Tools"
    revs = client.get(f"/v1/mcps/{mcp_id}/revisions", headers=_AUTH).json()["items"]
    assert [r["version"] for r in revs] == [3, 2, 1]

    # Create reviewer agent with mutating MCP -> warns operator; reject undeclared tool
    bad_tool = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={
            "slug": "strict-reviewer",
            "display_name": "Strict Reviewer",
            "role": "reviewer",
            "harness_name": "opencode",
            "provider_name": "anthropic",
            "model": "claude-sonnet-4-6",
            "max_concurrent_runs": 5,
            "prompt_body": "Review thoroughly.",
            "allowed_tool_kinds": ["read", "search"],
            "mcps": [{"mcp_server_id": mcp_id, "allowed_tools": ["undeclared_tool"]}],
        },
    )
    assert bad_tool.status_code == 400

    ag_v1 = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={
            "slug": "strict-reviewer",
            "display_name": "Strict Reviewer",
            "role": "reviewer",
            "harness_name": "opencode",
            "provider_name": "anthropic",
            "model": "claude-sonnet-4-6",
            "max_concurrent_runs": 5,
            "prompt_body": "PROMPT-V1-UNIQUE-MARKER",
            "allowed_tool_kinds": ["read", "search"],
            "mcps": [{"mcp_server_id": mcp_id, "allowed_tools": ["read_issue"]}],
        },
    )
    assert ag_v1.status_code == 201, ag_v1.text
    agent_id = ag_v1.json()["id"]
    assert ag_v1.json()["has_mutating_warning"] is True
    assert ag_v1.json()["version"] == 1

    # Cannot delete attached MCP
    assert client.delete(f"/v1/mcps/{mcp_id}", headers=_AUTH).status_code == 409

    # Update prompt (v2) then rollback to v1 (v3)
    ag_v2 = client.put(
        f"/v1/agents/{agent_id}",
        headers=_AUTH,
        json={"prompt_body": "PROMPT-V2-CHANGED", "change_summary": "Tweaked prompt"},
    )
    assert ag_v2.status_code == 200 and ag_v2.json()["version"] == 2
    ag_v3 = client.post(f"/v1/agents/{agent_id}/rollback", headers=_AUTH, json={"target_version": 1})
    assert ag_v3.status_code == 200
    assert ag_v3.json()["version"] == 3
    assert ag_v3.json()["prompt_body"] == "PROMPT-V1-UNIQUE-MARKER"

    ag_revs = client.get(f"/v1/agents/{agent_id}/revisions", headers=_AUTH).json()["items"]
    assert [r["version"] for r in ag_revs] == [3, 2, 1]

    # Verify audit events written for create, update, rollback
    audit_types = {ev.event_type for ev in store.audit_events}
    assert {
        "mcp_server_created",
        "mcp_server_updated",
        "mcp_server_rolled_back",
        "agent_profile_created",
        "agent_profile_updated",
        "agent_profile_rolled_back",
    } <= audit_types

    # Verify pg_notify events are compact and never leak prompt body
    agent_events = [ev for ev in events if ev["event"] == "agent_updated"]
    assert len(agent_events) >= 3
    for ev in agent_events:
        assert "PROMPT-V1-UNIQUE-MARKER" not in str(ev)
        assert "PROMPT-V2-CHANGED" not in str(ev)

    # Seed one active runtime lease and confirm /v1/agents/utilization reflects it
    store._runtime_leases["lease-1"] = RuntimeLeaseRecord(
        lease_id="lease-1",
        provider_name="anthropic",
        agent_profile_id=agent_id,
        worker_id="w-1",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    util = client.get("/v1/agents/utilization", headers=_AUTH).json()
    prov = next(p for p in util["providers"] if p["name"] == "anthropic")
    ag = next(a for a in util["agents"] if a["id"] == agent_id)
    assert prov["active_runs"] == 1
    assert ag["active_runs"] == 1


def test_allocations_preview_and_dynamic_intake() -> None:
    """Verify allocation priority/specificity preview and DB-driven intake (including setup_completed=false 503)."""
    store, client, _ = _make_store_and_client()
    # Intake boots cleanly when setup_completed=false and rejects POST /v1/tickets with 503
    submissions: list[TicketSubmission] = []

    class _FakeDispatcher:
        async def submit_ticket(self, submission: TicketSubmission) -> Any:
            submissions.append(submission)

            class _R:
                ticket_id = submission.ticket_id
                workflow_id = f"ticket-{submission.repo_id}-{submission.ticket_id}"
                mode = submission.mode

            return _R()

        async def signal_approval(self, evidence: Any) -> bool:
            return False

        async def handle_pr_closed(self, event: Any) -> list[int]:
            return []

    intake_client = TestClient(
        create_intake_app(dispatcher=_FakeDispatcher(), state_store=store, host_env={"FACTORY_API_TOKEN": _TOKEN})
    )
    hz = intake_client.get("/healthz").json()
    assert hz["setup_completed"] is False
    assert hz["github_enabled"] is False
    assert (
        intake_client.post(
            "/v1/tickets",
            headers=_AUTH,
            json={"repo_id": 1, "ticket_id": 10, "title": "Need setup"},
        ).status_code
        == 503
    )

    # Complete setup + add specialized builder rule for domain=auth
    done = client.post(
        "/v1/setup/complete",
        headers=_AUTH,
        json={
            "repository": {"slug": "acme/auth", "forge": "github"},
            "provider": {"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 10},
            "model": "gpt-5",
        },
    )
    assert done.status_code == 200
    repo_id = done.json()["repository"]["id"]
    spec_builder = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={
            "slug": "auth-builder",
            "display_name": "Auth Builder",
            "role": "builder",
            "harness_name": "opencode",
            "provider_name": "openai",
            "model": "gpt-5-codex",
            "max_concurrent_runs": 3,
            "prompt_body": "Auth security builder.",
            "allowed_tool_kinds": ["read", "edit", "execute"],
        },
    )
    assert spec_builder.status_code == 201
    spec_id = spec_builder.json()["id"]

    # Role mismatch rejected
    assert (
        client.post(
            "/v1/allocations",
            headers=_AUTH,
            json={"stage": "review", "agent_profile_id": spec_id, "priority": 10},
        ).status_code
        == 400
    )
    rule = client.post(
        "/v1/allocations",
        headers=_AUTH,
        json={
            "repo_id": repo_id,
            "mode": "planned",
            "stage": "build",
            "domain_tag": "auth",
            "label_tag": "security",
            "priority": 10,
            "agent_profile_id": spec_id,
        },
    )
    assert rule.status_code == 201
    preview = client.post(
        "/v1/allocations/preview",
        headers=_AUTH,
        json={"repo_id": repo_id, "mode": "planned", "domain_tag": "auth", "labels": ["security"]},
    ).json()
    assert preview["matches"]["build"]["agent"]["slug"] == "auth-builder"

    # Intake now reflects live setup_completed=true and auto-resolves provider/model from matching allocation rule
    hz2 = intake_client.get("/healthz").json()
    assert hz2["setup_completed"] is True
    assert hz2["github_enabled"] is True
    accepted = intake_client.post(
        "/v1/tickets",
        headers=_AUTH,
        json={
            "repo_id": repo_id,
            "ticket_id": 42,
            "title": "Harden OAuth callback",
            "mode": "planned",
            "domain_tag": "auth",
            "labels": ["security"],
            "agent_overrides": {"build": spec_id},
        },
    )
    assert accepted.status_code == 202, accepted.text
    assert submissions[0].provider == "openai"
    assert submissions[0].model == "gpt-5-codex"
    assert submissions[0].agent_overrides == (("build", spec_id),)


def test_crud_settings_repos_providers_harnesses_allocations_and_webhooks() -> None:
    """Cover CRUD lifecycles, error paths, settings/holdout validation, and dynamic intake webhook resolution."""
    import hashlib
    import hmac

    store, client, _ = _make_store_and_client(
        env={
            "FACTORY_API_TOKEN": _TOKEN,
            "FACTORY_MAX_CONCURRENCY_CEILING": "100",
            "GITHUB_WEBHOOK_SECRET": "gh-wh-secret",
        }
    )

    # Unauthorized checks across config endpoints
    for method, path in (
        ("GET", "/v1/setup/status"),
        ("GET", "/v1/settings"),
        ("GET", "/v1/secrets/allowed"),
        ("GET", "/v1/repos"),
        ("GET", "/v1/providers"),
        ("GET", "/v1/harnesses"),
        ("GET", "/v1/mcps"),
        ("GET", "/v1/agents"),
        ("GET", "/v1/agents/utilization"),
        ("GET", "/v1/allocations"),
    ):
        assert client.request(method, path).status_code == 401

    # Settings read/update + holdout clear + invalid inputs
    assert client.get("/v1/settings", headers=_AUTH).status_code == 200
    put_ok = client.put(
        "/v1/settings",
        headers=_AUTH,
        json={
            "factory_name": "ops-factory",
            "base_ref": "origin/main",
            "strict_drift": True,
            "fail_on_warnings": False,
            "spec_approval": {
                "label": "spec:approved",
                "command": "/approve-spec",
                "status_context": "eidos/spec-approved",
                "hash_sections": ["mutations", "expect"],
                "allowed_approvers": ["alice"],
            },
            "merge_policy": {"mode": "human", "wave_batch_size": 10, "require_independent_review": True},
            "protected_paths": ["eidos/policies/**"],
            "allowed_egress_hosts": ["api.openai.com"],
            "temporal_address": "temporal:7233",
            "temporal_namespace": "prod",
            "temporal_task_queue": "eidos-prod",
            "holdout": {"suiteDir": "/opt/holdout", "command": ["pytest"], "timeoutSeconds": 120},
        },
    )
    assert put_ok.status_code == 200, put_ok.text
    assert put_ok.json()["holdout"]["suiteDir"] == "/opt/holdout"
    assert client.put("/v1/settings", headers=_AUTH, json={"holdout": None}).json()["holdout"] is None
    assert client.put("/v1/settings", headers=_AUTH, json={"strict_drift": "yes"}).status_code == 400
    assert client.put("/v1/settings", headers=_AUTH, json={"factory_name": ""}).status_code == 400

    # Repos CRUD (create, list, update, delete, error paths)
    repo_bad = client.post("/v1/repos", headers=_AUTH, json={"slug": "no-slash"})
    assert repo_bad.status_code == 400
    repo_http_bad = client.post(
        "/v1/repos", headers=_AUTH, json={"slug": "acme/web", "forge": "github", "clone_url": "ftp://bad"}
    )
    assert repo_http_bad.status_code == 400
    repo_res = client.post(
        "/v1/repos",
        headers=_AUTH,
        json={
            "slug": "acme/web",
            "forge": "github",
            "default_branch": "main",
            "clone_url": "https://github.com/acme/web.git",
            "token_env": "GITHUB_TOKEN",
            "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
            "api_base_url": "https://api.github.com",
        },
    )
    assert repo_res.status_code == 201, repo_res.text
    rid = repo_res.json()["id"]
    assert len(client.get("/v1/repos", headers=_AUTH).json()["items"]) == 1
    assert (
        client.put(f"/v1/repos/{rid}", headers=_AUTH, json={"enabled": False, "default_branch": "trunk"}).status_code
        == 200
    )
    assert client.put(f"/v1/repos/{rid}", headers=_AUTH, json={"enabled": True}).status_code == 200
    assert client.put("/v1/repos/999", headers=_AUTH, json={"enabled": False}).status_code == 404
    assert client.delete("/v1/repos/999", headers=_AUTH).status_code == 404

    # Providers CRUD
    prov_ok = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 40, "backoff_max_retries": 4},
    )
    assert prov_ok.status_code == 201
    assert (
        client.put(
            "/v1/providers/openai",
            headers=_AUTH,
            json={"max_concurrent_runs": 50, "backoff_max_retries": 2, "enabled": True},
        ).status_code
        == 200
    )
    assert client.get("/v1/providers", headers=_AUTH).json()["items"][0]["max_concurrent_runs"] == 50
    assert client.delete("/v1/providers/missing", headers=_AUTH).status_code == 404
    assert (
        client.post(
            "/v1/providers", headers=_AUTH, json={"name": "bad name", "api_key_env": "OPENAI_API_KEY"}
        ).status_code
        == 400
    )

    # Harnesses list & update
    hs = client.get("/v1/harnesses", headers=_AUTH).json()["items"]
    assert {h["name"] for h in hs} == {"goose", "opencode"}
    assert client.put("/v1/harnesses/unknown", headers=_AUTH, json={"enabled": False}).status_code == 404
    assert (
        client.put(
            "/v1/harnesses/opencode",
            headers=_AUTH,
            json={
                "image": "ghcr.io/mchawa/eidos-factory/worker:0.2",
                "default_timeout_seconds": 900,
                "max_turns_per_stage": 25,
                "enabled": True,
            },
        ).status_code
        == 200
    )
    assert client.put("/v1/harnesses/opencode", headers=_AUTH, json={"enabled": "no"}).status_code == 400

    # MCP CRUD delete & errors
    m_res = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "temp-mcp",
            "display_name": "Temp MCP",
            "transport": "streamable_http",
            "url": "https://temp.example.com/mcp",
            "declared_tools": ["ping"],
        },
    )
    assert m_res.status_code == 201
    mid = m_res.json()["id"]
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "temp-mcp",
                "display_name": "Dup",
                "transport": "streamable_http",
                "url": "https://temp.example.com/mcp",
            },
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/v1/mcps/{mid}",
            headers=_AUTH,
            json={
                "auth_header_name": "X-API-Key",
                "auth_token_env": "TEMP_API_KEY",
                "risk_level": "external",
                "declared_tools": ["ping", "pong"],
                "enabled": False,
            },
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/mcps/{mid}", headers=_AUTH, json={"auth_header_name": None, "auth_token_env": None, "enabled": True}
        ).status_code
        == 200
    )
    assert client.put("/v1/mcps/999", headers=_AUTH, json={"display_name": "X"}).status_code == 404
    assert client.get("/v1/mcps/999/revisions", headers=_AUTH).status_code == 404
    assert client.post("/v1/mcps/999/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 404
    assert client.post(f"/v1/mcps/{mid}/rollback", headers=_AUTH, json={"target_version": 0}).status_code == 400
    assert client.delete(f"/v1/mcps/{mid}", headers=_AUTH).status_code == 200
    assert client.delete(f"/v1/mcps/{mid}", headers=_AUTH).status_code == 404

    # Agent CRUD update/delete & errors
    a_res = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={
            "slug": "temp-builder",
            "display_name": "Temp Builder",
            "role": "builder",
            "harness_name": "goose",
            "provider_name": "openai",
            "model": "gpt-5",
            "max_concurrent_runs": 4,
            "prompt_body": "Build.",
            "allowed_builtins": ["read_file"],
            "allowed_tool_kinds": ["read"],
        },
    )
    assert a_res.status_code == 201
    aid = a_res.json()["id"]
    assert (
        client.put(
            f"/v1/agents/{aid}",
            headers=_AUTH,
            json={
                "display_name": "Temp Builder 2",
                "role": "builder",
                "harness_name": "opencode",
                "provider_name": None,
                "model": None,
                "max_concurrent_runs": 6,
                "allowed_builtins": ["read_file"],
                "allowed_tool_kinds": ["read", "edit"],
                "mcps": [],
                "enabled": False,
            },
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/agents/{aid}", headers=_AUTH, json={"provider_name": "openai", "model": "gpt-5", "enabled": True}
        ).status_code
        == 200
    )
    assert client.put("/v1/agents/999", headers=_AUTH, json={"display_name": "X"}).status_code == 404
    assert client.get("/v1/agents/999/revisions", headers=_AUTH).status_code == 404
    assert client.post("/v1/agents/999/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 404
    assert client.post(f"/v1/agents/{aid}/rollback", headers=_AUTH, json={"target_version": 0}).status_code == 400

    # Allocation CRUD (create, list, filter, update, delete) + protected agent delete
    rule_res = client.post(
        "/v1/allocations",
        headers=_AUTH,
        json={
            "stage": "build",
            "repo_id": rid,
            "mode": "direct",
            "domain_tag": "ui",
            "label_tag": "fast",
            "priority": 50,
            "agent_profile_id": aid,
        },
    )
    assert rule_res.status_code == 201
    rule_id = rule_res.json()["id"]
    assert len(client.get("/v1/allocations?stage=build", headers=_AUTH).json()["items"]) >= 1
    assert client.get("/v1/allocations?stage=bad", headers=_AUTH).status_code == 400
    assert client.delete(f"/v1/agents/{aid}", headers=_AUTH).status_code == 409
    assert (
        client.put(
            f"/v1/allocations/{rule_id}",
            headers=_AUTH,
            json={
                "repo_id": None,
                "mode": None,
                "domain_tag": None,
                "label_tag": None,
                "priority": 75,
                "enabled": False,
            },
        ).status_code
        == 200
    )
    assert client.put("/v1/allocations/999", headers=_AUTH, json={"priority": 10}).status_code == 404
    assert client.delete(f"/v1/allocations/{rule_id}", headers=_AUTH).status_code == 200
    assert client.delete(f"/v1/allocations/{rule_id}", headers=_AUTH).status_code == 404
    assert client.delete(f"/v1/agents/{aid}", headers=_AUTH).status_code == 200
    assert client.delete(f"/v1/agents/{aid}", headers=_AUTH).status_code == 404
    assert client.delete("/v1/providers/openai", headers=_AUTH).status_code == 200
    assert client.delete(f"/v1/repos/{rid}", headers=_AUTH).status_code == 200

    # Dynamic intake GitHub webhook broker resolution (with valid HMAC signature and ignore path)
    asyncio.run(
        store.register_repo(
            "acme/hooks",
            "github",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            token_env="GITHUB_TOKEN",
        )
    )

    class _NoopDispatcher:
        async def submit_ticket(self, submission: TicketSubmission) -> Any:
            raise AssertionError("not called")

        async def signal_approval(self, evidence: Any) -> bool:
            return False

        async def handle_pr_closed(self, event: Any) -> list[int]:
            return []

    intake_client = TestClient(
        create_intake_app(
            dispatcher=_NoopDispatcher(),
            state_store=store,
            host_env={"FACTORY_API_TOKEN": _TOKEN, "GITHUB_WEBHOOK_SECRET": "gh-wh-secret"},
        )
    )
    raw = b'{"action":"opened","issue":{"number":1}}'
    sig = "sha256=" + hmac.new(b"gh-wh-secret", raw, hashlib.sha256).hexdigest()
    bad_wh = intake_client.post(
        "/webhooks/github", content=raw, headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": "sha256=bad"}
    )
    assert bad_wh.status_code == 401
    ok_wh = intake_client.post(
        "/webhooks/github", content=raw, headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": sig}
    )
    assert ok_wh.status_code == 200 and ok_wh.json()["ignored"] is True
    assert intake_client.post("/webhooks/gitlab", content=b"{}").status_code == 404


def test_delta1_security_hardening_and_multi_repo_webhooks() -> None:
    """Cover Blockers #1/#3/#4 and Warnings #5-#11 (collisions, fail-closed providers, rollbacks, clone_url, routing)."""
    import hashlib
    import hmac

    env: dict[str, str] = {
        "FACTORY_MAX_CONCURRENCY_CEILING": "20",
        "GH_SECRET_A": "secret-a",
        "GH_SECRET_B": "secret-b",
    }
    store, client, _ = _make_store_and_client(env=env)

    # Blocker #1: repo secret env cannot collide with DATABASE_URL, FACTORY_API_TOKEN, provider, or MCP secrets
    assert (
        client.post(
            "/v1/providers",
            headers=_AUTH,
            json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 10},
        ).status_code
        == 201
    )
    mcp_res = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "docs",
            "display_name": "Docs",
            "transport": "streamable_http",
            "url": "https://docs.example.com/mcp",
            "auth_token_env": "DOCS_API_KEY",
            "declared_tools": ["search", "fetch"],
        },
    )
    assert mcp_res.status_code == 201
    mcp_id = mcp_res.json()["id"]

    for reserved in ("DATABASE_URL", "FACTORY_API_TOKEN", "OPENAI_API_KEY", "DOCS_API_KEY"):
        res = client.post(
            "/v1/repos",
            headers=_AUTH,
            json={"slug": f"acme/{reserved.lower()}", "forge": "github", "token_env": reserved},
        )
        assert res.status_code == 400, f"Expected 400 for colliding repo token_env={reserved}, got {res.status_code}"

    # Warning #5: clone_url bypasses (userinfo, prefix-spoof, backslash) rejected
    for bad_clone in (
        "http://localhost@169.254.169.254/repo.git",
        "http://localhost.evil.com/repo.git",
        "https://user:pass@github.com/acme/web.git",
        "https://github.com/acme\\web.git",
        "http://example.com/repo.git",
    ):
        assert (
            client.post(
                "/v1/repos",
                headers=_AUTH,
                json={"slug": "acme/badclone", "forge": "github", "clone_url": bad_clone},
            ).status_code
            == 400
        ), bad_clone

    # Warning #6: POST duplicate 409 & PUT clears nullable fields explicitly
    r1 = client.post(
        "/v1/repos",
        headers=_AUTH,
        json={
            "slug": "acme/one",
            "forge": "github",
            "clone_url": "https://github.com/acme/one.git",
            "token_env": "GITHUB_TOKEN",
            "webhook_secret_env": "GH_SECRET_A",
            "api_base_url": "https://api.github.com",
        },
    )
    assert r1.status_code == 201
    rid1 = r1.json()["id"]
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/one", "forge": "github"}).status_code == 409
    cleared = client.put(
        f"/v1/repos/{rid1}",
        headers=_AUTH,
        json={"clone_url": None, "token_env": "", "api_base_url": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["clone_url"] is None
    assert cleared.json()["token_env"] is None
    assert cleared.json()["api_base_url"] is None
    assert cleared.json()["webhook_secret_env"] == "GH_SECRET_A"

    # Warning #7: setup/complete rejects disabled-only repo, missing model, cross-collision, and already-completed 409
    assert (
        client.post(
            "/v1/setup/complete",
            headers=_AUTH,
            json={
                "repository": {"slug": "acme/dis", "forge": "github", "enabled": False, "token_env": "SHARED_KEY"},
                "provider": {"name": "p2", "api_key_env": "SHARED_KEY"},
                "model": "m1",
            },
        ).status_code
        == 400
    )
    assert client.put(f"/v1/repos/{rid1}", headers=_AUTH, json={"enabled": False}).status_code == 200
    assert client.post("/v1/setup/complete", headers=_AUTH, json={"model": "gpt-5"}).status_code == 400
    assert client.put(f"/v1/repos/{rid1}", headers=_AUTH, json={"enabled": True}).status_code == 200
    assert client.post("/v1/setup/complete", headers=_AUTH, json={}).status_code == 400  # starter agents missing model
    assert client.post("/v1/setup/complete", headers=_AUTH, json={"model": "gpt-5"}).status_code == 200
    assert client.post("/v1/setup/complete", headers=_AUTH, json={"model": "gpt-5"}).status_code == 409

    # Warning #8: BIGINT overflow path param returns 400 instead of 500
    huge = (1 << 63) + 5
    for method, path in (
        ("PUT", f"/v1/repos/{huge}"),
        ("DELETE", f"/v1/repos/{huge}"),
        ("PUT", f"/v1/mcps/{huge}"),
        ("DELETE", f"/v1/mcps/{huge}"),
        ("GET", f"/v1/mcps/{huge}/revisions"),
        ("POST", f"/v1/mcps/{huge}/rollback"),
        ("PUT", f"/v1/agents/{huge}"),
        ("DELETE", f"/v1/agents/{huge}"),
        ("GET", f"/v1/agents/{huge}/revisions"),
        ("POST", f"/v1/agents/{huge}/rollback"),
        ("PUT", f"/v1/allocations/{huge}"),
        ("DELETE", f"/v1/allocations/{huge}"),
    ):
        assert client.request(method, path, headers=_AUTH, json={}).status_code == 400, f"{method} {path}"

    # Blocker #4: shrinking MCP declared_tools blocked (409) when an agent grants the removed tool
    ag = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={
            "slug": "mcp-user",
            "display_name": "MCP User",
            "role": "researcher",
            "harness_name": "goose",
            "provider_name": "openai",
            "model": "gpt-5",
            "max_concurrent_runs": 10,
            "prompt_body": "Search docs.",
            "mcps": [{"mcp_server_id": mcp_id, "allowed_tools": ["search", "fetch"]}],
        },
    )
    assert ag.status_code == 201
    aid = ag.json()["id"]
    shrink = client.put(f"/v1/mcps/{mcp_id}", headers=_AUTH, json={"declared_tools": ["search"]})
    assert shrink.status_code == 409

    # Update MCP v2 then attempt rollback to v1 under tightened FACTORY_ALLOWED_SECRET_ENVS (rejects revoked env)
    assert client.put(f"/v1/mcps/{mcp_id}", headers=_AUTH, json={"auth_token_env": None}).status_code == 200
    env["FACTORY_ALLOWED_SECRET_ENVS"] = "OTHER_ALLOWED_KEY"
    assert client.post(f"/v1/mcps/{mcp_id}/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 400

    # Rollback agent to v1 under lowered FACTORY_MAX_CONCURRENCY_CEILING (rejects 10 > 5)
    assert client.put(f"/v1/agents/{aid}", headers=_AUTH, json={"max_concurrent_runs": 3}).status_code == 200
    env["FACTORY_MAX_CONCURRENCY_CEILING"] = "5"
    assert client.post(f"/v1/agents/{aid}/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 400

    # Warning #10: malformed FACTORY_ALLOWED_SECRET_ENVS / FACTORY_MAX_CONCURRENCY_CEILING returns 500
    env["FACTORY_MAX_CONCURRENCY_CEILING"] = "not-a-number"
    assert client.get("/v1/secrets/allowed", headers=_AUTH).status_code == 500
    assert client.get("/v1/setup/status", headers=_AUTH).status_code == 500
    assert client.get("/v1/agents/utilization", headers=_AUTH).status_code == 500
    env["FACTORY_MAX_CONCURRENCY_CEILING"] = "20"
    env.pop("FACTORY_ALLOWED_SECRET_ENVS", None)

    # Blocker #4: agent rollback rejected (409) when referenced MCP no longer declares granted tool
    assert client.put(f"/v1/agents/{aid}", headers=_AUTH, json={"mcps": []}).status_code == 200
    assert client.put(f"/v1/mcps/{mcp_id}", headers=_AUTH, json={"declared_tools": ["search"]}).status_code == 200
    assert client.post(f"/v1/agents/{aid}/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 409

    # Warning #2: changing/rolling back agent role conflicts (409) with existing allocation rules
    rb = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={"slug": "role-shift", "display_name": "Role Shift", "role": "builder", "max_concurrent_runs": 2},
    )
    assert rb.status_code == 201
    rb_id = rb.json()["id"]
    assert client.put(f"/v1/agents/{rb_id}", headers=_AUTH, json={"role": "reviewer"}).status_code == 200
    assert (
        client.post("/v1/allocations", headers=_AUTH, json={"stage": "review", "agent_profile_id": rb_id}).status_code
        == 201
    )
    assert client.put(f"/v1/agents/{rb_id}", headers=_AUTH, json={"role": "builder"}).status_code == 409
    assert client.post(f"/v1/agents/{rb_id}/rollback", headers=_AUTH, json={"target_version": 1}).status_code == 409

    # Blocker #3: disabling all providers MUST fail closed in both console-api and intake
    assert client.put("/v1/providers/openai", headers=_AUTH, json={"enabled": False}).status_code == 200
    assert (
        client.post(
            "/v1/tickets",
            headers=_AUTH,
            json={"repo_id": rid1, "title": "Should fail closed", "provider": "openai", "model": "gpt-5"},
        ).status_code
        == 400
    )

    class _NoopDispatcher:
        async def submit_ticket(self, submission: TicketSubmission) -> Any:
            raise AssertionError("must not dispatch when all providers disabled")

        async def signal_approval(self, evidence: Any) -> bool:
            return False

        async def handle_pr_closed(self, event: Any) -> list[int]:
            return []

    r2 = client.post(
        "/v1/repos",
        headers=_AUTH,
        json={"slug": "acme/two", "forge": "github", "webhook_secret_env": "GH_SECRET_B"},
    )
    assert r2.status_code == 201
    intake_client = TestClient(
        create_intake_app(
            dispatcher=_NoopDispatcher(),
            state_store=store,
            host_env={"FACTORY_API_TOKEN": _TOKEN, "GH_SECRET_A": "secret-a", "GH_SECRET_B": "secret-b"},
        )
    )
    assert (
        intake_client.post(
            "/v1/tickets",
            headers=_AUTH,
            json={"repo_id": rid1, "ticket_id": 99, "title": "Closed", "provider": "openai", "model": "gpt-5"},
        ).status_code
        == 400
    )

    # Warning #11: multi-repo webhook routing verifies against the matching repo's secret and rejects unknown repos
    body_b = b'{"action":"opened","repository":{"full_name":"acme/two"},"issue":{"number":1}}'
    sig_a = "sha256=" + hmac.new(b"secret-a", body_b, hashlib.sha256).hexdigest()
    sig_b = "sha256=" + hmac.new(b"secret-b", body_b, hashlib.sha256).hexdigest()
    assert (
        intake_client.post(
            "/webhooks/github",
            content=body_b,
            headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": sig_a},
        ).status_code
        == 401
    )
    ok_b = intake_client.post(
        "/webhooks/github",
        content=body_b,
        headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": sig_b},
    )
    assert ok_b.status_code == 200 and ok_b.json()["ignored"] is True
    body_unknown = b'{"action":"opened","repository":{"full_name":"acme/nope"}}'
    assert (
        intake_client.post(
            "/webhooks/github",
            content=body_unknown,
            headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": sig_b},
        ).status_code
        == 404
    )
    # Missing repository slug with 2 enabled GitHub repos returns 404 instead of guessing repo 1
    assert (
        intake_client.post(
            "/webhooks/github",
            content=b'{"action":"ping"}',
            headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sig_a},
        ).status_code
        == 404
    )

    # Extra coverage for dynamic StoreApprovalResolver & handle_pr_closed multi-repo routing via repo_slug
    from factory_core.forge_broker import ApprovalEvidence, PRClosedEvent
    from intake.services.dispatcher import StoreApprovalResolver, TemporalTicketDispatcher

    r1_id = rid1
    r2_id = r2.json()["id"]
    asyncio.run(
        store.upsert_ticket(201, repo_id=r1_id, title="T1", body="", mode="planned", state="awaiting_spec_approval")
    )
    asyncio.run(
        store.record_draft_pr(
            201, pr_number=55, branch_name="b1", draft_head_sha="a" * 40, approved_contract_hash="b" * 64
        )
    )
    asyncio.run(
        store.upsert_ticket(202, repo_id=r2_id, title="T2", body="", mode="planned", state="awaiting_spec_approval")
    )
    asyncio.run(
        store.record_draft_pr(
            202, pr_number=55, branch_name="b2", draft_head_sha="c" * 40, approved_contract_hash="d" * 64
        )
    )
    resolver = StoreApprovalResolver(store, repo_ids_by_forge={})
    # Ambiguous without repo_slug when 2 GitHub repos are enabled -> None
    assert (
        asyncio.run(resolver.resolve(ApprovalEvidence(forge="github", pr_number=55, approver="alice", trigger="label")))
        is None
    )
    # Routed cleanly to repo 2 via repo_slug
    assert asyncio.run(
        resolver.resolve(
            ApprovalEvidence(
                forge="github", pr_number=55, approver="alice", trigger="label", repo_slug="acme/two", head_sha="c" * 40
            )
        )
    ) == (f"ticket-{r2_id}-202", "d" * 64)
    # Unknown repo_slug -> None
    assert (
        asyncio.run(
            resolver.resolve(
                ApprovalEvidence(
                    forge="github", pr_number=55, approver="alice", trigger="label", repo_slug="acme/ghost"
                )
            )
        )
        is None
    )

    disp = TemporalTicketDispatcher(client=None, state_store=store, repo_ids_by_forge={})
    assert asyncio.run(disp.handle_pr_closed(PRClosedEvent(forge="github", pr_number=55, merged=True))) == []
    assert asyncio.run(
        disp.handle_pr_closed(PRClosedEvent(forge="github", pr_number=55, merged=True, repo_slug="acme/two"))
    ) == [202]
    assert (
        asyncio.run(
            disp.handle_pr_closed(PRClosedEvent(forge="github", pr_number=55, merged=True, repo_slug="acme/ghost"))
        )
        == []
    )


def test_config_routes_validation_edge_cases() -> None:
    """Exercise config_routes error branches for strict typing, env misconfig, repo owner/name, and MCP/agent/rule validation."""
    env: dict[str, str] = {"FACTORY_API_TOKEN": _TOKEN, "FACTORY_MAX_CONCURRENCY_CEILING": "20"}
    _, client, _ = _make_store_and_client(env=env)

    # Repo owner/name form + validation errors
    assert (
        client.post("/v1/repos", headers=_AUTH, json={"owner": "acme", "name": "api", "forge": "gitlab"}).status_code
        == 201
    )
    assert client.post("/v1/repos", headers=_AUTH, json={"owner": 123, "name": "api"}).status_code == 400
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "forge": "svn"}).status_code == 400
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "token_env": 123}).status_code == 400
    assert (
        client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "webhook_secret_env": 123}).status_code == 400
    )
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "api_base_url": 123}).status_code == 400
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "default_branch": ""}).status_code == 400
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "enabled": "yes"}).status_code == 400
    assert client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "clone_url": 123}).status_code == 400
    assert (
        client.post("/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "clone_url": "https://"}).status_code == 400
    )
    assert (
        client.post(
            "/v1/repos", headers=_AUTH, json={"slug": "acme/bad", "clone_url": "https://a.com:99999/r"}
        ).status_code
        == 400
    )

    # Provider validation errors + non-string coercion rejection
    assert (
        client.post("/v1/providers", headers=_AUTH, json={"name": 123, "api_key_env": "OPENAI_API_KEY"}).status_code
        == 400
    )
    assert client.post("/v1/providers", headers=_AUTH, json={"name": "openai", "api_key_env": 123}).status_code == 400
    assert (
        client.post(
            "/v1/providers",
            headers=_AUTH,
            json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "backoff_max_retries": 99},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/providers", headers=_AUTH, json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "enabled": "true"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/providers",
            headers=_AUTH,
            json={"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 5},
        ).status_code
        == 201
    )

    # MCP validation errors (bad slug, header, risk, declared_tools, enabled, non-string fields)
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={"slug": "BAD SLUG", "display_name": "X", "transport": "sse", "url": "https://x.com/m"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "bad-hdr",
                "display_name": "X",
                "transport": "sse",
                "url": "https://x.com/m",
                "auth_header_name": "Bad Header!",
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "bad-risk",
                "display_name": "X",
                "transport": "sse",
                "url": "https://x.com/m",
                "risk_level": "extreme",
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "bad-en",
                "display_name": "X",
                "transport": "sse",
                "url": "https://x.com/m",
                "enabled": "yes",
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "bad-tools",
                "display_name": "X",
                "transport": "sse",
                "url": "https://x.com/m",
                "declared_tools": ["bad tool!"],
            },
        ).status_code
        == 400
    )
    m = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "ok-m",
            "display_name": "OK",
            "transport": "sse",
            "url": "https://x.com/m",
            "declared_tools": ["t1"],
        },
    ).json()
    mid = m["id"]
    assert client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"transport": "stdio"}).status_code == 400
    assert client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"allow_private_host": "no"}).status_code == 400
    assert client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"auth_header_name": "bad header"}).status_code == 400
    assert client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"risk_level": "nope"}).status_code == 400
    assert client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"enabled": "no"}).status_code == 400
    assert client.post(f"/v1/mcps/{mid}/rollback", headers=_AUTH, json={"target_version": 99}).status_code == 404

    # Agent validation errors (slug, role, harness, mcps, enabled, prompt_body)
    assert (
        client.post(
            "/v1/agents", headers=_AUTH, json={"slug": "BAD SLUG", "display_name": "X", "role": "builder"}
        ).status_code
        == 400
    )
    assert (
        client.post("/v1/agents", headers=_AUTH, json={"slug": "a1", "display_name": "X", "role": "wizard"}).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/agents",
            headers=_AUTH,
            json={"slug": "a1", "display_name": "X", "role": "builder", "harness_name": "bash"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/agents",
            headers=_AUTH,
            json={"slug": "a1", "display_name": "X", "role": "builder", "mcps": "not-list"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/agents",
            headers=_AUTH,
            json={"slug": "a1", "display_name": "X", "role": "builder", "mcps": [{"mcp_server_id": 999}]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/agents",
            headers=_AUTH,
            json={"slug": "a1", "display_name": "X", "role": "builder", "enabled": "yes"},
        ).status_code
        == 400
    )
    ag = client.post(
        "/v1/agents",
        headers=_AUTH,
        json={"slug": "ok-a", "display_name": "OK", "role": "builder", "provider_name": "openai", "model": "gpt-5"},
    ).json()
    aid = ag["id"]
    assert client.put(f"/v1/agents/{aid}", headers=_AUTH, json={"role": "invalid"}).status_code == 400
    assert client.put(f"/v1/agents/{aid}", headers=_AUTH, json={"harness_name": "invalid"}).status_code == 400
    assert client.put(f"/v1/agents/{aid}", headers=_AUTH, json={"enabled": "no"}).status_code == 400
    assert client.post(f"/v1/agents/{aid}/rollback", headers=_AUTH, json={"target_version": 99}).status_code == 404

    # Allocation validation errors + preview bad inputs
    assert client.post("/v1/allocations/preview", headers=_AUTH, json={"repo_id": 0}).status_code == 400
    assert client.post("/v1/allocations/preview", headers=_AUTH, json={"mode": "bogus"}).status_code == 400
    assert client.post("/v1/allocations/preview", headers=_AUTH, json={"labels": "not-a-list"}).status_code == 400
    assert (
        client.post("/v1/allocations", headers=_AUTH, json={"stage": "bad", "agent_profile_id": aid}).status_code == 400
    )
    assert (
        client.post(
            "/v1/allocations", headers=_AUTH, json={"stage": "build", "repo_id": 0, "agent_profile_id": aid}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/allocations", headers=_AUTH, json={"stage": "build", "mode": "bad", "agent_profile_id": aid}
        ).status_code
        == 400
    )
    assert (
        client.post("/v1/allocations", headers=_AUTH, json={"stage": "build", "agent_profile_id": 9999}).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/allocations", headers=_AUTH, json={"stage": "build", "agent_profile_id": aid, "priority": True}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/allocations", headers=_AUTH, json={"stage": "build", "agent_profile_id": aid, "enabled": "yes"}
        ).status_code
        == 400
    )
    rule = client.post("/v1/allocations", headers=_AUTH, json={"stage": "build", "agent_profile_id": aid}).json()
    rid = rule["id"]
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"stage": "bad"}).status_code == 400
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"agent_profile_id": 9999}).status_code == 400
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"repo_id": 0}).status_code == 400
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"mode": "bad"}).status_code == 400
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"priority": "hi"}).status_code == 400
    assert client.put(f"/v1/allocations/{rid}", headers=_AUTH, json={"enabled": "no"}).status_code == 400
    assert (
        client.put(
            f"/v1/allocations/{rid}",
            headers=_AUTH,
            json={"repo_id": 1, "mode": "planned", "domain_tag": "auth", "label_tag": "sec", "enabled": True},
        ).status_code
        == 200
    )

    # Misconfigured FACTORY_ALLOWED_SECRET_ENVS returns 500 across mutation routes
    env["FACTORY_ALLOWED_SECRET_ENVS"] = "not-valid-lowercase"
    assert (
        client.post(
            "/v1/repos", headers=_AUTH, json={"slug": "acme/e", "forge": "github", "token_env": "GITHUB_TOKEN"}
        ).status_code
        == 500
    )
    assert (
        client.post("/v1/providers", headers=_AUTH, json={"name": "p500", "api_key_env": "OPENAI_API_KEY"}).status_code
        == 500
    )
    assert (
        client.post(
            "/v1/mcps",
            headers=_AUTH,
            json={
                "slug": "m500",
                "display_name": "X",
                "transport": "sse",
                "url": "https://x.com/m",
                "auth_token_env": "X_KEY",
            },
        ).status_code
        == 500
    )
    env["FACTORY_MAX_CONCURRENCY_CEILING"] = "not-an-int"
    assert (
        client.post(
            "/v1/agents", headers=_AUTH, json={"slug": "a500", "display_name": "X", "role": "builder"}
        ).status_code
        == 500
    )
    env["FACTORY_MAX_CONCURRENCY_CEILING"] = "20"
    env.pop("FACTORY_ALLOWED_SECRET_ENVS", None)


def test_intake_validation_and_gitlab_dynamic_webhook() -> None:
    """Cover intake POST /v1/tickets validation errors, dynamic GitLab webhook routing, and console-api allocation resolution."""
    store, client, _ = _make_store_and_client(
        env={
            "FACTORY_API_TOKEN": _TOKEN,
            "GITLAB_WEBHOOK_TOKEN": "gl-wh-secret",
            "OPENAI_API_KEY": "sk-dummy",
        }
    )

    class _RecordingDispatcher:
        def __init__(self) -> None:
            self.items: list[TicketSubmission] = []

        async def submit_ticket(self, submission: TicketSubmission) -> Any:
            self.items.append(submission)

            class _R:
                ticket_id = submission.ticket_id
                workflow_id = f"ticket-{submission.repo_id}-{submission.ticket_id}"
                mode = submission.mode

            return _R()

        async def signal_approval(self, evidence: Any) -> bool:
            return False

        async def handle_pr_closed(self, event: Any) -> list[int]:
            return []

    done = client.post(
        "/v1/setup/complete",
        headers=_AUTH,
        json={
            "repository": {
                "slug": "acme/gl-app",
                "forge": "gitlab",
                "token_env": "GITLAB_TOKEN",
                "webhook_secret_env": "GITLAB_WEBHOOK_TOKEN",
            },
            "provider": {"name": "openai", "api_key_env": "OPENAI_API_KEY", "max_concurrent_runs": 10},
            "model": "gpt-5",
            "spec_approval": {
                "label": "spec:approved",
                "command": "/approve-spec",
                "status_context": "eidos/spec-approved",
                "hash_sections": ["mutations", "expect"],
                "allowed_approvers": ["alice"],
            },
        },
    )
    assert done.status_code == 200
    assert (
        client.put(
            "/v1/settings",
            headers=_AUTH,
            json={
                "spec_approval": {
                    "label": "spec:approved",
                    "command": "/approve-spec",
                    "status_context": "eidos/spec-approved",
                    "hash_sections": ["mutations", "expect"],
                    "allowed_approvers": ["alice"],
                }
            },
        ).status_code
        == 200
    )
    rid = done.json()["repository"]["id"]

    # Console-API POST /v1/tickets resolves provider/model automatically from starter builder allocation rule
    c_ticket = client.post(
        "/v1/tickets",
        headers=_AUTH,
        json={"repo_id": rid, "title": "Auto-resolved ticket", "mode": "planned", "domain_tag": "core"},
    )
    assert c_ticket.status_code == 202, c_ticket.text

    # Intake validation edge cases
    disp = _RecordingDispatcher()
    intake_client = TestClient(
        create_intake_app(
            dispatcher=disp,
            state_store=store,
            host_env={"FACTORY_API_TOKEN": _TOKEN, "GITLAB_WEBHOOK_TOKEN": "gl-wh-secret"},
        )
    )
    assert intake_client.post("/v1/tickets", json={}).status_code == 401
    assert intake_client.post("/v1/tickets", headers=_AUTH, content=b"not-json").status_code == 400
    assert intake_client.post("/v1/tickets", headers=_AUTH, content=b"[]").status_code == 400
    for bad_payload in (
        {"repo_id": 0, "ticket_id": 1, "title": "x"},
        {"repo_id": rid, "ticket_id": 1, "title": ""},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "mode": "bad"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "priority": True},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "file_paths": "bad"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "file_paths": ["../escape"]},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "domain_tag": 123},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "labels": "bad"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "agent_overrides": "bad"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "agent_overrides": {"invalid": 1}},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "agent_overrides": {"build": 0}},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "provider": "bad name", "model": "m"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "provider": "unknown", "model": "m"},
        {"repo_id": rid, "ticket_id": 1, "title": "ok", "provider": "openai", "model": "x" * 201},
    ):
        assert intake_client.post("/v1/tickets", headers=_AUTH, json=bad_payload).status_code == 400, bad_payload
    assert (
        client.post(
            "/v1/tickets", headers=_AUTH, json={"repo_id": rid, "title": "x", "provider": "openai", "model": "x" * 201}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=_AUTH, json={"repo_id": rid, "title": "x", "provider": "bad name", "model": "m"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=_AUTH, json={"repo_id": rid, "title": "x", "provider": "unknown", "model": "m"}
        ).status_code
        == 400
    )
    assert (
        client.post("/v1/tickets", headers=_AUTH, json={"repo_id": rid, "title": "x", "mode": "bad"}).status_code == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=_AUTH, json={"repo_id": rid, "title": "x", "file_paths": ["../escape"]}
        ).status_code
        == 400
    )

    # Dynamic GitLab webhook (auth fail + valid ignore)
    gl_body = b'{"object_kind":"issue","project":{"path_with_namespace":"acme/gl-app"}}'
    assert (
        intake_client.post(
            "/webhooks/gitlab",
            content=gl_body,
            headers={"X-Gitlab-Token": "wrong", "X-Gitlab-Event": "Issue Hook"},
        ).status_code
        == 401
    )
    ok_gl = intake_client.post(
        "/webhooks/gitlab",
        content=gl_body,
        headers={"X-Gitlab-Token": "gl-wh-secret", "X-Gitlab-Event": "Issue Hook"},
    )
    assert ok_gl.status_code == 200 and ok_gl.json()["ignored"] is True
    assert (
        intake_client.post("/webhooks/github", content=b'{"repository":{"full_name":"acme/gl-app"}}').status_code == 404
    )


def test_mcp_provider_secret_alias_and_rollback_blocked() -> None:
    """Reject MCP/provider env reuse (including GEMINI_API_KEY <-> GOOGLE_API_KEY) across create, update, and rollback."""
    _store, client, _events = _make_store_and_client(
        env={
            "GEMINI_API_KEY": "gem",
            "GOOGLE_API_KEY": "goog",
            "DOCS_API_KEY": "docs",
            "ALT_API_KEY": "alt",
        }
    )
    # Create MCP with ALT_API_KEY first, then ensure reverse-order provider creation rejects ALT_API_KEY
    m_alt = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "alt-docs",
            "display_name": "Alt Docs",
            "transport": "streamable_http",
            "url": "https://alt.example.com/mcp",
            "auth_header_name": "Authorization",
            "auth_token_env": "ALT_API_KEY",
            "declared_tools": ["search"],
        },
    )
    assert m_alt.status_code == 201
    rev_prov = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "custom-alt", "api_key_env": "ALT_API_KEY", "max_concurrent_runs": 2},
    )
    assert rev_prov.status_code == 400

    # Create MCP with GOOGLE_API_KEY before google provider exists, rotate MCP to DOCS_API_KEY, add google provider with GEMINI_API_KEY, then rollback MUST fail!
    m_goog = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "goog-docs",
            "display_name": "Goog Docs",
            "transport": "streamable_http",
            "url": "https://g.example.com/mcp",
            "auth_header_name": "Authorization",
            "auth_token_env": "GOOGLE_API_KEY",
            "declared_tools": ["search"],
        },
    )
    assert m_goog.status_code == 201
    mid = m_goog.json()["id"]
    upd = client.put(
        f"/v1/mcps/{mid}",
        headers=_AUTH,
        json={"auth_token_env": "DOCS_API_KEY", "change_summary": "rotate"},
    )
    assert upd.status_code == 200
    g_prov = client.post(
        "/v1/providers",
        headers=_AUTH,
        json={"name": "google", "api_key_env": "GEMINI_API_KEY", "max_concurrent_runs": 2},
    )
    assert g_prov.status_code == 201
    rb = client.post(f"/v1/mcps/{mid}/rollback", headers=_AUTH, json={"version": 1})
    assert rb.status_code == 400
    # Direct MCP creation/update using GEMINI_API_KEY or alias GOOGLE_API_KEY is blocked
    m_dup = client.post(
        "/v1/mcps",
        headers=_AUTH,
        json={
            "slug": "gem-leak",
            "display_name": "Gem Leak",
            "transport": "streamable_http",
            "url": "https://leak.example.com/mcp",
            "auth_header_name": "Authorization",
            "auth_token_env": "GOOGLE_API_KEY",
            "declared_tools": ["search"],
        },
    )
    assert m_dup.status_code == 400
    upd_bad = client.put(f"/v1/mcps/{mid}", headers=_AUTH, json={"auth_token_env": "GEMINI_API_KEY"})
    assert upd_bad.status_code == 400
