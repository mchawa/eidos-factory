"""Bearer-authenticated PostgreSQL configuration, Setup Wizard, agent, MCP, and allocation routes."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from console_api.api.serializers import (
    _MAX_BIGINT,
    _check_bearer_auth,
    _extract_actor,
    _is_positive_int,
    _normalize_remote_index_config,
    _orjson_response,
    _read_bounded_json,
    _serialize_repo,
)
from console_api.services.clients import IndexAdminClient, IndexServiceError
from factory_core.config.schema import (
    HoldoutSuiteConfig,
    MergePolicyConfig,
    RepositoryRef,
    RunnerLimitsConfig,
    SpecApprovalConfig,
    TemporalConfig,
    parse_allowed_secret_envs,
    parse_concurrency_ceiling,
    validate_concurrency_limit,
    validate_secret_env_name,
)
from factory_core.contracts.index import validate_index_service_url
from factory_core.contracts.mcp import (
    VALID_MCP_RISK_LEVELS,
    VALID_MCP_TRANSPORTS,
    McpRiskLevel,
    McpTransport,
    validate_clone_url,
    validate_mcp_url,
)
from factory_core.db.repository import (
    STAGE_TO_AGENT_ROLE,
    VALID_AGENT_ROLES,
    VALID_ALLOCATION_STAGES,
    VALID_HARNESS_NAMES,
    AgentMcpBinding,
    AgentProfileRecord,
    AgentRole,
    AllocationRuleRecord,
    AllocationStage,
    DeploymentMode,
    FactorySettingsRecord,
    FactoryStateStore,
    ForgeKind,
    HarnessConfigRecord,
    HarnessName,
    McpServerRecord,
    ProviderConfigRecord,
    RepoRecord,
    RevisionRecord,
    TicketMode,
    match_allocation_rule,
)

_SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_PROVIDER_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_TOOL_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9-]{1,64}\Z")
_READ_ONLY_ROLES: frozenset[str] = frozenset({"triage", "researcher", "reviewer"})
_MUTATING_TOOL_KINDS: frozenset[str] = frozenset({"edit", "delete", "move", "execute"})
_VALID_MODES: frozenset[str] = frozenset({"direct", "planned", "exploration"})
_VALID_DEPLOYMENT_MODES: frozenset[str] = frozenset({"full", "index_only"})
_VALID_FORGES: frozenset[str] = frozenset({"github", "gitlab", "bare_git"})
_MAX_PROMPT_BYTES = 64 * 1024
_MAX_STRING_LIST = 200
_MIN_INT32 = -(1 << 31)
_MAX_INT32 = (1 << 31) - 1


class _EnvConfigError(RuntimeError):
    """Raised when server-side env configuration (allowlist or ceiling) is malformed."""


def _parse_id_path(request: Request, name: str) -> int:
    raw = request.path_params.get(name)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw > _MAX_BIGINT:
        raise ValueError(f"Invalid {name}.")
    return raw


def _require_str(
    payload: Mapping[str, Any], field: str, *, max_len: int | None = None, allow_empty: bool = False
) -> str:
    raw = payload.get(field)
    if not isinstance(raw, str):
        raise ValueError(f"'{field}' must be a string.")
    cleaned = raw.strip()
    if not allow_empty and not cleaned:
        raise ValueError(f"'{field}' must be a non-empty string.")
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"'{field}' must be <={max_len} chars.")
    return cleaned


def _optional_str(payload: Mapping[str, Any], field: str, *, max_len: int | None = None) -> str | None:
    raw = payload.get(field)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"'{field}' must be a string or null.")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"'{field}' must be <={max_len} chars.")
    return cleaned


def _validate_clone_url(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    return validate_clone_url(cleaned, allow_private_host=False, allow_loopback=True)


def _validate_public_index_url(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("'public_url' must be a string or null.")
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    if len(cleaned) > 500:
        raise ValueError("'public_url' must be a valid HTTP(S) URL (<=500 chars).")
    try:
        return validate_index_service_url(cleaned)
    except ValueError as exc:
        raise ValueError(f"'public_url' is invalid: {exc}") from exc


def _parse_remote_index_config(
    raw: Any,
    *,
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("'remote_index_config' must be a JSON object.")
    merged = _normalize_remote_index_config(existing)
    if "enable_embeddings" in raw:
        if not isinstance(raw["enable_embeddings"], bool):
            raise ValueError("'enable_embeddings' must be a boolean.")
        merged["enable_embeddings"] = raw["enable_embeddings"]
    if "history_depth" in raw and raw["history_depth"] is not None:
        hd = raw["history_depth"]
        if isinstance(hd, bool) or not isinstance(hd, int) or not (1 <= hd <= 100_000):
            raise ValueError("'history_depth' must be an integer between 1 and 100000.")
        merged["history_depth"] = hd
    if "max_snapshots" in raw and raw["max_snapshots"] is not None:
        ms = raw["max_snapshots"]
        if isinstance(ms, bool) or not isinstance(ms, int) or not (1 <= ms <= 100):
            raise ValueError("'max_snapshots' must be an integer between 1 and 100.")
        merged["max_snapshots"] = ms
    if "poll_interval_seconds" in raw and raw["poll_interval_seconds"] is not None:
        pi = raw["poll_interval_seconds"]
        if isinstance(pi, bool) or not isinstance(pi, int) or not (0 <= pi <= 86_400):
            raise ValueError("'poll_interval_seconds' must be an integer between 0 and 86400.")
        merged["poll_interval_seconds"] = pi
    if "public_url" in raw:
        merged["public_url"] = _validate_public_index_url(raw["public_url"])
    return merged


def _build_sanitized_index_admin_payload(
    settings: FactorySettingsRecord | None,
    repos: Sequence[RepoRecord],
) -> dict[str, Any]:
    """Build a secret-free PUT /v1/admin/config payload for DB-free CNT-FACTORY-INDEX-SERVICE."""
    cfg = _normalize_remote_index_config(settings.remote_index_config if settings is not None else None)
    return {
        "enable_embeddings": cfg["enable_embeddings"],
        "history_depth": cfg["history_depth"],
        "max_snapshots": cfg["max_snapshots"],
        "poll_interval_seconds": cfg["poll_interval_seconds"],
        "repos": [
            {
                "repo_id": repo.id,
                "slug": repo.slug,
                "forge": repo.forge,
                "default_branch": repo.default_branch,
                "clone_url": repo.clone_url,
                "token_env": repo.token_env,
                "webhook_secret_env": repo.webhook_secret_env,
                "api_base_url": repo.api_base_url,
                "enabled": repo.enabled,
                "index_enabled": repo.index_enabled,
                "history_depth": repo.index_history_depth,
                "max_snapshots": repo.index_max_snapshots,
            }
            for repo in sorted(repos, key=lambda r: r.id)
        ],
    }


def _serialize_settings(s: FactorySettingsRecord) -> dict[str, Any]:
    return {
        "factory_name": s.factory_name,
        "setup_completed": s.setup_completed,
        "deployment_mode": s.deployment_mode,
        "remote_index_config": _normalize_remote_index_config(s.remote_index_config),
        "base_ref": s.base_ref,
        "strict_drift": s.strict_drift,
        "fail_on_warnings": s.fail_on_warnings,
        "spec_approval": dict(s.spec_approval),
        "protected_paths": list(s.protected_paths),
        "merge_policy": dict(s.merge_policy),
        "temporal_address": s.temporal_address,
        "temporal_namespace": s.temporal_namespace,
        "temporal_task_queue": s.temporal_task_queue,
        "holdout": dict(s.holdout) if s.holdout is not None else None,
        "allowed_egress_hosts": list(s.allowed_egress_hosts),
        "updated_by": s.updated_by,
        "updated_at": s.updated_at.isoformat(),
    }


def _serialize_provider(p: ProviderConfigRecord, *, active_runs: int = 0) -> dict[str, Any]:
    return {
        "name": p.name,
        "api_key_env": p.api_key_env,
        "max_concurrent_runs": p.max_concurrent_runs,
        "backoff_max_retries": p.backoff_max_retries,
        "enabled": p.enabled,
        "active_runs": active_runs,
        "utilization": round(min(1.0, active_runs / max(1, p.max_concurrent_runs)), 4),
        "updated_by": p.updated_by,
        "updated_at": p.updated_at.isoformat(),
    }


def _serialize_harness(h: HarnessConfigRecord) -> dict[str, Any]:
    return {
        "name": h.name,
        "image": h.image,
        "default_timeout_seconds": h.default_timeout_seconds,
        "max_turns_per_stage": h.max_turns_per_stage,
        "enabled": h.enabled,
        "updated_by": h.updated_by,
        "updated_at": h.updated_at.isoformat(),
    }


def _serialize_mcp(m: McpServerRecord) -> dict[str, Any]:
    return {
        "id": m.id,
        "slug": m.slug,
        "display_name": m.display_name,
        "transport": m.transport,
        "url": m.url,
        "allow_private_host": m.allow_private_host,
        "auth_header_name": m.auth_header_name,
        "auth_token_env": m.auth_token_env,
        "risk_level": m.risk_level,
        "declared_tools": list(m.declared_tools),
        "version": m.version,
        "enabled": m.enabled,
        "created_at": m.created_at.isoformat(),
        "updated_at": m.updated_at.isoformat(),
    }


def _serialize_agent(
    a: AgentProfileRecord,
    *,
    mcps_by_id: Mapping[int, McpServerRecord],
    active_runs: int = 0,
) -> dict[str, Any]:
    has_mutating_kind = bool(set(a.allowed_tool_kinds) & _MUTATING_TOOL_KINDS)
    has_mutating_mcp = any(
        (m := mcps_by_id.get(b.mcp_server_id)) is not None and m.risk_level in ("mutating", "external") for b in a.mcps
    )
    return {
        "id": a.id,
        "slug": a.slug,
        "display_name": a.display_name,
        "role": a.role,
        "harness_name": a.harness_name,
        "provider_name": a.provider_name,
        "model": a.model,
        "max_concurrent_runs": a.max_concurrent_runs,
        "prompt_body": a.prompt_body,
        "allowed_builtins": list(a.allowed_builtins),
        "allowed_tool_kinds": list(a.allowed_tool_kinds),
        "mcps": [
            {
                "mcp_server_id": b.mcp_server_id,
                "mcp_slug": mcps_by_id[b.mcp_server_id].slug if b.mcp_server_id in mcps_by_id else None,
                "risk_level": mcps_by_id[b.mcp_server_id].risk_level if b.mcp_server_id in mcps_by_id else None,
                "allowed_tools": list(b.allowed_tools),
            }
            for b in a.mcps
        ],
        "has_mutating_warning": (a.role in _READ_ONLY_ROLES) and (has_mutating_kind or has_mutating_mcp),
        "active_runs": active_runs,
        "utilization": round(min(1.0, active_runs / max(1, a.max_concurrent_runs)), 4),
        "version": a.version,
        "enabled": a.enabled,
        "created_at": a.created_at.isoformat(),
        "updated_at": a.updated_at.isoformat(),
    }


def _serialize_revision(r: RevisionRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "entity_kind": r.entity_kind,
        "entity_id": r.entity_id,
        "version": r.version,
        "snapshot": dict(r.snapshot),
        "change_summary": r.change_summary,
        "changed_by": r.changed_by,
        "created_at": r.created_at.isoformat(),
    }


def _serialize_allocation(r: AllocationRuleRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "repo_id": r.repo_id,
        "mode": r.mode,
        "stage": r.stage,
        "domain_tag": r.domain_tag,
        "label_tag": r.label_tag,
        "priority": r.priority,
        "agent_profile_id": r.agent_profile_id,
        "enabled": r.enabled,
        "created_at": r.created_at.isoformat(),
        "updated_at": r.updated_at.isoformat(),
    }


def _parse_string_list(raw: Any, *, field_name: str, validate_tool: bool = False) -> list[str]:
    if not isinstance(raw, list) or len(raw) > _MAX_STRING_LIST:
        raise ValueError(f"'{field_name}' must be a list of at most {_MAX_STRING_LIST} strings.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"'{field_name}' entries must be strings.")
        val = item.strip()
        if not val:
            continue
        if validate_tool and not _TOOL_NAME_RE.fullmatch(val):
            raise ValueError(f"Invalid identifier '{val}' in '{field_name}'.")
        if val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def _parse_repo_payload(
    payload: Mapping[str, Any],
    *,
    allowed_secret_envs: frozenset[str] | None,
    reserved_secret_envs: frozenset[str] | set[str] = frozenset(),
    require_slug_forge: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    owner: str | None = None
    name: str | None = None
    if "slug" in payload and payload["slug"] is not None:
        raw_slug = payload["slug"]
        if not isinstance(raw_slug, str) or "/" not in raw_slug:
            raise ValueError("'slug' must be 'owner/name'.")
        owner, _, name = raw_slug.strip("/").partition("/")
    elif "owner" in payload or "name" in payload:
        raw_owner = payload.get("owner")
        raw_name = payload.get("name")
        if not isinstance(raw_owner, str) or not isinstance(raw_name, str):
            raise ValueError("'owner' and 'name' must be strings.")
        owner, name = raw_owner.strip("/"), raw_name.strip()

    forge = payload.get("forge")
    if require_slug_forge:
        if not owner or not name:
            raise ValueError("Provide 'slug' ('owner/name') or both 'owner' and 'name'.")
        forge = forge or "github"
    if forge is not None:
        if not isinstance(forge, str) or forge not in _VALID_FORGES:
            raise ValueError("'forge' must be github, gitlab, or bare_git.")
        out["forge"] = cast(ForgeKind, forge)

    token_env: str | None = None
    if "token_env" in payload:
        raw = payload["token_env"]
        if raw is None:
            out["clear_token_env"] = True
        elif not isinstance(raw, str):
            raise ValueError("'token_env' must be a string or null.")
        elif not raw.strip():
            out["clear_token_env"] = True
        else:
            token_env = validate_secret_env_name(
                raw.strip(),
                allowed_envs=allowed_secret_envs,
                sandbox_secret=False,
                extra_forbidden=reserved_secret_envs,
            )
            out["token_env"] = token_env

    webhook_env: str | None = None
    if "webhook_secret_env" in payload:
        raw = payload["webhook_secret_env"]
        if raw is None:
            out["clear_webhook_secret_env"] = True
        elif not isinstance(raw, str):
            raise ValueError("'webhook_secret_env' must be a string or null.")
        elif not raw.strip():
            out["clear_webhook_secret_env"] = True
        else:
            webhook_env = validate_secret_env_name(
                raw.strip(),
                allowed_envs=allowed_secret_envs,
                sandbox_secret=False,
                extra_forbidden=reserved_secret_envs,
            )
            out["webhook_secret_env"] = webhook_env

    api_base_url: str | None = None
    if "api_base_url" in payload:
        raw = payload["api_base_url"]
        if raw is None:
            out["clear_api_base_url"] = True
        elif not isinstance(raw, str):
            raise ValueError("'api_base_url' must be a string or null.")
        elif not raw.strip():
            out["clear_api_base_url"] = True
        else:
            api_base_url = raw.strip()
            out["api_base_url"] = api_base_url

    if owner is not None and name is not None:
        try:
            ref = RepositoryRef(
                owner=owner,
                name=name,
                forge=out.get("forge", "github"),
                tokenEnv=token_env,
                webhookSecretEnv=webhook_env,
                apiBaseUrl=api_base_url,
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        out["slug"] = f"{ref.owner}/{ref.name}".lower()
        out["forge"] = ref.forge
    elif api_base_url is not None:
        try:
            RepositoryRef(owner="valid", name="repo", forge=out.get("forge", "github"), apiBaseUrl=api_base_url)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc

    if "default_branch" in payload and payload["default_branch"] is not None:
        raw = payload["default_branch"]
        if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 120:
            raise ValueError("'default_branch' must be a non-empty string (<=120 chars).")
        out["default_branch"] = raw.strip()
    if "enabled" in payload and payload["enabled"] is not None:
        if not isinstance(payload["enabled"], bool):
            raise ValueError("'enabled' must be a boolean.")
        out["enabled"] = payload["enabled"]
    if "clone_url" in payload:
        raw = payload["clone_url"]
        if raw is None:
            out["clear_clone_url"] = True
        elif not isinstance(raw, str):
            raise ValueError("'clone_url' must be a string or null.")
        else:
            cleaned = _validate_clone_url(raw)
            if not cleaned:
                out["clear_clone_url"] = True
            else:
                out["clone_url"] = cleaned
    if "index_enabled" in payload and payload["index_enabled"] is not None:
        if not isinstance(payload["index_enabled"], bool):
            raise ValueError("'index_enabled' must be a boolean.")
        out["index_enabled"] = payload["index_enabled"]
    if "index_history_depth" in payload:
        raw = payload["index_history_depth"]
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            out["clear_index_history_depth"] = True
        elif isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw <= 100_000):
            raise ValueError("'index_history_depth' must be an integer between 1 and 100000 or null.")
        else:
            out["index_history_depth"] = raw
    if "index_max_snapshots" in payload:
        raw = payload["index_max_snapshots"]
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            out["clear_index_max_snapshots"] = True
        elif isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw <= 100):
            raise ValueError("'index_max_snapshots' must be an integer between 1 and 100 or null.")
        else:
            out["index_max_snapshots"] = raw
    return out


def _build_config_routes(
    *,
    store: FactoryStateStore,
    api_token_env: str,
    host_env: Mapping[str, str] | None,
    max_body_bytes: int,
    index_admin_client: IndexAdminClient | None = None,
    default_deployment_mode: DeploymentMode = "full",
    publish_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> list[Route]:
    env_source = os.environ if host_env is None else host_env

    def _emit_event(event: str, payload: dict[str, Any]) -> None:
        if publish_event is not None:
            publish_event(event, payload)

    async def _sync_index_service(*, fail_open: bool = True) -> dict[str, Any]:
        if index_admin_client is None:
            return {"synced": False, "configured": False, "error": None, "status": None}
        settings = await store.get_factory_settings()
        repos = await store.list_repos()
        admin_payload = _build_sanitized_index_admin_payload(settings, repos)
        try:
            applied = await index_admin_client.push_admin_config(admin_payload)
        except IndexServiceError as exc:
            if not fail_open:
                raise
            return {"synced": False, "configured": True, "error": exc.public_message, "status": None}
        return {"synced": True, "configured": True, "error": None, "status": applied}

    def _get_allowed_secret_envs() -> frozenset[str] | None:
        try:
            parsed = parse_allowed_secret_envs(env_source.get("FACTORY_ALLOWED_SECRET_ENVS"))
        except ValueError as exc:
            raise _EnvConfigError(str(exc)) from exc
        return frozenset(parsed) if parsed is not None else None

    def _get_concurrency_ceiling() -> int | None:
        try:
            return parse_concurrency_ceiling(env_source.get("FACTORY_MAX_CONCURRENCY_CEILING"))
        except ValueError as exc:
            raise _EnvConfigError(str(exc)) from exc

    async def _repo_secret_vars(
        *,
        extra: Mapping[str, Any] | None = None,
        include_providers: bool = False,
        include_mcps: bool = False,
    ) -> set[str]:
        out: set[str] = {api_token_env.upper(), "INDEX_READ_TOKEN", "DATABASE_URL", "CONSOLE_SESSION_SECRET"}
        for r in await store.list_repos():
            if r.token_env:
                out.add(r.token_env.upper())
            if r.webhook_secret_env:
                out.add(r.webhook_secret_env.upper())
        if include_providers:
            for p in await store.list_providers(include_disabled=True):
                if p.api_key_env:
                    key = p.api_key_env.upper()
                    out.add(key)
                    if key == "GEMINI_API_KEY":
                        out.add("GOOGLE_API_KEY")
                    elif key == "GOOGLE_API_KEY":
                        out.add("GEMINI_API_KEY")
        if include_mcps:
            for m in await store.list_mcp_servers(include_disabled=True):
                if m.auth_token_env:
                    key = m.auth_token_env.upper()
                    out.add(key)
                    if key == "GEMINI_API_KEY":
                        out.add("GOOGLE_API_KEY")
                    elif key == "GOOGLE_API_KEY":
                        out.add("GEMINI_API_KEY")
        if extra is not None:
            for k in ("token_env", "webhook_secret_env"):
                val = extra.get(k)
                if isinstance(val, str) and val.strip():
                    out.add(val.strip().upper())
        return out

    async def _reserved_non_repo_secret_vars(*, extra_envs: Sequence[str] = ()) -> set[str]:
        out: set[str] = {api_token_env.upper(), "INDEX_READ_TOKEN", "DATABASE_URL", "CONSOLE_SESSION_SECRET"}
        for p in await store.list_providers(include_disabled=True):
            out.add(p.api_key_env.upper())
        for m in await store.list_mcp_servers(include_disabled=True):
            if m.auth_token_env:
                out.add(m.auth_token_env.upper())
        for name in extra_envs:
            if name.strip():
                out.add(name.strip().upper())
        return out

    async def _check_mcp_tools_removal_conflict(mcp_id: int, new_declared_tools: Sequence[str]) -> str | None:
        declared = set(new_declared_tools)
        conflicts: list[str] = []
        for agent in await store.list_agent_profiles(include_disabled=True):
            for binding in agent.mcps:
                if binding.mcp_server_id == mcp_id:
                    removed = sorted(t for t in binding.allowed_tools if t not in declared)
                    if removed:
                        conflicts.append(f"{agent.slug} ({', '.join(removed)})")
        if conflicts:
            return "Cannot remove declared_tools still granted to agent(s): " + "; ".join(conflicts)
        return None

    async def _check_agent_role_change_conflict(agent_id: int, next_role: str) -> str | None:
        conflicts: list[str] = []
        for rule in await store.list_allocation_rules(include_disabled=True):
            if rule.agent_profile_id == agent_id and STAGE_TO_AGENT_ROLE[rule.stage] != next_role:
                conflicts.append(f"rule #{rule.id} (stage '{rule.stage}')")
        if conflicts:
            return f"Cannot change agent role to '{next_role}'; referenced by allocation " + ", ".join(conflicts) + "."
        return None

    async def _validate_and_normalize_agent_mcps(raw_mcps: Any) -> tuple[AgentMcpBinding, ...]:
        if not isinstance(raw_mcps, list):
            raise ValueError("'mcps' must be a list of {mcp_server_id, allowed_tools} objects.")
        servers = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
        bindings: dict[int, AgentMcpBinding] = {}
        for item in raw_mcps:
            if not isinstance(item, dict):
                raise ValueError("Each entry in 'mcps' must be a JSON object.")
            mid = item.get("mcp_server_id")
            if not _is_positive_int(mid) or mid > _MAX_BIGINT:
                raise ValueError("'mcp_server_id' must be a positive integer.")
            srv = servers.get(mid)
            if srv is None:
                raise KeyError(f"MCP server {mid} not found.")
            allowed_tools = _parse_string_list(
                item.get("allowed_tools", []), field_name="allowed_tools", validate_tool=True
            )
            declared = set(srv.declared_tools)
            unknown = sorted(t for t in allowed_tools if t not in declared)
            if unknown:
                raise ValueError(
                    f"MCP '{srv.slug}' does not declare tool(s): {', '.join(unknown)}. Declare tools on the MCP server first."
                )
            bindings[mid] = AgentMcpBinding(mcp_server_id=mid, allowed_tools=tuple(allowed_tools))
        return tuple(sorted(bindings.values(), key=lambda b: b.mcp_server_id))

    async def _lease_counts() -> tuple[dict[str, int], dict[int, int]]:
        leases = await store.list_active_runtime_leases()
        by_provider: dict[str, int] = {}
        by_agent: dict[int, int] = {}
        for lease in leases:
            by_provider[lease.provider_name] = by_provider.get(lease.provider_name, 0) + 1
            if lease.agent_profile_id is not None:
                by_agent[lease.agent_profile_id] = by_agent.get(lease.agent_profile_id, 0) + 1
        return by_provider, by_agent

    # --- Setup Wizard & secrets allowlist ---

    async def get_setup_status(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        settings = await store.get_factory_settings()
        repos = await store.list_repos()
        providers = await store.list_providers(include_disabled=True)
        agents = await store.list_agent_profiles(include_disabled=True)
        try:
            allowed = _get_allowed_secret_envs()
            ceiling = _get_concurrency_ceiling()
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        return _orjson_response(
            {
                "setup_completed": bool(settings.setup_completed) if settings is not None else False,
                "deployment_mode": settings.deployment_mode if settings is not None else default_deployment_mode,
                "index_service_configured": index_admin_client is not None,
                "repo_count": len(repos),
                "provider_count": len(providers),
                "agent_count": len(agents),
                "allowed_secret_envs_restricted": allowed is not None,
                "max_concurrency_ceiling": ceiling,
            }
        )

    async def get_allowed_secrets(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            allowed = _get_allowed_secret_envs()
            ceiling = _get_concurrency_ceiling()
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        return _orjson_response(
            {
                "restricted": allowed is not None,
                "allowed_env_names": sorted(allowed) if allowed is not None else [],
                "max_concurrency_ceiling": ceiling,
            }
        )

    async def complete_setup(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        current_settings = await store.get_factory_settings()
        if current_settings is not None and current_settings.setup_completed:
            return _orjson_response({"error": "Factory setup is already completed."}, status_code=409)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            allowed_envs = _get_allowed_secret_envs()
            ceiling = _get_concurrency_ceiling()
            repo_data = payload.get("repository")
            provider_data = payload.get("provider")
            chosen_model = _optional_str(payload, "model", max_len=200)
            factory_name = _optional_str(payload, "factory_name", max_len=120)

            raw_mode = payload.get("deployment_mode")
            if raw_mode is None:
                chosen_mode: DeploymentMode = (
                    current_settings.deployment_mode if current_settings is not None else default_deployment_mode
                )
            else:
                if not isinstance(raw_mode, str) or raw_mode.strip() not in _VALID_DEPLOYMENT_MODES:
                    raise ValueError("'deployment_mode' must be 'full' or 'index_only'.")
                chosen_mode = cast(DeploymentMode, raw_mode.strip())

            parsed_remote_index: dict[str, Any] | None = None
            if "remote_index_config" in payload and payload["remote_index_config"] is not None:
                parsed_remote_index = _parse_remote_index_config(
                    payload["remote_index_config"],
                    existing=current_settings.remote_index_config if current_settings is not None else None,
                )

            parsed_provider: dict[str, Any] | None = None
            incoming_provider_env: tuple[str, ...] = ()
            if provider_data is not None:
                if not isinstance(provider_data, dict):
                    raise ValueError("'provider' must be a JSON object.")
                pname = _require_str(provider_data, "name", max_len=64)
                if not _PROVIDER_RE.fullmatch(pname):
                    raise ValueError("'provider.name' must match [a-zA-Z0-9][a-zA-Z0-9_-]{0,63}.")
                raw_env = _require_str(provider_data, "api_key_env")
                incoming_provider_env = (raw_env,)
                max_runs = validate_concurrency_limit(
                    provider_data.get("max_concurrent_runs", 20),
                    ceiling=ceiling,
                    field_name="max_concurrent_runs",
                )
                backoff = provider_data.get("backoff_max_retries", 5)
                if isinstance(backoff, bool) or not isinstance(backoff, int) or not (0 <= backoff <= 20):
                    raise ValueError("'backoff_max_retries' must be an integer between 0 and 20.")
                parsed_provider = {
                    "name": pname,
                    "raw_env": raw_env,
                    "max_concurrent_runs": max_runs,
                    "backoff_max_retries": backoff,
                }

            parsed_repo: dict[str, Any] | None = None
            if repo_data is not None:
                if not isinstance(repo_data, dict):
                    raise ValueError("'repository' must be a JSON object.")
                reserved = await _reserved_non_repo_secret_vars(extra_envs=incoming_provider_env)
                parsed_repo = _parse_repo_payload(
                    repo_data,
                    allowed_secret_envs=allowed_envs,
                    reserved_secret_envs=reserved,
                    require_slug_forge=True,
                )

            if parsed_provider is not None:
                parsed_provider["api_key_env"] = validate_secret_env_name(
                    parsed_provider["raw_env"],
                    allowed_envs=allowed_envs,
                    sandbox_secret=True,
                    extra_forbidden=await _repo_secret_vars(extra=parsed_repo),
                )

            existing_repos = await store.list_repos()
            existing_enabled_repos = [r for r in existing_repos if r.enabled]
            will_have_enabled_repo = bool(existing_enabled_repos) or (
                parsed_repo is not None and bool(parsed_repo.get("enabled", True))
            )
            if not will_have_enabled_repo:
                raise ValueError("Add at least one enabled repository to complete setup.")

            existing_enabled_providers = await store.list_providers(include_disabled=False)
            agents = await store.list_agent_profiles(include_disabled=True)
            agents_missing_model = [a for a in agents if a.provider_name is None or not a.model]

            if chosen_mode == "full":
                will_have_enabled_provider = bool(existing_enabled_providers) or (parsed_provider is not None)
                if not will_have_enabled_provider:
                    raise ValueError("Add at least one enabled provider to complete setup.")
                if agents_missing_model and not chosen_model:
                    raise ValueError("Provide a default 'model' so starter agents are ready to execute.")

            created_repo = None
            if parsed_repo is not None:
                created_repo = await store.register_repo(
                    parsed_repo["slug"],
                    parsed_repo["forge"],
                    default_branch=parsed_repo.get("default_branch", "main"),
                    enabled=parsed_repo.get("enabled", True),
                    clone_url=parsed_repo.get("clone_url"),
                    token_env=parsed_repo.get("token_env"),
                    webhook_secret_env=parsed_repo.get("webhook_secret_env"),
                    api_base_url=parsed_repo.get("api_base_url"),
                    index_enabled=parsed_repo.get("index_enabled", True),
                    index_history_depth=parsed_repo.get("index_history_depth"),
                    index_max_snapshots=parsed_repo.get("index_max_snapshots"),
                )

            created_provider = None
            if parsed_provider is not None:
                created_provider = await store.upsert_provider(
                    parsed_provider["name"],
                    api_key_env=parsed_provider["api_key_env"],
                    max_concurrent_runs=parsed_provider["max_concurrent_runs"],
                    backoff_max_retries=parsed_provider["backoff_max_retries"],
                    enabled=True,
                    actor=actor,
                )

            chosen_provider: str | None = (
                created_provider.name
                if created_provider is not None
                else (existing_enabled_providers[0].name if existing_enabled_providers else None)
            )
            if chosen_model and chosen_provider is not None:
                for agent in agents_missing_model:
                    await store.update_agent_profile(
                        agent.id,
                        provider_name=chosen_provider,
                        model=chosen_model,
                        actor=actor,
                        change_summary="Assigned default provider and model during setup",
                    )

            settings = await store.update_factory_settings(
                actor=actor,
                factory_name=factory_name,
                setup_completed=True,
                deployment_mode=chosen_mode,
                remote_index_config=parsed_remote_index,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="setup_completed",
                payload={
                    "deployment_mode": chosen_mode,
                    "repo_id": created_repo.id if created_repo else None,
                    "provider": chosen_provider,
                    "model": chosen_model,
                },
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except (ValueError, KeyError) as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        index_sync = await _sync_index_service(fail_open=True)
        _emit_event("remote_index_updated", {"actor": actor, "source": "setup_completed"})
        return _orjson_response(
            {
                "setup_completed": True,
                "settings": _serialize_settings(settings),
                "repository": _serialize_repo(created_repo) if created_repo else None,
                "provider": _serialize_provider(created_provider) if created_provider else None,
                "index_sync": index_sync,
            }
        )

    # --- Settings ---

    async def get_settings(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        settings = await store.get_factory_settings()
        if settings is None:
            return _orjson_response({"error": "Factory settings are not initialized."}, status_code=404)
        return _orjson_response(_serialize_settings(settings))

    async def put_settings(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        sync_needed = False
        try:
            kwargs: dict[str, Any] = {"actor": actor}
            if "factory_name" in payload:
                v = payload["factory_name"]
                if not isinstance(v, str) or not v.strip() or len(v.strip()) > 120:
                    raise ValueError("'factory_name' must be a non-empty string (<=120 chars).")
                kwargs["factory_name"] = v.strip()
            if "deployment_mode" in payload:
                dm = payload["deployment_mode"]
                if not isinstance(dm, str) or dm.strip() not in _VALID_DEPLOYMENT_MODES:
                    raise ValueError("'deployment_mode' must be 'full' or 'index_only'.")
                kwargs["deployment_mode"] = cast(DeploymentMode, dm.strip())
            if "remote_index_config" in payload:
                existing_for_ri = await store.get_factory_settings()
                kwargs["remote_index_config"] = _parse_remote_index_config(
                    payload["remote_index_config"],
                    existing=existing_for_ri.remote_index_config if existing_for_ri else None,
                )
                sync_needed = True
            if "base_ref" in payload:
                v = payload["base_ref"]
                if not isinstance(v, str) or not v.strip() or len(v.strip()) > 120:
                    raise ValueError("'base_ref' must be a non-empty string (<=120 chars).")
                kwargs["base_ref"] = v.strip()
            for bfield in ("strict_drift", "fail_on_warnings"):
                if bfield in payload:
                    if not isinstance(payload[bfield], bool):
                        raise ValueError(f"'{bfield}' must be a boolean.")
                    kwargs[bfield] = payload[bfield]
            if "spec_approval" in payload:
                kwargs["spec_approval"] = SpecApprovalConfig.model_validate(payload["spec_approval"]).model_dump(
                    mode="json"
                )
            if "merge_policy" in payload:
                kwargs["merge_policy"] = MergePolicyConfig.model_validate(payload["merge_policy"]).model_dump(
                    mode="json"
                )
            if "protected_paths" in payload:
                kwargs["protected_paths"] = _parse_string_list(payload["protected_paths"], field_name="protected_paths")
            if "allowed_egress_hosts" in payload:
                kwargs["allowed_egress_hosts"] = _parse_string_list(
                    payload["allowed_egress_hosts"], field_name="allowed_egress_hosts"
                )
            if "temporal_address" in payload or "temporal_namespace" in payload or "temporal_task_queue" in payload:
                existing = await store.get_factory_settings()
                tcfg = TemporalConfig(
                    address=payload.get(
                        "temporal_address", existing.temporal_address if existing else "localhost:7233"
                    ),
                    namespace=payload.get("temporal_namespace", existing.temporal_namespace if existing else "default"),
                    taskQueue=payload.get(
                        "temporal_task_queue", existing.temporal_task_queue if existing else "eidos-factory"
                    ),
                )
                kwargs["temporal_address"] = tcfg.address
                kwargs["temporal_namespace"] = tcfg.namespace
                kwargs["temporal_task_queue"] = tcfg.task_queue
            if "holdout" in payload:
                if payload["holdout"] is None:
                    kwargs["clear_holdout"] = True
                else:
                    kwargs["holdout"] = HoldoutSuiteConfig.model_validate(payload["holdout"]).model_dump(
                        by_alias=True, mode="json"
                    )
            updated = await store.update_factory_settings(**kwargs)
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="settings_updated",
                payload={"fields": sorted(k for k in kwargs if k != "actor")},
            )
        except (ValueError, ValidationError) as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        if sync_needed:
            await _sync_index_service(fail_open=True)
            _emit_event("remote_index_updated", {"actor": actor, "source": "settings_updated"})
        return _orjson_response(_serialize_settings(updated))

    # --- Repos CRUD ---

    async def list_repos_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        repos = await store.list_repos()
        return _orjson_response({"items": [_serialize_repo(r) for r in repos]})

    async def create_repo_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            parsed = _parse_repo_payload(
                payload,
                allowed_secret_envs=_get_allowed_secret_envs(),
                reserved_secret_envs=await _reserved_non_repo_secret_vars(),
                require_slug_forge=True,
            )
            if any(r.slug.lower() == parsed["slug"] for r in await store.list_repos()):
                return _orjson_response(
                    {"error": f"Repository '{parsed['slug']}' already exists; use PUT /v1/repos/{{repo_id}}."},
                    status_code=409,
                )
            rec = await store.register_repo(
                parsed["slug"],
                parsed["forge"],
                default_branch=parsed.get("default_branch", "main"),
                enabled=parsed.get("enabled", True),
                clone_url=parsed.get("clone_url"),
                token_env=parsed.get("token_env"),
                webhook_secret_env=parsed.get("webhook_secret_env"),
                api_base_url=parsed.get("api_base_url"),
                index_enabled=parsed.get("index_enabled", True),
                index_history_depth=parsed.get("index_history_depth"),
                index_max_snapshots=parsed.get("index_max_snapshots"),
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="repo_upserted",
                payload={
                    "repo_id": rec.id,
                    "slug": rec.slug,
                    "forge": rec.forge,
                    "enabled": rec.enabled,
                    "index_enabled": rec.index_enabled,
                },
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        await _sync_index_service(fail_open=True)
        _emit_event("remote_index_updated", {"actor": actor, "repo_id": rec.id, "source": "repo_created"})
        return _orjson_response(_serialize_repo(rec), status_code=201)

    async def update_repo_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            repo_id = _parse_id_path(request, "repo_id")
        except ValueError:
            return _orjson_response({"error": "Invalid repo_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            parsed = _parse_repo_payload(
                payload,
                allowed_secret_envs=_get_allowed_secret_envs(),
                reserved_secret_envs=await _reserved_non_repo_secret_vars(),
                require_slug_forge=False,
            )
            rec = await store.update_repo(
                repo_id,
                forge=parsed.get("forge"),
                default_branch=parsed.get("default_branch"),
                enabled=parsed.get("enabled"),
                clone_url=parsed.get("clone_url"),
                clear_clone_url=bool(parsed.get("clear_clone_url", False)),
                token_env=parsed.get("token_env"),
                clear_token_env=bool(parsed.get("clear_token_env", False)),
                webhook_secret_env=parsed.get("webhook_secret_env"),
                clear_webhook_secret_env=bool(parsed.get("clear_webhook_secret_env", False)),
                api_base_url=parsed.get("api_base_url"),
                clear_api_base_url=bool(parsed.get("clear_api_base_url", False)),
                index_enabled=parsed.get("index_enabled"),
                index_history_depth=parsed.get("index_history_depth"),
                clear_index_history_depth=bool(parsed.get("clear_index_history_depth", False)),
                index_max_snapshots=parsed.get("index_max_snapshots"),
                clear_index_max_snapshots=bool(parsed.get("clear_index_max_snapshots", False)),
                actor=actor,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="repo_updated",
                payload={
                    "repo_id": rec.id,
                    "slug": rec.slug,
                    "enabled": rec.enabled,
                    "index_enabled": rec.index_enabled,
                },
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        await _sync_index_service(fail_open=True)
        _emit_event("remote_index_updated", {"actor": actor, "repo_id": rec.id, "source": "repo_updated"})
        return _orjson_response(_serialize_repo(rec))

    async def delete_repo_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            repo_id = _parse_id_path(request, "repo_id")
        except ValueError:
            return _orjson_response({"error": "Invalid repo_id."}, status_code=400)
        actor = _extract_actor(request)
        try:
            deleted = await store.delete_repo(repo_id, actor=actor)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)
        if not deleted:
            return _orjson_response({"error": f"Repository {repo_id} not found."}, status_code=404)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="repo_deleted",
            payload={"repo_id": repo_id},
        )
        await _sync_index_service(fail_open=True)
        _emit_event("remote_index_updated", {"actor": actor, "repo_id": repo_id, "source": "repo_deleted"})
        return _orjson_response({"deleted": True, "repo_id": repo_id})

    # --- Remote Index control routes ---

    async def get_remote_index_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        settings = await store.get_factory_settings()
        repos = await store.list_repos()
        live: dict[str, Any] | None = None
        live_error: str | None = None
        if index_admin_client is not None:
            try:
                live = await index_admin_client.get_admin_config()
            except IndexServiceError as exc:
                live_error = exc.public_message

        live_by_repo_id: dict[int, dict[str, Any]] = {}
        if isinstance(live, Mapping):
            raw_statuses = live.get("repo_statuses")
            if isinstance(raw_statuses, list):
                for entry in raw_statuses:
                    if isinstance(entry, Mapping) and isinstance(entry.get("repo_id"), int):
                        live_by_repo_id[int(entry["repo_id"])] = dict(entry)

        merged_repos: list[dict[str, Any]] = []
        for repo in repos:
            row = _serialize_repo(repo)
            st = live_by_repo_id.get(repo.id)
            row["snapshot"] = (
                {
                    "latest_sha": st.get("latest_sha"),
                    "latest_built_at": st.get("latest_built_at"),
                    "snapshot_count": int(st.get("snapshot_count") or 0),
                    "schema_version": st.get("schema_version"),
                    "embedding_schema_version": st.get("embedding_schema_version"),
                    "has_embeddings": bool(st.get("has_embeddings", False)),
                    "embedding_warning": st.get("embedding_warning"),
                    "rebuilding": bool(st.get("rebuilding", False)),
                    "last_error": st.get("last_error"),
                }
                if st is not None
                else None
            )
            merged_repos.append(row)

        return _orjson_response(
            {
                "deployment_mode": settings.deployment_mode if settings is not None else default_deployment_mode,
                "index_service_configured": index_admin_client is not None,
                "index_service_reachable": live is not None,
                "index_service_error": live_error,
                "settings": _normalize_remote_index_config(
                    settings.remote_index_config if settings is not None else None
                ),
                "embeddings": (
                    live.get("embeddings")
                    if isinstance(live, Mapping) and isinstance(live.get("embeddings"), Mapping)
                    else {"enabled": False, "ready": False}
                ),
                "model_dir": live.get("model_dir") if isinstance(live, Mapping) else None,
                "repos": merged_repos,
            }
        )

    async def put_remote_index_settings_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            current = await store.get_factory_settings()
            next_mode: DeploymentMode | None = None
            if "deployment_mode" in payload and payload["deployment_mode"] is not None:
                dm = payload["deployment_mode"]
                if not isinstance(dm, str) or dm.strip() not in _VALID_DEPLOYMENT_MODES:
                    raise ValueError("'deployment_mode' must be 'full' or 'index_only'.")
                next_mode = cast(DeploymentMode, dm.strip())
            parsed_cfg = _parse_remote_index_config(
                payload,
                existing=current.remote_index_config if current is not None else None,
            )
            updated = await store.update_factory_settings(
                actor=actor,
                deployment_mode=next_mode,
                remote_index_config=parsed_cfg,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="remote_index_settings_updated",
                payload={
                    "deployment_mode": updated.deployment_mode,
                    "enable_embeddings": parsed_cfg["enable_embeddings"],
                    "history_depth": parsed_cfg["history_depth"],
                    "max_snapshots": parsed_cfg["max_snapshots"],
                    "poll_interval_seconds": parsed_cfg["poll_interval_seconds"],
                    "public_url": parsed_cfg["public_url"],
                },
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        sync_result = await _sync_index_service(fail_open=True)
        _emit_event("remote_index_updated", {"actor": actor, "source": "remote_index_settings_updated"})
        return _orjson_response(
            {
                "deployment_mode": updated.deployment_mode,
                "settings": _normalize_remote_index_config(updated.remote_index_config),
                "sync": sync_result,
            }
        )

    async def sync_remote_index_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if index_admin_client is None:
            return _orjson_response({"error": "Index service admin client is not configured."}, status_code=503)
        actor = _extract_actor(request)
        try:
            sync_result = await _sync_index_service(fail_open=False)
        except IndexServiceError as exc:
            return _orjson_response({"error": exc.public_message}, status_code=exc.status_code)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="remote_index_config_synced",
            payload={"synced": True},
        )
        _emit_event("remote_index_updated", {"actor": actor, "source": "manual_sync"})
        return _orjson_response({"synced": True, "status": sync_result["status"]})

    async def rebuild_remote_index_repo_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            repo_id = _parse_id_path(request, "repo_id")
        except ValueError:
            return _orjson_response({"error": "Invalid repo_id."}, status_code=400)
        repo = await store.get_repo(repo_id)
        if repo is None:
            return _orjson_response({"error": f"Repository {repo_id} not found."}, status_code=404)
        if index_admin_client is None:
            return _orjson_response({"error": "Index service admin client is not configured."}, status_code=503)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        sha = payload.get("sha")
        branch = payload.get("branch")
        wait = payload.get("wait", False)
        if sha is not None and (not isinstance(sha, str) or not sha.strip()):
            return _orjson_response({"error": "'sha' must be a non-empty string."}, status_code=400)
        if branch is not None and (not isinstance(branch, str) or not branch.strip()):
            return _orjson_response({"error": "'branch' must be a non-empty string."}, status_code=400)
        if not isinstance(wait, bool):
            return _orjson_response({"error": "'wait' must be a boolean."}, status_code=400)
        actor = _extract_actor(request)
        try:
            result = await index_admin_client.trigger_rebuild(
                repo_id,
                sha=sha.strip() if isinstance(sha, str) else None,
                branch=branch.strip() if isinstance(branch, str) else None,
                wait=wait,
            )
        except IndexServiceError as exc:
            return _orjson_response({"error": exc.public_message}, status_code=exc.status_code)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="remote_index_rebuild_triggered",
            payload={
                "repo_id": repo.id,
                "slug": repo.slug,
                "sha": sha.strip() if isinstance(sha, str) else None,
                "branch": branch.strip() if isinstance(branch, str) else None,
                "status": result.get("status"),
            },
        )
        _emit_event("remote_index_updated", {"actor": actor, "repo_id": repo.id, "source": "manual_rebuild"})
        return _orjson_response(result, status_code=200 if result.get("status") == "built" else 202)

    # --- Providers CRUD ---

    async def list_providers_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        providers = await store.list_providers(include_disabled=True)
        by_provider, _ = await _lease_counts()
        return _orjson_response(
            {"items": [_serialize_provider(p, active_runs=by_provider.get(p.name, 0)) for p in providers]}
        )

    async def _save_provider(payload: Mapping[str, Any], name: str, *, actor: str, created_status: int) -> Response:
        if not _PROVIDER_RE.fullmatch(name):
            return _orjson_response(
                {"error": "Provider name must match [a-zA-Z0-9][a-zA-Z0-9_-]{0,63}."}, status_code=400
            )
        try:
            existing = await store.get_provider(name)
            if "api_key_env" in payload:
                raw_env = _require_str(payload, "api_key_env")
            elif existing is not None:
                raw_env = existing.api_key_env
            else:
                raise ValueError("'api_key_env' must be a non-empty string.")
            api_key_env = validate_secret_env_name(
                raw_env,
                allowed_envs=_get_allowed_secret_envs(),
                sandbox_secret=True,
                extra_forbidden=await _repo_secret_vars(include_mcps=True),
            )
            max_runs = validate_concurrency_limit(
                payload.get("max_concurrent_runs", existing.max_concurrent_runs if existing else 20),
                ceiling=_get_concurrency_ceiling(),
                field_name="max_concurrent_runs",
            )
            backoff = payload.get("backoff_max_retries", existing.backoff_max_retries if existing else 5)
            if isinstance(backoff, bool) or not isinstance(backoff, int) or not (0 <= backoff <= 20):
                raise ValueError("'backoff_max_retries' must be an integer between 0 and 20.")
            enabled = payload.get("enabled", existing.enabled if existing else True)
            if not isinstance(enabled, bool):
                raise ValueError("'enabled' must be a boolean.")
            rec = await store.upsert_provider(
                name,
                api_key_env=api_key_env,
                max_concurrent_runs=max_runs,
                backoff_max_retries=backoff,
                enabled=enabled,
                actor=actor,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="provider_upserted",
                payload={
                    "provider": rec.name,
                    "api_key_env": rec.api_key_env,
                    "max_concurrent_runs": rec.max_concurrent_runs,
                },
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        by_provider, _ = await _lease_counts()
        return _orjson_response(
            _serialize_provider(rec, active_runs=by_provider.get(rec.name, 0)),
            status_code=created_status,
        )

    async def create_provider_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        try:
            name = _require_str(payload, "name", max_len=64)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return await _save_provider(payload, name, actor=_extract_actor(request), created_status=201)

    async def update_provider_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        return await _save_provider(
            payload,
            str(request.path_params["name"]).strip(),
            actor=_extract_actor(request),
            created_status=200,
        )

    async def delete_provider_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        name = str(request.path_params["name"]).strip()
        actor = _extract_actor(request)
        try:
            deleted = await store.delete_provider(name, actor=actor)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)
        if not deleted:
            return _orjson_response({"error": f"Provider '{name}' not found."}, status_code=404)
        await store.append_audit_event(
            ticket_id=None, actor=actor, event_type="provider_deleted", payload={"provider": name}
        )
        return _orjson_response({"deleted": True, "name": name})

    # --- Harnesses ---

    async def list_harnesses_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        harnesses = await store.list_harnesses(include_disabled=True)
        return _orjson_response({"items": [_serialize_harness(h) for h in harnesses]})

    async def update_harness_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        name = str(request.path_params["name"]).strip()
        if name not in VALID_HARNESS_NAMES:
            return _orjson_response({"error": f"Unsupported harness '{name}'."}, status_code=404)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            existing = await store.get_harness(cast(HarnessName, name))
            if existing is None:
                return _orjson_response({"error": f"Harness '{name}' not found."}, status_code=404)
            validated = RunnerLimitsConfig(
                prebakedImage=payload.get("image", existing.image),
                defaultTimeoutSeconds=payload.get("default_timeout_seconds", existing.default_timeout_seconds),
                maxTurnsPerStage=payload.get("max_turns_per_stage", existing.max_turns_per_stage),
            )
            enabled = payload.get("enabled", existing.enabled)
            if not isinstance(enabled, bool):
                raise ValueError("'enabled' must be a boolean.")
            rec = await store.update_harness(
                cast(HarnessName, name),
                image=validated.prebaked_image,
                default_timeout_seconds=validated.default_timeout_seconds,
                max_turns_per_stage=validated.max_turns_per_stage,
                enabled=enabled,
                actor=actor,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="harness_updated",
                payload={"harness": rec.name, "image": rec.image, "enabled": rec.enabled},
            )
        except (ValueError, ValidationError) as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(_serialize_harness(rec))

    # --- HTTP-only MCP servers & revisions ---

    async def list_mcps_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        items = await store.list_mcp_servers(include_disabled=True)
        return _orjson_response({"items": [_serialize_mcp(m) for m in items]})

    async def create_mcp_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            slug = _require_str(payload, "slug", max_len=64).lower()
            if not _SLUG_RE.fullmatch(slug):
                raise ValueError("'slug' must match [a-z0-9][a-z0-9._-]{0,63}.")
            display_name = _require_str(payload, "display_name", max_len=120)
            transport = _require_str(payload, "transport")
            if transport not in VALID_MCP_TRANSPORTS:
                raise ValueError("'transport' must be 'streamable_http' or 'sse' (stdio MCPs are forbidden).")
            allow_private = payload.get("allow_private_host", False)
            if not isinstance(allow_private, bool):
                raise ValueError("'allow_private_host' must be a boolean.")
            # allow_loopback is strictly non-settable via HTTP API (always False).
            url = validate_mcp_url(
                _require_str(payload, "url"),
                transport=transport,
                allow_private_host=allow_private,
                allow_loopback=False,
            )
            clean_header = _optional_str(payload, "auth_header_name", max_len=64)
            if clean_header is not None and not _HEADER_NAME_RE.fullmatch(clean_header):
                raise ValueError("'auth_header_name' must be a valid HTTP header token.")
            raw_token_env = _optional_str(payload, "auth_token_env")
            clean_token_env: str | None = None
            if raw_token_env is not None:
                clean_token_env = validate_secret_env_name(
                    raw_token_env,
                    allowed_envs=_get_allowed_secret_envs(),
                    sandbox_secret=True,
                    extra_forbidden=await _repo_secret_vars(include_providers=True),
                )
            risk_level = _optional_str(payload, "risk_level") or "read_only"
            if risk_level not in VALID_MCP_RISK_LEVELS:
                raise ValueError("'risk_level' must be read_only, mutating, or external.")
            declared_tools = _parse_string_list(
                payload.get("declared_tools", []), field_name="declared_tools", validate_tool=True
            )
            enabled = payload.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError("'enabled' must be a boolean.")
            summary = _optional_str(payload, "change_summary", max_len=300) or "Created MCP server"
            rec = await store.create_mcp_server(
                slug=slug,
                display_name=display_name,
                transport=cast(McpTransport, transport),
                url=url,
                allow_private_host=allow_private,
                auth_header_name=clean_header,
                auth_token_env=clean_token_env,
                risk_level=cast(McpRiskLevel, risk_level),
                declared_tools=declared_tools,
                enabled=enabled,
                actor=actor,
                change_summary=summary,
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc) else 400
            return _orjson_response({"error": str(exc)}, status_code=status)
        return _orjson_response(_serialize_mcp(rec), status_code=201)

    async def update_mcp_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            mcp_id = _parse_id_path(request, "mcp_id")
        except ValueError:
            return _orjson_response({"error": "Invalid mcp_id."}, status_code=400)
        existing = await store.get_mcp_server(mcp_id)
        if existing is None:
            return _orjson_response({"error": f"MCP server {mcp_id} not found."}, status_code=404)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            display_name = _require_str(payload, "display_name", max_len=120) if "display_name" in payload else None
            transport = _require_str(payload, "transport") if "transport" in payload else existing.transport
            if transport not in VALID_MCP_TRANSPORTS:
                raise ValueError("'transport' must be 'streamable_http' or 'sse'.")
            allow_private = payload.get("allow_private_host", existing.allow_private_host)
            if not isinstance(allow_private, bool):
                raise ValueError("'allow_private_host' must be a boolean.")
            raw_url = _require_str(payload, "url") if "url" in payload else existing.url
            url = validate_mcp_url(raw_url, transport=transport, allow_private_host=allow_private, allow_loopback=False)
            clear_header = False
            auth_header: str | None = None
            if "auth_header_name" in payload:
                val = _optional_str(payload, "auth_header_name", max_len=64)
                if val is None:
                    clear_header = True
                else:
                    if not _HEADER_NAME_RE.fullmatch(val):
                        raise ValueError("'auth_header_name' must be a valid HTTP header token.")
                    auth_header = val
            clear_token_env = False
            auth_token_env: str | None = None
            if "auth_token_env" in payload:
                val = _optional_str(payload, "auth_token_env")
                if val is None:
                    clear_token_env = True
                else:
                    auth_token_env = validate_secret_env_name(
                        val,
                        allowed_envs=_get_allowed_secret_envs(),
                        sandbox_secret=True,
                        extra_forbidden=await _repo_secret_vars(include_providers=True),
                    )
            risk_level = None
            if "risk_level" in payload:
                rv = _require_str(payload, "risk_level")
                if rv not in VALID_MCP_RISK_LEVELS:
                    raise ValueError("'risk_level' must be read_only, mutating, or external.")
                risk_level = cast(McpRiskLevel, rv)
            declared_tools = (
                _parse_string_list(payload["declared_tools"], field_name="declared_tools", validate_tool=True)
                if "declared_tools" in payload
                else None
            )
            if declared_tools is not None:
                conflict = await _check_mcp_tools_removal_conflict(mcp_id, declared_tools)
                if conflict is not None:
                    return _orjson_response({"error": conflict}, status_code=409)
            enabled = None
            if "enabled" in payload:
                if not isinstance(payload["enabled"], bool):
                    raise ValueError("'enabled' must be a boolean.")
                enabled = payload["enabled"]
            summary = _optional_str(payload, "change_summary", max_len=300) or "Updated MCP server"
            rec = await store.update_mcp_server(
                mcp_id,
                display_name=display_name,
                transport=cast(McpTransport, transport),
                url=url,
                allow_private_host=allow_private,
                auth_header_name=auth_header,
                clear_auth_header=clear_header,
                auth_token_env=auth_token_env,
                clear_auth_token_env=clear_token_env,
                risk_level=risk_level,
                declared_tools=declared_tools,
                enabled=enabled,
                actor=actor,
                change_summary=summary,
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(_serialize_mcp(rec))

    async def delete_mcp_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            mcp_id = _parse_id_path(request, "mcp_id")
        except ValueError:
            return _orjson_response({"error": "Invalid mcp_id."}, status_code=400)
        try:
            deleted = await store.delete_mcp_server(mcp_id, actor=_extract_actor(request))
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)
        if not deleted:
            return _orjson_response({"error": f"MCP server {mcp_id} not found."}, status_code=404)
        return _orjson_response({"deleted": True, "mcp_id": mcp_id})

    async def list_mcp_revisions_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            mcp_id = _parse_id_path(request, "mcp_id")
        except ValueError:
            return _orjson_response({"error": "Invalid mcp_id."}, status_code=400)
        if await store.get_mcp_server(mcp_id) is None:
            return _orjson_response({"error": f"MCP server {mcp_id} not found."}, status_code=404)
        revs = await store.list_revisions("mcp_server", mcp_id)
        return _orjson_response({"items": [_serialize_revision(r) for r in revs]})

    async def rollback_mcp_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            mcp_id = _parse_id_path(request, "mcp_id")
        except ValueError:
            return _orjson_response({"error": "Invalid mcp_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        target_version = payload.get("target_version")
        if not _is_positive_int(target_version) or int(cast(int, target_version)) > _MAX_INT32:
            return _orjson_response({"error": "'target_version' must be a positive integer."}, status_code=400)
        if await store.get_mcp_server(mcp_id) is None:
            return _orjson_response({"error": f"MCP server {mcp_id} not found."}, status_code=404)
        revs = await store.list_revisions("mcp_server", mcp_id)
        target_rev = next((r for r in revs if r.version == target_version), None)
        if target_rev is None:
            return _orjson_response(
                {"error": f"MCP server {mcp_id} revision {target_version} not found."}, status_code=404
            )
        snap = target_rev.snapshot
        try:
            validate_mcp_url(
                str(snap.get("url") or ""),
                transport=str(snap.get("transport") or ""),
                allow_private_host=bool(snap.get("allow_private_host", False)),
                allow_loopback=False,
            )
            snap_header = snap.get("auth_header_name")
            if snap_header is not None and not _HEADER_NAME_RE.fullmatch(str(snap_header)):
                raise ValueError("Target revision contains an invalid 'auth_header_name'.")
            snap_token_env = snap.get("auth_token_env")
            if snap_token_env is not None and str(snap_token_env).strip():
                validate_secret_env_name(
                    str(snap_token_env).strip(),
                    allowed_envs=_get_allowed_secret_envs(),
                    sandbox_secret=True,
                    extra_forbidden=await _repo_secret_vars(include_providers=True),
                )
            snap_tools = list(snap.get("declared_tools") or ())
            conflict = await _check_mcp_tools_removal_conflict(mcp_id, snap_tools)
            if conflict is not None:
                return _orjson_response({"error": conflict}, status_code=409)
            rec = await store.rollback_mcp_server(
                mcp_id, target_version=int(cast(int, target_version)), actor=_extract_actor(request)
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(_serialize_mcp(rec))

    # --- Agent profiles, revisions, rollback & utilization ---

    async def list_agents_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        agents = await store.list_agent_profiles(include_disabled=True)
        mcps_by_id = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
        _, by_agent = await _lease_counts()
        return _orjson_response(
            {"items": [_serialize_agent(a, mcps_by_id=mcps_by_id, active_runs=by_agent.get(a.id, 0)) for a in agents]}
        )

    async def agents_utilization_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        providers = await store.list_providers(include_disabled=True)
        agents = await store.list_agent_profiles(include_disabled=True)
        by_provider, by_agent = await _lease_counts()
        try:
            ceiling = _get_concurrency_ceiling()
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        return _orjson_response(
            {
                "max_concurrency_ceiling": ceiling,
                "providers": [
                    {
                        "name": p.name,
                        "active_runs": by_provider.get(p.name, 0),
                        "max_concurrent_runs": p.max_concurrent_runs,
                        "utilization": round(min(1.0, by_provider.get(p.name, 0) / max(1, p.max_concurrent_runs)), 4),
                        "enabled": p.enabled,
                    }
                    for p in providers
                ],
                "agents": [
                    {
                        "id": a.id,
                        "slug": a.slug,
                        "role": a.role,
                        "provider_name": a.provider_name,
                        "harness_name": a.harness_name,
                        "active_runs": by_agent.get(a.id, 0),
                        "max_concurrent_runs": a.max_concurrent_runs,
                        "utilization": round(min(1.0, by_agent.get(a.id, 0) / max(1, a.max_concurrent_runs)), 4),
                        "enabled": a.enabled,
                    }
                    for a in agents
                ],
            }
        )

    async def create_agent_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            slug = _require_str(payload, "slug", max_len=64).lower()
            if not _SLUG_RE.fullmatch(slug):
                raise ValueError("'slug' must match [a-z0-9][a-z0-9._-]{0,63}.")
            display_name = _require_str(payload, "display_name", max_len=120)
            role = _require_str(payload, "role")
            if role not in VALID_AGENT_ROLES:
                raise ValueError("'role' must be triage, researcher, planner, builder, or reviewer.")
            harness_name = _optional_str(payload, "harness_name") or "goose"
            if harness_name not in VALID_HARNESS_NAMES:
                raise ValueError("'harness_name' must be goose or opencode.")
            provider_name = _optional_str(payload, "provider_name", max_len=64)
            model = _optional_str(payload, "model", max_len=200)
            max_runs = validate_concurrency_limit(
                payload.get("max_concurrent_runs", 10),
                ceiling=_get_concurrency_ceiling(),
                field_name="max_concurrent_runs",
            )
            prompt_body = payload.get("prompt_body", "")
            if not isinstance(prompt_body, str) or len(prompt_body.encode("utf-8")) > _MAX_PROMPT_BYTES:
                raise ValueError("'prompt_body' must be a string (<=64 KiB).")
            allowed_builtins = _parse_string_list(
                payload.get("allowed_builtins", []), field_name="allowed_builtins", validate_tool=True
            )
            allowed_tool_kinds = _parse_string_list(
                payload.get("allowed_tool_kinds", []), field_name="allowed_tool_kinds", validate_tool=True
            )
            mcps = await _validate_and_normalize_agent_mcps(payload.get("mcps", []))
            enabled = payload.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError("'enabled' must be a boolean.")
            summary = _optional_str(payload, "change_summary", max_len=300) or "Created agent profile"
            rec = await store.create_agent_profile(
                slug=slug,
                display_name=display_name,
                role=cast(AgentRole, role),
                harness_name=cast(HarnessName, harness_name),
                provider_name=provider_name,
                model=model,
                max_concurrent_runs=max_runs,
                prompt_body=prompt_body,
                allowed_builtins=allowed_builtins,
                allowed_tool_kinds=allowed_tool_kinds,
                mcps=mcps,
                enabled=enabled,
                actor=actor,
                change_summary=summary,
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc) else 400
            return _orjson_response({"error": str(exc)}, status_code=status)
        mcps_by_id = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
        return _orjson_response(_serialize_agent(rec, mcps_by_id=mcps_by_id, active_runs=0), status_code=201)

    async def update_agent_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            agent_id = _parse_id_path(request, "agent_id")
        except ValueError:
            return _orjson_response({"error": "Invalid agent_id."}, status_code=400)
        existing = await store.get_agent_profile(agent_id)
        if existing is None:
            return _orjson_response({"error": f"Agent profile {agent_id} not found."}, status_code=404)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            kwargs: dict[str, Any] = {"actor": actor}
            if "display_name" in payload:
                kwargs["display_name"] = _require_str(payload, "display_name", max_len=120)
            if "role" in payload:
                rv = _require_str(payload, "role")
                if rv not in VALID_AGENT_ROLES:
                    raise ValueError("'role' must be triage, researcher, planner, builder, or reviewer.")
                if rv != existing.role:
                    role_conflict = await _check_agent_role_change_conflict(agent_id, rv)
                    if role_conflict is not None:
                        return _orjson_response({"error": role_conflict}, status_code=409)
                kwargs["role"] = cast(AgentRole, rv)
            if "harness_name" in payload:
                hv = _require_str(payload, "harness_name")
                if hv not in VALID_HARNESS_NAMES:
                    raise ValueError("'harness_name' must be goose or opencode.")
                kwargs["harness_name"] = cast(HarnessName, hv)
            if "provider_name" in payload:
                pv = _optional_str(payload, "provider_name", max_len=64)
                if pv is None:
                    kwargs["clear_provider"] = True
                else:
                    kwargs["provider_name"] = pv
            if "model" in payload:
                mv = _optional_str(payload, "model", max_len=200)
                if mv is None:
                    kwargs["clear_model"] = True
                else:
                    kwargs["model"] = mv
            if "max_concurrent_runs" in payload:
                kwargs["max_concurrent_runs"] = validate_concurrency_limit(
                    payload["max_concurrent_runs"],
                    ceiling=_get_concurrency_ceiling(),
                    field_name="max_concurrent_runs",
                )
            if "prompt_body" in payload:
                pb = payload["prompt_body"]
                if not isinstance(pb, str) or len(pb.encode("utf-8")) > _MAX_PROMPT_BYTES:
                    raise ValueError("'prompt_body' must be a string (<=64 KiB).")
                kwargs["prompt_body"] = pb
            if "allowed_builtins" in payload:
                kwargs["allowed_builtins"] = _parse_string_list(
                    payload["allowed_builtins"], field_name="allowed_builtins", validate_tool=True
                )
            if "allowed_tool_kinds" in payload:
                kwargs["allowed_tool_kinds"] = _parse_string_list(
                    payload["allowed_tool_kinds"], field_name="allowed_tool_kinds", validate_tool=True
                )
            if "mcps" in payload:
                kwargs["mcps"] = await _validate_and_normalize_agent_mcps(payload["mcps"])
            if "enabled" in payload:
                if not isinstance(payload["enabled"], bool):
                    raise ValueError("'enabled' must be a boolean.")
                kwargs["enabled"] = payload["enabled"]
            kwargs["change_summary"] = _optional_str(payload, "change_summary", max_len=300) or "Updated agent profile"
            rec = await store.update_agent_profile(agent_id, **kwargs)
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        mcps_by_id = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
        _, by_agent = await _lease_counts()
        return _orjson_response(_serialize_agent(rec, mcps_by_id=mcps_by_id, active_runs=by_agent.get(rec.id, 0)))

    async def delete_agent_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            agent_id = _parse_id_path(request, "agent_id")
        except ValueError:
            return _orjson_response({"error": "Invalid agent_id."}, status_code=400)
        try:
            deleted = await store.delete_agent_profile(agent_id, actor=_extract_actor(request))
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)
        if not deleted:
            return _orjson_response({"error": f"Agent profile {agent_id} not found."}, status_code=404)
        return _orjson_response({"deleted": True, "agent_id": agent_id})

    async def list_agent_revisions_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            agent_id = _parse_id_path(request, "agent_id")
        except ValueError:
            return _orjson_response({"error": "Invalid agent_id."}, status_code=400)
        if await store.get_agent_profile(agent_id) is None:
            return _orjson_response({"error": f"Agent profile {agent_id} not found."}, status_code=404)
        revs = await store.list_revisions("agent_profile", agent_id)
        return _orjson_response({"items": [_serialize_revision(r) for r in revs]})

    async def rollback_agent_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            agent_id = _parse_id_path(request, "agent_id")
        except ValueError:
            return _orjson_response({"error": "Invalid agent_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        target_version = payload.get("target_version")
        if not _is_positive_int(target_version) or int(cast(int, target_version)) > _MAX_INT32:
            return _orjson_response({"error": "'target_version' must be a positive integer."}, status_code=400)
        existing_agent = await store.get_agent_profile(agent_id)
        if existing_agent is None:
            return _orjson_response({"error": f"Agent profile {agent_id} not found."}, status_code=404)
        revs = await store.list_revisions("agent_profile", agent_id)
        target_rev = next((r for r in revs if r.version == target_version), None)
        if target_rev is None:
            return _orjson_response(
                {"error": f"Agent profile {agent_id} revision {target_version} not found."}, status_code=404
            )
        snap = target_rev.snapshot
        try:
            snap_role = str(snap.get("role") or "")
            if snap_role not in VALID_AGENT_ROLES:
                raise ValueError(f"Target revision has invalid role '{snap_role}'.")
            if snap_role != existing_agent.role:
                role_conflict = await _check_agent_role_change_conflict(agent_id, snap_role)
                if role_conflict is not None:
                    return _orjson_response({"error": role_conflict}, status_code=409)
            snap_harness = str(snap.get("harness_name") or "")
            if snap_harness not in VALID_HARNESS_NAMES:
                raise ValueError(f"Target revision has invalid harness '{snap_harness}'.")
            validate_concurrency_limit(
                int(snap.get("max_concurrent_runs", 0)),
                ceiling=_get_concurrency_ceiling(),
                field_name="max_concurrent_runs",
            )
            mcps_by_id = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
            for raw_binding in snap.get("mcps") or ():
                mid = int(raw_binding["mcp_server_id"])
                srv = mcps_by_id.get(mid)
                if srv is None:
                    return _orjson_response(
                        {"error": f"Cannot rollback: MCP server {mid} no longer exists."}, status_code=409
                    )
                declared = set(srv.declared_tools)
                removed = sorted(t for t in (raw_binding.get("allowed_tools") or ()) if t not in declared)
                if removed:
                    return _orjson_response(
                        {
                            "error": (
                                f"Cannot rollback: MCP '{srv.slug}' no longer declares tool(s): {', '.join(removed)}."
                            )
                        },
                        status_code=409,
                    )
            rec = await store.rollback_agent_profile(
                agent_id, target_version=int(cast(int, target_version)), actor=_extract_actor(request)
            )
        except _EnvConfigError as exc:
            return _orjson_response({"error": str(exc)}, status_code=500)
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        _, by_agent = await _lease_counts()
        return _orjson_response(_serialize_agent(rec, mcps_by_id=mcps_by_id, active_runs=by_agent.get(rec.id, 0)))

    # --- Allocation rules & preview simulator ---

    async def list_allocations_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_stage = request.query_params.get("stage")
        stage: AllocationStage | None = None
        if raw_stage and raw_stage.strip():
            if raw_stage not in VALID_ALLOCATION_STAGES:
                return _orjson_response({"error": f"Invalid stage '{raw_stage}'."}, status_code=400)
            stage = cast(AllocationStage, raw_stage)
        items = await store.list_allocation_rules(stage=stage, include_disabled=True)
        return _orjson_response({"items": [_serialize_allocation(r) for r in items]})

    async def preview_allocation_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        repo_id = payload.get("repo_id")
        if repo_id is not None and (not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT):
            return _orjson_response({"error": "'repo_id' must be a positive integer or null."}, status_code=400)
        raw_mode = payload.get("mode", "planned")
        if not isinstance(raw_mode, str) or raw_mode not in _VALID_MODES:
            return _orjson_response({"error": "'mode' must be direct, planned, or exploration."}, status_code=400)
        domain_tag = str(payload["domain_tag"]).strip() if isinstance(payload.get("domain_tag"), str) else None
        try:
            labels = _parse_string_list(payload.get("labels", []), field_name="labels")
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        rules = await store.list_allocation_rules(include_disabled=False)
        agents = {a.id: a for a in await store.list_agent_profiles(include_disabled=True)}
        mcps_by_id = {m.id: m for m in await store.list_mcp_servers(include_disabled=True)}
        matches: dict[str, Any] = {}
        for st in ("triage", "research", "plan", "build", "review"):
            typed_stage = st
            rule = match_allocation_rule(
                rules,
                stage=typed_stage,
                repo_id=repo_id,
                mode=cast(TicketMode, raw_mode),
                domain_tag=domain_tag,
                labels=labels,
            )
            agent = agents.get(rule.agent_profile_id) if rule is not None else None
            matches[st] = {
                "rule": _serialize_allocation(rule) if rule is not None else None,
                "agent": _serialize_agent(agent, mcps_by_id=mcps_by_id) if agent is not None else None,
            }
        return _orjson_response({"matches": matches})

    async def create_allocation_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            stage = str(payload.get("stage") or "").strip()
            if stage not in VALID_ALLOCATION_STAGES:
                raise ValueError("'stage' must be triage, research, plan, build, or review.")
            repo_id = payload.get("repo_id")
            if repo_id is not None and (not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT):
                raise ValueError("'repo_id' must be a positive integer or null.")
            raw_mode = payload.get("mode")
            mode: TicketMode | None = None
            if raw_mode is not None and str(raw_mode).strip():
                if str(raw_mode) not in _VALID_MODES:
                    raise ValueError("'mode' must be direct, planned, exploration, or null.")
                mode = cast(TicketMode, str(raw_mode))
            raw_agent_id = payload.get("agent_profile_id")
            if not _is_positive_int(raw_agent_id):
                raise ValueError("'agent_profile_id' must be a positive integer.")
            agent_id = int(cast(int, raw_agent_id))
            if agent_id > _MAX_BIGINT:
                raise ValueError("'agent_profile_id' must be a positive integer.")
            agent = await store.get_agent_profile(agent_id)
            if agent is None:
                raise KeyError(f"Agent profile {agent_id} not found.")
            expected_role = STAGE_TO_AGENT_ROLE[cast(AllocationStage, stage)]
            if agent.role != expected_role:
                raise ValueError(f"Stage '{stage}' requires an agent with role '{expected_role}', got '{agent.role}'.")
            priority = payload.get("priority", 100)
            if (
                isinstance(priority, bool)
                or not isinstance(priority, int)
                or not (_MIN_INT32 <= priority <= _MAX_INT32)
            ):
                raise ValueError("'priority' must be a 32-bit integer.")
            enabled = payload.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError("'enabled' must be a boolean.")
            domain_tag = (
                str(payload["domain_tag"]).strip()
                if isinstance(payload.get("domain_tag"), str) and payload["domain_tag"].strip()
                else None
            )
            label_tag = (
                str(payload["label_tag"]).strip()
                if isinstance(payload.get("label_tag"), str) and payload["label_tag"].strip()
                else None
            )
            rec = await store.create_allocation_rule(
                repo_id=repo_id,
                mode=mode,
                stage=cast(AllocationStage, stage),
                domain_tag=domain_tag,
                label_tag=label_tag,
                priority=priority,
                agent_profile_id=agent_id,
                enabled=enabled,
                actor=actor,
            )
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="allocation_rule_created",
                payload={"rule_id": rec.id, "stage": rec.stage, "agent_profile_id": rec.agent_profile_id},
            )
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(_serialize_allocation(rec), status_code=201)

    async def update_allocation_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            rule_id = _parse_id_path(request, "rule_id")
        except ValueError:
            return _orjson_response({"error": "Invalid rule_id."}, status_code=400)
        existing = await store.get_allocation_rule(rule_id)
        if existing is None:
            return _orjson_response({"error": f"Allocation rule {rule_id} not found."}, status_code=404)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        actor = _extract_actor(request)
        try:
            kwargs: dict[str, Any] = {"actor": actor}
            next_stage = existing.stage
            if "stage" in payload:
                sv = str(payload["stage"] or "").strip()
                if sv not in VALID_ALLOCATION_STAGES:
                    raise ValueError("'stage' must be triage, research, plan, build, or review.")
                next_stage = cast(AllocationStage, sv)
                kwargs["stage"] = next_stage
            next_agent_id = existing.agent_profile_id
            if "agent_profile_id" in payload:
                aid = payload["agent_profile_id"]
                if not _is_positive_int(aid) or aid > _MAX_BIGINT:
                    raise ValueError("'agent_profile_id' must be a positive integer.")
                next_agent_id = aid
                kwargs["agent_profile_id"] = aid
            agent = await store.get_agent_profile(next_agent_id)
            if agent is None:
                raise KeyError(f"Agent profile {next_agent_id} not found.")
            if agent.role != STAGE_TO_AGENT_ROLE[next_stage]:
                raise ValueError(
                    f"Stage '{next_stage}' requires role '{STAGE_TO_AGENT_ROLE[next_stage]}', got '{agent.role}'."
                )
            if "repo_id" in payload:
                rv = payload["repo_id"]
                if rv is None:
                    kwargs["clear_repo"] = True
                elif not _is_positive_int(rv) or rv > _MAX_BIGINT:
                    raise ValueError("'repo_id' must be a positive integer or null.")
                else:
                    kwargs["repo_id"] = rv
            if "mode" in payload:
                mv = payload["mode"]
                if mv is None or not str(mv).strip():
                    kwargs["clear_mode"] = True
                elif str(mv) not in _VALID_MODES:
                    raise ValueError("'mode' must be direct, planned, exploration, or null.")
                else:
                    kwargs["mode"] = cast(TicketMode, str(mv))
            if "domain_tag" in payload:
                dv = payload["domain_tag"]
                if dv is None or not str(dv).strip():
                    kwargs["clear_domain_tag"] = True
                else:
                    kwargs["domain_tag"] = str(dv).strip()
            if "label_tag" in payload:
                lv = payload["label_tag"]
                if lv is None or not str(lv).strip():
                    kwargs["clear_label_tag"] = True
                else:
                    kwargs["label_tag"] = str(lv).strip()
            if "priority" in payload:
                pv = payload["priority"]
                if isinstance(pv, bool) or not isinstance(pv, int) or not (_MIN_INT32 <= pv <= _MAX_INT32):
                    raise ValueError("'priority' must be a 32-bit integer.")
                kwargs["priority"] = pv
            if "enabled" in payload:
                if not isinstance(payload["enabled"], bool):
                    raise ValueError("'enabled' must be a boolean.")
                kwargs["enabled"] = payload["enabled"]
            rec = await store.update_allocation_rule(rule_id, **kwargs)
            await store.append_audit_event(
                ticket_id=None,
                actor=actor,
                event_type="allocation_rule_updated",
                payload={"rule_id": rec.id, "stage": rec.stage, "agent_profile_id": rec.agent_profile_id},
            )
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(_serialize_allocation(rec))

    async def delete_allocation_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            rule_id = _parse_id_path(request, "rule_id")
        except ValueError:
            return _orjson_response({"error": "Invalid rule_id."}, status_code=400)
        deleted = await store.delete_allocation_rule(rule_id, actor=_extract_actor(request))
        if not deleted:
            return _orjson_response({"error": f"Allocation rule {rule_id} not found."}, status_code=404)
        await store.append_audit_event(
            ticket_id=None,
            actor=_extract_actor(request),
            event_type="allocation_rule_deleted",
            payload={"rule_id": rule_id},
        )
        return _orjson_response({"deleted": True, "rule_id": rule_id})

    return [
        Route("/v1/setup/status", get_setup_status, methods=["GET"]),
        Route("/v1/setup/complete", complete_setup, methods=["POST"]),
        Route("/v1/settings", get_settings, methods=["GET"]),
        Route("/v1/settings", put_settings, methods=["PUT"]),
        Route("/v1/secrets/allowed", get_allowed_secrets, methods=["GET"]),
        Route("/v1/repos", list_repos_endpoint, methods=["GET"]),
        Route("/v1/repos", create_repo_endpoint, methods=["POST"]),
        Route("/v1/repos/{repo_id:int}", update_repo_endpoint, methods=["PUT"]),
        Route("/v1/repos/{repo_id:int}", delete_repo_endpoint, methods=["DELETE"]),
        Route("/v1/remote-index", get_remote_index_endpoint, methods=["GET"]),
        Route("/v1/remote-index/settings", put_remote_index_settings_endpoint, methods=["PUT"]),
        Route("/v1/remote-index/sync", sync_remote_index_endpoint, methods=["POST"]),
        Route("/v1/remote-index/repos/{repo_id:int}/rebuild", rebuild_remote_index_repo_endpoint, methods=["POST"]),
        Route("/v1/providers", list_providers_endpoint, methods=["GET"]),
        Route("/v1/providers", create_provider_endpoint, methods=["POST"]),
        Route("/v1/providers/{name}", update_provider_endpoint, methods=["PUT"]),
        Route("/v1/providers/{name}", delete_provider_endpoint, methods=["DELETE"]),
        Route("/v1/harnesses", list_harnesses_endpoint, methods=["GET"]),
        Route("/v1/harnesses/{name}", update_harness_endpoint, methods=["PUT"]),
        Route("/v1/mcps", list_mcps_endpoint, methods=["GET"]),
        Route("/v1/mcps", create_mcp_endpoint, methods=["POST"]),
        Route("/v1/mcps/{mcp_id:int}", update_mcp_endpoint, methods=["PUT"]),
        Route("/v1/mcps/{mcp_id:int}", delete_mcp_endpoint, methods=["DELETE"]),
        Route("/v1/mcps/{mcp_id:int}/revisions", list_mcp_revisions_endpoint, methods=["GET"]),
        Route("/v1/mcps/{mcp_id:int}/rollback", rollback_mcp_endpoint, methods=["POST"]),
        Route("/v1/agents/utilization", agents_utilization_endpoint, methods=["GET"]),
        Route("/v1/agents", list_agents_endpoint, methods=["GET"]),
        Route("/v1/agents", create_agent_endpoint, methods=["POST"]),
        Route("/v1/agents/{agent_id:int}", update_agent_endpoint, methods=["PUT"]),
        Route("/v1/agents/{agent_id:int}", delete_agent_endpoint, methods=["DELETE"]),
        Route("/v1/agents/{agent_id:int}/revisions", list_agent_revisions_endpoint, methods=["GET"]),
        Route("/v1/agents/{agent_id:int}/rollback", rollback_agent_endpoint, methods=["POST"]),
        Route("/v1/allocations/preview", preview_allocation_endpoint, methods=["POST"]),
        Route("/v1/allocations", list_allocations_endpoint, methods=["GET"]),
        Route("/v1/allocations", create_allocation_endpoint, methods=["POST"]),
        Route("/v1/allocations/{rule_id:int}", update_allocation_endpoint, methods=["PUT"]),
        Route("/v1/allocations/{rule_id:int}", delete_allocation_endpoint, methods=["DELETE"]),
    ]
