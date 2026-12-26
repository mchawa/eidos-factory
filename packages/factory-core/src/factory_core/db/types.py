"""Shared persistence types, immutable records, event encoding, and FactoryStateStore protocol."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

import orjson

from factory_core.db.models import (
    AgentProfile,
    AgentProfileMcp,
    AgentProfileRevision,
    AllocationRule,
    AuditEvent,
    CircuitBreakerState,
    DeltaLock,
    FactorySettings,
    HarnessConfigRow,
    McpServer,
    ProviderConfigRow,
    Repo,
    RuntimeLease,
    Ticket,
    WaveBatch,
    WorkerRun,
)

ForgeKind = Literal["github", "gitlab", "bare_git"]
DeploymentMode = Literal["full", "index_only"]
HarnessName = Literal["goose", "opencode"]
AgentRole = Literal["triage", "researcher", "planner", "builder", "reviewer"]
AllocationStage = Literal["triage", "research", "plan", "build", "review"]
RevisionEntityKind = Literal["agent_profile", "mcp_server"]
McpTransport = Literal["streamable_http", "sse"]
McpRiskLevel = Literal["read_only", "mutating", "external"]
VALID_DEPLOYMENT_MODES: frozenset[str] = frozenset({"full", "index_only"})
VALID_HARNESS_NAMES: frozenset[str] = frozenset({"goose", "opencode"})
VALID_AGENT_ROLES: frozenset[str] = frozenset({"triage", "researcher", "planner", "builder", "reviewer"})
VALID_ALLOCATION_STAGES: frozenset[str] = frozenset({"triage", "research", "plan", "build", "review"})
STAGE_TO_AGENT_ROLE: dict[AllocationStage, AgentRole] = {
    "triage": "triage",
    "research": "researcher",
    "plan": "planner",
    "build": "builder",
    "review": "reviewer",
}
SpecPrefix = Literal["DLT", "EXP"]
TicketMode = Literal["direct", "planned", "exploration"]
TicketState = Literal[
    "queued",
    "triaging",
    "planning",
    "awaiting_spec_approval",
    "waiting_lock",
    "building",
    "verifying",
    "reviewing",
    "awaiting_merge",
    "merging",
    "merged",
    "blocked",
    "failed",
    "cancelled",
]
LockScopeKind = Literal["entity_direct", "entity_blast_radius", "file_path"]
LockOperation = Literal["add", "modify", "remove", "deprecate", "read_guard"]
LockState = Literal["declared", "held", "released"]
WorkerStage = Literal["triage", "explore", "plan", "build", "verify", "review"]
WaveBatchState = Literal["assembling", "testing", "bisecting", "merged", "aborted"]
BreakerState = Literal["closed", "open", "half_open"]

WRITE_LOCK_OPERATIONS: frozenset[LockOperation] = frozenset({"add", "modify", "remove", "deprecate"})
_VALID_SPEC_PREFIXES: frozenset[str] = frozenset({"DLT", "EXP"})
_VALID_BREAKER_STATES: frozenset[str] = frozenset({"closed", "open", "half_open"})
_MAX_SPEC_SEQ: int = 2_147_483_646  # Keep room for subsequent allocate_spec_seq (+1) within PostgreSQL INT4.
RETRYABLE_TICKET_STATES: frozenset[TicketState] = frozenset({"failed", "blocked", "cancelled"})
_MAX_BIGINT = (1 << 63) - 1
DEFAULT_BREAKER_KEY = "global"
FACTORY_EVENTS_CHANNEL = "eidos_factory_events"
MAX_PG_NOTIFY_BYTES = 7_000
_PG_CHANNEL_RE = re.compile(r"\A[a-z][a-z0-9_]{0,62}\Z")

ALL_TICKET_STATES: tuple[TicketState, ...] = (
    "queued",
    "triaging",
    "planning",
    "awaiting_spec_approval",
    "waiting_lock",
    "building",
    "verifying",
    "reviewing",
    "awaiting_merge",
    "merging",
    "merged",
    "blocked",
    "failed",
    "cancelled",
)


def validate_pg_channel(channel: str) -> str:
    """Validate a PostgreSQL LISTEN/NOTIFY identifier safely."""
    cleaned = channel.strip()
    if not _PG_CHANNEL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid PostgreSQL NOTIFY channel identifier: '{channel}'.")
    return cleaned


def _validate_spec_seq_args(prefix: SpecPrefix, year: int, *, min_seq: int | None = None) -> None:
    """Validate spec sequence arguments against PostgreSQL CHECK and INT4 bounds."""
    if prefix not in _VALID_SPEC_PREFIXES:
        raise ValueError(f"prefix must be 'DLT' or 'EXP', got {prefix!r}.")
    if isinstance(year, bool) or not isinstance(year, int) or year < 2000 or year > 9999:
        raise ValueError(f"year must be an integer between 2000 and 9999, got {year!r}.")
    if min_seq is not None and (
        isinstance(min_seq, bool) or not isinstance(min_seq, int) or min_seq < 1 or min_seq > _MAX_SPEC_SEQ
    ):
        raise ValueError(f"min_seq must be an integer between 1 and {_MAX_SPEC_SEQ}, got {min_seq!r}.")


def _validate_breaker_args(
    breaker_key: str, state: BreakerState, failure_rate: float
) -> tuple[str, BreakerState, float]:
    key = breaker_key.strip()
    if not key or len(key) > 128:
        raise ValueError("breaker_key must be a non-empty string (<=128 chars).")
    if state not in _VALID_BREAKER_STATES:
        raise ValueError(f"Unsupported circuit breaker state: '{state}'.")
    if isinstance(failure_rate, bool) or not isinstance(failure_rate, (int, float)):
        raise ValueError("failure_rate must be a finite float in [0.0, 1.0].")
    rate = float(failure_rate)
    if not math.isfinite(rate) or rate < 0.0 or rate > 1.0:
        raise ValueError("failure_rate must be a finite float in [0.0, 1.0].")
    return key, state, rate


def _validate_deployment_mode(mode: str) -> DeploymentMode:
    if mode not in VALID_DEPLOYMENT_MODES:
        raise ValueError(f"Unsupported deployment_mode: {mode!r} (expected 'full' or 'index_only').")
    return cast(DeploymentMode, mode)


def _validate_repo_index_bounds(
    *,
    index_history_depth: int | None = None,
    index_max_snapshots: int | None = None,
) -> None:
    if index_history_depth is not None and (
        isinstance(index_history_depth, bool)
        or not isinstance(index_history_depth, int)
        or index_history_depth < 1
        or index_history_depth > 100_000
    ):
        raise ValueError("index_history_depth must be an integer between 1 and 100000.")
    if index_max_snapshots is not None and (
        isinstance(index_max_snapshots, bool)
        or not isinstance(index_max_snapshots, int)
        or index_max_snapshots < 1
        or index_max_snapshots > 100
    ):
        raise ValueError("index_max_snapshots must be an integer between 1 and 100.")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _escape_ilike(value: str) -> str:
    """Escape SQL ILIKE wildcard characters so queries perform literal substring matching."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def locks_conflict(op_a: LockOperation, op_b: LockOperation) -> bool:
    """Return True if two lock operations on the same (repo_id, scope_key) conflict."""
    return op_a in WRITE_LOCK_OPERATIONS or op_b in WRITE_LOCK_OPERATIONS


def _deduplicate_lock_requests(locks: Sequence[LockRequest]) -> list[LockRequest]:
    """Deduplicate by (scope_kind, scope_key) without ever downgrading a write lock to read_guard."""
    merged: dict[tuple[LockScopeKind, str], LockRequest] = {}
    for req in locks:
        key = (req.scope_kind, req.scope_key)
        existing = merged.get(key)
        if existing is None or (existing.operation == "read_guard" and req.operation in WRITE_LOCK_OPERATIONS):
            merged[key] = req
    return list(merged.values())


def encode_factory_event(event: str, data: Mapping[str, Any] | None = None) -> str:
    """Encode an operational event payload safely under PostgreSQL's 8,000-byte NOTIFY limit."""
    ts = _utc_now().isoformat()
    envelope: dict[str, Any] = {"event": event, "data": dict(data or {}), "ts": ts}
    raw = orjson.dumps(envelope)
    if len(raw) <= MAX_PG_NOTIFY_BYTES:
        return raw.decode("utf-8")
    compact: dict[str, Any] = {
        "event": event,
        "data": {
            k: v
            for k, v in (data or {}).items()
            if k in ("ticket_id", "repo_id", "batch_id", "state", "actor", "breaker_key")
        },
        "truncated": True,
        "ts": ts,
    }
    return orjson.dumps(compact).decode("utf-8")


@dataclass(frozen=True, slots=True)
class RepoRecord:
    """Registered forge repository row from repos."""

    id: int
    slug: str
    forge: ForgeKind
    default_branch: str = "main"
    internal_remote_url: str | None = None
    indexed_main_sha: str | None = None
    enabled: bool = True
    clone_url: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    api_base_url: str | None = None
    index_enabled: bool = True
    index_history_depth: int | None = None
    index_max_snapshots: int | None = None
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class FactorySettingsRecord:
    """Singleton global control-plane settings row from factory_settings."""

    id: int = 1
    factory_name: str = "eidos-factory"
    setup_completed: bool = False
    deployment_mode: DeploymentMode = "full"
    remote_index_config: dict[str, Any] = field(default_factory=dict)
    base_ref: str = "origin/main"
    strict_drift: bool = True
    fail_on_warnings: bool = True
    spec_approval: dict[str, Any] = field(default_factory=dict)
    protected_paths: tuple[str, ...] = ()
    merge_policy: dict[str, Any] = field(default_factory=dict)
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "eidos-factory"
    holdout: dict[str, Any] | None = None
    allowed_egress_hosts: tuple[str, ...] = ()
    updated_by: str | None = None
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ProviderConfigRecord:
    """Model provider configuration row from provider_configs."""

    name: str
    api_key_env: str
    max_concurrent_runs: int = 20
    backoff_max_retries: int = 5
    enabled: bool = True
    updated_by: str | None = None
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class HarnessConfigRecord:
    """Harness configuration row from harness_configs."""

    name: HarnessName
    image: str = "ghcr.io/mchawa/eidos-factory/worker:0.1"
    default_timeout_seconds: int = 1800
    max_turns_per_stage: int = 40
    enabled: bool = True
    updated_by: str | None = None
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class McpServerRecord:
    """Versioned HTTP-only MCP server record from mcp_servers."""

    id: int
    slug: str
    display_name: str
    transport: McpTransport
    url: str
    allow_private_host: bool = False
    auth_header_name: str | None = None
    auth_token_env: str | None = None
    risk_level: McpRiskLevel = "read_only"
    declared_tools: tuple[str, ...] = ()
    version: int = 1
    enabled: bool = True
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AgentMcpBinding:
    """MCP attachment for an agent profile with deny-by-default allowed_tools."""

    mcp_server_id: int
    allowed_tools: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentProfileRecord:
    """Versioned agent profile record from agent_profiles plus attached MCP bindings."""

    id: int
    slug: str
    display_name: str
    role: AgentRole
    harness_name: HarnessName
    provider_name: str | None
    model: str | None
    max_concurrent_runs: int
    prompt_body: str
    allowed_builtins: tuple[str, ...] = ()
    allowed_tool_kinds: tuple[str, ...] = ()
    mcps: tuple[AgentMcpBinding, ...] = ()
    version: int = 1
    enabled: bool = True
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class RevisionRecord:
    """Immutable revision snapshot from agent_profile_revisions."""

    id: int
    entity_kind: RevisionEntityKind
    entity_id: int
    version: int
    snapshot: dict[str, Any]
    change_summary: str = ""
    changed_by: str = "system"
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AllocationRuleRecord:
    """Priority-ordered routing rule from allocation_rules."""

    id: int
    stage: AllocationStage
    agent_profile_id: int
    repo_id: int | None = None
    mode: TicketMode | None = None
    domain_tag: str | None = None
    label_tag: str | None = None
    priority: int = 100
    enabled: bool = True
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class RuntimeLeaseRecord:
    """Active cross-replica concurrency lease row from runtime_leases."""

    lease_id: str
    provider_name: str
    worker_id: str
    expires_at: datetime
    agent_profile_id: int | None = None
    ticket_id: int | None = None
    acquired_at: datetime = field(default_factory=_utc_now)
    heartbeat_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LockRequest:
    """One lock entry declared by a ticket."""

    scope_kind: LockScopeKind
    scope_key: str
    operation: LockOperation


@dataclass(frozen=True, slots=True)
class DeltaLockRecord:
    """Row from delta_locks."""

    repo_id: int
    ticket_id: int
    scope_kind: LockScopeKind
    scope_key: str
    operation: LockOperation
    lock_state: LockState
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LockAcquireResult:
    """Outcome of attempting to acquire all requested locks atomically."""

    acquired: bool
    conflicting_ticket_ids: tuple[int, ...] = ()
    conflicting_scope_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TicketRecord:
    """Mutable operational ticket row from tickets."""

    id: int
    repo_id: int
    title: str
    body: str
    mode: TicketMode
    state: TicketState
    priority: int = 100
    external_forge: str | None = None
    external_issue_id: str | None = None
    branch_name: str | None = None
    pr_number: int | None = None
    exp_id: str | None = None
    dlt_id: str | None = None
    base_commit_sha: str | None = None
    draft_head_sha: str | None = None
    approved_contract_hash: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    parent_ticket_id: int | None = None
    attempts: int = 0
    max_attempts: int = 3
    gate_passed_at: datetime | None = None
    merged_at: datetime | None = None
    missed_conflict: bool = False
    reverted: bool = False


@dataclass(frozen=True, slots=True)
class WorkerRunRecord:
    """Sandboxed harness execution receipt row from worker_runs."""

    id: int
    ticket_id: int
    stage: WorkerStage
    provider: str
    model: str
    harness: str
    sandbox_name: str | None = None
    exit_code: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    patch_sha256: str | None = None
    artifact_uri: str | None = None
    agent_profile_id: int | None = None
    agent_version: int | None = None
    mcp_snapshot: dict[str, Any] | None = None
    started_at: datetime = field(default_factory=_utc_now)
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class WaveBatchRecord:
    """Batched wave merge coordination record from wave_batches."""

    id: int
    repo_id: int
    wave_branch: str
    state: WaveBatchState
    ticket_ids: tuple[int, ...] = ()
    created_at: datetime = field(default_factory=_utc_now)
    merged_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    """Append-only record in audit_events."""

    ticket_id: int | None
    actor: str
    event_type: str
    payload: dict[str, Any]
    created_at: datetime = field(default_factory=_utc_now)
    id: int | None = None


@dataclass(frozen=True, slots=True)
class CircuitBreakerRecord:
    """Persistent wave/dispatch circuit-breaker state row from circuit_breaker_state."""

    breaker_key: str = DEFAULT_BREAKER_KEY
    state: BreakerState = "closed"
    manual_override: bool = False
    failure_rate: float = 0.0
    reason: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


def _ticket_model_to_record(row: Ticket) -> TicketRecord:
    return TicketRecord(
        id=int(row.id or 0),
        repo_id=int(row.repo_id),
        title=str(row.title),
        body=str(row.body),
        mode=cast(TicketMode, row.mode),
        state=cast(TicketState, row.state),
        priority=int(row.priority),
        external_forge=row.external_forge,
        external_issue_id=row.external_issue_id,
        branch_name=row.branch_name,
        pr_number=row.pr_number,
        exp_id=row.exp_id,
        dlt_id=row.dlt_id,
        base_commit_sha=row.base_commit_sha,
        draft_head_sha=row.draft_head_sha,
        approved_contract_hash=row.approved_contract_hash,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        created_at=row.created_at or _utc_now(),
        updated_at=row.updated_at or _utc_now(),
        parent_ticket_id=row.parent_ticket_id,
        attempts=int(row.attempts),
        max_attempts=int(row.max_attempts),
        gate_passed_at=row.gate_passed_at,
        merged_at=row.merged_at,
        missed_conflict=bool(row.missed_conflict),
        reverted=bool(row.reverted),
    )


def _repo_model_to_record(row: Repo) -> RepoRecord:
    return RepoRecord(
        id=int(row.id or 0),
        slug=str(row.slug),
        forge=cast(ForgeKind, row.forge),
        default_branch=str(row.default_branch),
        internal_remote_url=row.internal_remote_url,
        indexed_main_sha=row.indexed_main_sha,
        enabled=bool(row.enabled),
        clone_url=row.clone_url,
        token_env=row.token_env,
        webhook_secret_env=row.webhook_secret_env,
        api_base_url=row.api_base_url,
        index_enabled=bool(getattr(row, "index_enabled", True)),
        index_history_depth=getattr(row, "index_history_depth", None),
        index_max_snapshots=getattr(row, "index_max_snapshots", None),
        created_at=row.created_at or _utc_now(),
    )


def _settings_model_to_record(row: FactorySettings) -> FactorySettingsRecord:
    raw_mode = str(getattr(row, "deployment_mode", "full") or "full")
    mode: DeploymentMode = "index_only" if raw_mode == "index_only" else "full"
    raw_ric = getattr(row, "remote_index_config", None)
    return FactorySettingsRecord(
        id=int(row.id),
        factory_name=str(row.factory_name),
        setup_completed=bool(row.setup_completed),
        deployment_mode=mode,
        remote_index_config=dict(raw_ric) if isinstance(raw_ric, Mapping) else {},
        base_ref=str(row.base_ref),
        strict_drift=bool(row.strict_drift),
        fail_on_warnings=bool(row.fail_on_warnings),
        spec_approval=dict(row.spec_approval or {}),
        protected_paths=tuple(row.protected_paths or ()),
        merge_policy=dict(row.merge_policy or {}),
        temporal_address=str(row.temporal_address),
        temporal_namespace=str(row.temporal_namespace),
        temporal_task_queue=str(row.temporal_task_queue),
        holdout=dict(row.holdout) if row.holdout is not None else None,
        allowed_egress_hosts=tuple(row.allowed_egress_hosts or ()),
        updated_by=row.updated_by,
        updated_at=row.updated_at or _utc_now(),
    )


def _provider_model_to_record(row: ProviderConfigRow) -> ProviderConfigRecord:
    return ProviderConfigRecord(
        name=str(row.name),
        api_key_env=str(row.api_key_env),
        max_concurrent_runs=int(row.max_concurrent_runs),
        backoff_max_retries=int(row.backoff_max_retries),
        enabled=bool(row.enabled),
        updated_by=row.updated_by,
        updated_at=row.updated_at or _utc_now(),
    )


def _harness_model_to_record(row: HarnessConfigRow) -> HarnessConfigRecord:
    return HarnessConfigRecord(
        name=cast(HarnessName, row.name),
        image=str(row.image),
        default_timeout_seconds=int(row.default_timeout_seconds),
        max_turns_per_stage=int(row.max_turns_per_stage),
        enabled=bool(row.enabled),
        updated_by=row.updated_by,
        updated_at=row.updated_at or _utc_now(),
    )


def _mcp_model_to_record(row: McpServer) -> McpServerRecord:
    return McpServerRecord(
        id=int(row.id or 0),
        slug=str(row.slug),
        display_name=str(row.display_name),
        transport=cast(McpTransport, row.transport),
        url=str(row.url),
        allow_private_host=bool(row.allow_private_host),
        auth_header_name=row.auth_header_name,
        auth_token_env=row.auth_token_env,
        risk_level=cast(McpRiskLevel, row.risk_level),
        declared_tools=tuple(row.declared_tools or ()),
        version=int(row.version),
        enabled=bool(row.enabled),
        created_at=row.created_at or _utc_now(),
        updated_at=row.updated_at or _utc_now(),
    )


def _agent_model_to_record(
    row: AgentProfile, mcps: Sequence[AgentProfileMcp | AgentMcpBinding] = ()
) -> AgentProfileRecord:
    bindings: list[AgentMcpBinding] = []
    for item in mcps:
        if isinstance(item, AgentMcpBinding):
            bindings.append(item)
        else:
            bindings.append(
                AgentMcpBinding(
                    mcp_server_id=int(item.mcp_server_id),
                    allowed_tools=tuple(item.allowed_tools or ()),
                )
            )
    bindings.sort(key=lambda b: b.mcp_server_id)
    return AgentProfileRecord(
        id=int(row.id or 0),
        slug=str(row.slug),
        display_name=str(row.display_name),
        role=cast(AgentRole, row.role),
        harness_name=cast(HarnessName, row.harness_name),
        provider_name=row.provider_name,
        model=row.model,
        max_concurrent_runs=int(row.max_concurrent_runs),
        prompt_body=str(row.prompt_body),
        allowed_builtins=tuple(row.allowed_builtins or ()),
        allowed_tool_kinds=tuple(row.allowed_tool_kinds or ()),
        mcps=tuple(bindings),
        version=int(row.version),
        enabled=bool(row.enabled),
        created_at=row.created_at or _utc_now(),
        updated_at=row.updated_at or _utc_now(),
    )


def _revision_model_to_record(row: AgentProfileRevision) -> RevisionRecord:
    return RevisionRecord(
        id=int(row.id or 0),
        entity_kind=cast(RevisionEntityKind, row.entity_kind),
        entity_id=int(row.entity_id),
        version=int(row.version),
        snapshot=dict(row.snapshot or {}),
        change_summary=str(row.change_summary),
        changed_by=str(row.changed_by),
        created_at=row.created_at or _utc_now(),
    )


def _allocation_model_to_record(row: AllocationRule) -> AllocationRuleRecord:
    return AllocationRuleRecord(
        id=int(row.id or 0),
        repo_id=int(row.repo_id) if row.repo_id is not None else None,
        mode=cast(TicketMode, row.mode) if row.mode is not None else None,
        stage=cast(AllocationStage, row.stage),
        domain_tag=row.domain_tag,
        label_tag=row.label_tag,
        priority=int(row.priority),
        agent_profile_id=int(row.agent_profile_id),
        enabled=bool(row.enabled),
        created_at=row.created_at or _utc_now(),
        updated_at=row.updated_at or _utc_now(),
    )


def _lease_model_to_record(row: RuntimeLease) -> RuntimeLeaseRecord:
    return RuntimeLeaseRecord(
        lease_id=str(row.lease_id),
        provider_name=str(row.provider_name),
        agent_profile_id=int(row.agent_profile_id) if row.agent_profile_id is not None else None,
        ticket_id=int(row.ticket_id) if row.ticket_id is not None else None,
        worker_id=str(row.worker_id),
        acquired_at=row.acquired_at or _utc_now(),
        heartbeat_at=row.heartbeat_at or _utc_now(),
        expires_at=row.expires_at,
    )


def mcp_snapshot_dict(record: McpServerRecord) -> dict[str, Any]:
    """Serialize an McpServerRecord into a JSONB-safe revision snapshot."""
    return {
        "slug": record.slug,
        "display_name": record.display_name,
        "transport": record.transport,
        "url": record.url,
        "allow_private_host": record.allow_private_host,
        "auth_header_name": record.auth_header_name,
        "auth_token_env": record.auth_token_env,
        "risk_level": record.risk_level,
        "declared_tools": list(record.declared_tools),
        "enabled": record.enabled,
    }


def agent_snapshot_dict(record: AgentProfileRecord) -> dict[str, Any]:
    """Serialize an AgentProfileRecord into a JSONB-safe revision snapshot."""
    return {
        "slug": record.slug,
        "display_name": record.display_name,
        "role": record.role,
        "harness_name": record.harness_name,
        "provider_name": record.provider_name,
        "model": record.model,
        "max_concurrent_runs": record.max_concurrent_runs,
        "prompt_body": record.prompt_body,
        "allowed_builtins": list(record.allowed_builtins),
        "allowed_tool_kinds": list(record.allowed_tool_kinds),
        "mcps": [{"mcp_server_id": b.mcp_server_id, "allowed_tools": list(b.allowed_tools)} for b in record.mcps],
        "enabled": record.enabled,
    }


def match_allocation_rule(
    rules: Sequence[AllocationRuleRecord],
    *,
    stage: AllocationStage,
    repo_id: int | None = None,
    mode: TicketMode | None = None,
    domain_tag: str | None = None,
    labels: Sequence[str] = (),
) -> AllocationRuleRecord | None:
    """Select the highest-priority enabled rule matching (repo, mode, stage, domain_tag, labels).

    Lower ``priority`` integer wins; ties break by specificity (count of non-null matchers) then id ASC.
    """
    norm_domain = domain_tag.strip().lower() if domain_tag and domain_tag.strip() else None
    norm_labels = {lbl.strip().lower() for lbl in labels if lbl and lbl.strip()}
    candidates: list[tuple[int, int, int, AllocationRuleRecord]] = []
    for rule in rules:
        if not rule.enabled or rule.stage != stage:
            continue
        specificity = 0
        if rule.repo_id is not None:
            if repo_id is None or rule.repo_id != repo_id:
                continue
            specificity += 1
        if rule.mode is not None:
            if mode is None or rule.mode != mode:
                continue
            specificity += 1
        if rule.domain_tag is not None:
            if norm_domain is None or rule.domain_tag.strip().lower() != norm_domain:
                continue
            specificity += 1
        if rule.label_tag is not None:
            if rule.label_tag.strip().lower() not in norm_labels:
                continue
            specificity += 1
        candidates.append((rule.priority, -specificity, rule.id, rule))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][3]


def _worker_run_model_to_record(row: WorkerRun) -> WorkerRunRecord:
    return WorkerRunRecord(
        id=int(row.id or 0),
        ticket_id=int(row.ticket_id),
        stage=cast(WorkerStage, row.stage),
        provider=str(row.provider),
        model=str(row.model),
        harness=str(row.harness),
        sandbox_name=row.sandbox_name,
        exit_code=row.exit_code,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        patch_sha256=row.patch_sha256,
        artifact_uri=row.artifact_uri,
        agent_profile_id=int(row.agent_profile_id) if row.agent_profile_id is not None else None,
        agent_version=int(row.agent_version) if row.agent_version is not None else None,
        mcp_snapshot=dict(row.mcp_snapshot) if row.mcp_snapshot is not None else None,
        started_at=row.started_at or _utc_now(),
        finished_at=row.finished_at,
    )


def _wave_batch_model_to_record(row: WaveBatch) -> WaveBatchRecord:
    return WaveBatchRecord(
        id=int(row.id or 0),
        repo_id=int(row.repo_id),
        wave_branch=str(row.wave_branch),
        state=cast(WaveBatchState, row.state),
        ticket_ids=tuple(int(tid) for tid in (row.ticket_ids or ())),
        created_at=row.created_at or _utc_now(),
        merged_at=row.merged_at,
    )


def _audit_model_to_record(row: AuditEvent) -> AuditEventRecord:
    return AuditEventRecord(
        id=int(row.id) if row.id is not None else None,
        ticket_id=int(row.ticket_id) if row.ticket_id is not None else None,
        actor=str(row.actor),
        event_type=str(row.event_type),
        payload=dict(row.payload or {}),
        created_at=row.created_at or _utc_now(),
    )


def _lock_model_to_record(row: DeltaLock) -> DeltaLockRecord:
    return DeltaLockRecord(
        repo_id=int(row.repo_id),
        ticket_id=int(row.ticket_id),
        scope_kind=cast(LockScopeKind, row.scope_kind),
        scope_key=str(row.scope_key),
        operation=cast(LockOperation, row.operation),
        lock_state=cast(LockState, row.lock_state),
        updated_at=row.updated_at or _utc_now(),
    )


def _circuit_breaker_model_to_record(row: CircuitBreakerState) -> CircuitBreakerRecord:
    return CircuitBreakerRecord(
        breaker_key=str(row.breaker_key),
        state=cast(BreakerState, row.state),
        manual_override=bool(row.manual_override),
        failure_rate=float(row.failure_rate),
        reason=row.reason,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
    )


class FactoryStateStore(Protocol):
    """Persistence contract backed by PostgreSQL in production or memory in tests."""

    async def register_repo(
        self,
        slug: str,
        forge: ForgeKind,
        *,
        default_branch: str = "main",
        internal_remote_url: str | None = None,
        enabled: bool = True,
        clone_url: str | None = None,
        token_env: str | None = None,
        webhook_secret_env: str | None = None,
        api_base_url: str | None = None,
        index_enabled: bool = True,
        index_history_depth: int | None = None,
        index_max_snapshots: int | None = None,
    ) -> RepoRecord:
        """Idempotently register or update a repository row in repos and return its RepoRecord."""
        ...

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        """Look up a registered repository by forge and case-insensitive owner/name slug."""
        ...

    async def upsert_ticket(
        self,
        ticket_id: int,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        state: TicketState = "queued",
        priority: int = 100,
    ) -> TicketRecord:
        """Ensure a tickets row exists for ticket_id before locks, runs, or artifacts reference it."""
        ...

    async def record_draft_pr(
        self,
        ticket_id: int,
        *,
        pr_number: int,
        branch_name: str,
        draft_head_sha: str,
        dlt_id: str | None = None,
        approved_contract_hash: str | None = None,
        state: TicketState = "awaiting_spec_approval",
    ) -> None:
        """Persist PR metadata (Stage 1 Draft or Direct Mode published PR) and transition ticket state."""
        ...

    async def record_ticket_pr_closed(
        self,
        repo_id: int,
        pr_number: int,
        *,
        merged: bool,
    ) -> list[int]:
        """Transition open ticket(s) bound to (repo_id, pr_number) on PR/MR merge or close and release locks."""
        ...

    async def record_worker_run(
        self,
        *,
        ticket_id: int,
        stage: str,
        provider: str,
        model: str,
        harness: str,
        exit_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        patch_sha256: str | None = None,
        artifact_uri: str | None = None,
        sandbox_name: str | None = None,
        agent_profile_id: int | None = None,
        agent_version: int | None = None,
        mcp_snapshot: Mapping[str, Any] | None = None,
    ) -> int:
        """Record one sandboxed worker stage execution receipt in worker_runs."""
        ...

    async def record_wave_batch(
        self,
        *,
        repo_id: int,
        wave_branch: str,
        state: str,
        ticket_ids: Sequence[int],
    ) -> int:
        """Record a batched wave merge attempt in wave_batches."""
        ...

    async def update_wave_batch(
        self,
        batch_id: int,
        *,
        state: WaveBatchState,
        ticket_ids: Sequence[int] | None = None,
        merged: bool = False,
    ) -> WaveBatchRecord:
        """Transition an existing wave_batches row to a new state (and optional merged timestamp)."""
        ...

    async def save_staged_artifact_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        spec_id: str | None,
        delta_path: str | None,
        spec_verified: bool,
        payload: Mapping[str, Any],
    ) -> None:
        """Persist an immutable verified patch artifact keyed by patch_sha256."""
        ...

    async def load_staged_artifact_row(self, patch_sha256: str) -> dict[str, Any] | None:
        """Load the stored JSON payload for a staged artifact by patch_sha256."""
        ...

    async def save_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        """Persist an independent review verdict bound to a staged artifact's metadata."""
        ...

    async def load_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        """Return True only when an approved review verdict matching all bound metadata exists."""
        ...

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        """Atomically increment and return the next sequence integer for (repo_id, prefix, year)."""
        ...

    async def advance_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int, min_seq: int) -> int:
        """Monotonically advance (repo_id, prefix, year) sequence floor to at least min_seq."""
        ...

    async def try_acquire_locks(
        self,
        repo_id: int,
        ticket_id: int,
        locks: Sequence[LockRequest],
    ) -> LockAcquireResult:
        """Atomically acquire all requested locks or leave unheld entries declared on conflict."""
        ...

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        """Release all declared/held locks for a ticket and return rows updated."""
        ...

    async def list_active_locks(self, repo_id: int) -> list[DeltaLockRecord]:
        """List all locks in declared or held state for a repository."""
        ...

    async def record_ticket_approval(
        self,
        ticket_id: int,
        *,
        approved_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> None:
        """Persist Option 1 PR approval hash metadata for a ticket."""
        ...

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        """Transition a ticket's operational state."""
        ...

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """Append an immutable event to audit_events."""
        ...

    async def find_waiting_ticket_by_pr(
        self,
        repo_id: int,
        pr_number: int,
        *,
        head_sha: str | None = None,
    ) -> tuple[int, str] | None:
        """Return (ticket_id, approved_contract_hash) for a PR awaiting Option 1 approval, or None."""
        ...

    async def list_repos(self) -> list[RepoRecord]:
        """Return all registered repositories ordered by id."""
        ...

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        """Return a single repository by id, or None if missing."""
        ...

    async def create_ticket(
        self,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        priority: int = 100,
        ticket_id: int | None = None,
        parent_ticket_id: int | None = None,
        external_forge: str | None = None,
        external_issue_id: str | None = None,
    ) -> TicketRecord:
        """Create and persist a new queued ticket row."""
        ...

    async def fetch_ticket(self, ticket_id: int) -> TicketRecord | None:
        """Return a single ticket by id, or None if missing."""
        ...

    async def fetch_tickets_by_ids(self, ticket_ids: Sequence[int]) -> list[TicketRecord]:
        """Return tickets matching the requested IDs without fixed-limit truncation."""
        ...

    async def list_recent_tickets_for_metrics(
        self,
        *,
        repo_id: int | None = None,
        limit: int = 1000,
    ) -> list[TicketRecord]:
        """Return recent non-cancelled tickets ordered newest-first for readiness metrics."""
        ...

    async def claim_ticket_approval(
        self,
        ticket_id: int,
        *,
        expected_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> bool:
        """Atomically transition awaiting_spec_approval -> waiting_lock when contract hash matches."""
        ...

    async def release_ticket_approval_claim(
        self,
        ticket_id: int,
        *,
        expected_approved_by: str,
        restore_approved_by: str | None = None,
        restore_approved_at: datetime | None = None,
    ) -> bool:
        """Conditionally roll back a waiting_lock approval claim to awaiting_spec_approval when signaling fails."""
        ...

    async def list_tickets(
        self,
        *,
        repo_id: int | None = None,
        state: TicketState | None = None,
        mode: TicketMode | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[TicketRecord], int]:
        """List tickets matching filters with total match count."""
        ...

    async def count_tickets_by_state(self, *, repo_id: int | None = None) -> dict[str, int]:
        """Return ticket counts grouped across all operational states."""
        ...

    async def list_child_tickets(self, parent_ticket_id: int) -> list[TicketRecord]:
        """List child tickets spawned from a parent exploration/ticket."""
        ...

    async def retry_ticket(self, ticket_id: int) -> TicketRecord:
        """Increment attempts and transition a failed/blocked/cancelled ticket back to queued."""
        ...

    async def update_ticket_flags(
        self,
        ticket_id: int,
        *,
        missed_conflict: bool | None = None,
        reverted: bool | None = None,
    ) -> TicketRecord:
        """Update readiness outcome flags (missed_conflict, reverted) for a ticket."""
        ...

    async def list_ticket_locks(self, ticket_id: int, *, active_only: bool = False) -> list[DeltaLockRecord]:
        """List delta_locks associated with a single ticket."""
        ...

    async def list_all_active_locks(self, *, repo_id: int | None = None) -> list[DeltaLockRecord]:
        """List active declared/held locks across all repos or one repo."""
        ...

    async def list_worker_runs(
        self,
        *,
        ticket_id: int | None = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[WorkerRunRecord]:
        """List worker_runs filtered by ticket_id or unfinished status."""
        ...

    async def summarize_worker_runs_by_ticket(
        self,
        ticket_ids: Sequence[int],
    ) -> dict[int, tuple[int, float]]:
        """Return {ticket_id: (total_tokens, compute_seconds)} aggregated across worker_runs."""
        ...

    async def list_wave_batches(
        self,
        *,
        repo_id: int | None = None,
        state: WaveBatchState | None = None,
        limit: int = 50,
    ) -> list[WaveBatchRecord]:
        """List wave_batches ordered newest-first."""
        ...

    async def list_audit_events(
        self,
        *,
        ticket_id: int | None = None,
        actor: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AuditEventRecord], int]:
        """List append-only audit_events newest-first with total count."""
        ...

    async def get_circuit_breaker(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> CircuitBreakerRecord:
        """Return current persistent circuit breaker state (defaults to closed when unset)."""
        ...

    async def set_circuit_breaker(
        self,
        breaker_key: str = DEFAULT_BREAKER_KEY,
        *,
        state: BreakerState,
        manual_override: bool,
        failure_rate: float = 0.0,
        reason: str | None = None,
        updated_by: str | None = None,
    ) -> CircuitBreakerRecord:
        """Persist circuit breaker state across control-plane replicas."""
        ...

    async def is_dispatch_allowed(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> bool:
        """Return True when persisted circuit breaker permits new ticket/wave dispatches."""
        ...

    # --- Settings, repos, providers, harnesses ---

    async def ensure_default_settings(self, **defaults: Any) -> FactorySettingsRecord:
        """Insert singleton factory_settings row (id=1) if missing and return current row."""
        ...

    async def get_factory_settings(self) -> FactorySettingsRecord | None:
        """Return singleton factory_settings row or None if uninitialized."""
        ...

    async def update_factory_settings(
        self,
        *,
        actor: str,
        factory_name: str | None = None,
        setup_completed: bool | None = None,
        deployment_mode: DeploymentMode | None = None,
        remote_index_config: Mapping[str, Any] | None = None,
        base_ref: str | None = None,
        strict_drift: bool | None = None,
        fail_on_warnings: bool | None = None,
        spec_approval: Mapping[str, Any] | None = None,
        protected_paths: Sequence[str] | None = None,
        merge_policy: Mapping[str, Any] | None = None,
        temporal_address: str | None = None,
        temporal_namespace: str | None = None,
        temporal_task_queue: str | None = None,
        holdout: Mapping[str, Any] | None = None,
        clear_holdout: bool = False,
        allowed_egress_hosts: Sequence[str] | None = None,
    ) -> FactorySettingsRecord:
        """Update singleton factory_settings and emit compact settings_updated notification."""
        ...

    async def update_repo(
        self,
        repo_id: int,
        *,
        forge: ForgeKind | None = None,
        default_branch: str | None = None,
        enabled: bool | None = None,
        clone_url: str | None = None,
        clear_clone_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        index_enabled: bool | None = None,
        index_history_depth: int | None = None,
        clear_index_history_depth: bool = False,
        index_max_snapshots: int | None = None,
        clear_index_max_snapshots: bool = False,
        actor: str = "system",
    ) -> RepoRecord:
        """Update repository metadata/credential env refs and emit compact repo_updated notification."""
        ...

    async def delete_repo(self, repo_id: int, *, actor: str = "system") -> bool:
        """Delete a repository if no tickets/waves reference it."""
        ...

    async def list_providers(self, *, include_disabled: bool = True) -> list[ProviderConfigRecord]:
        """List configured model providers ordered by name."""
        ...

    async def get_provider(self, name: str) -> ProviderConfigRecord | None:
        """Return a single provider configuration by name."""
        ...

    async def upsert_provider(
        self,
        name: str,
        *,
        api_key_env: str,
        max_concurrent_runs: int = 20,
        backoff_max_retries: int = 5,
        enabled: bool = True,
        actor: str = "system",
    ) -> ProviderConfigRecord:
        """Create or update a provider_configs row and emit compact provider_updated notification."""
        ...

    async def delete_provider(self, name: str, *, actor: str = "system") -> bool:
        """Delete a provider_configs row (raises ValueError if referenced by agents)."""
        ...

    async def ensure_default_harness(
        self,
        *,
        name: HarnessName,
        image: str,
        default_timeout_seconds: int = 1800,
        max_turns_per_stage: int = 40,
        enabled: bool = True,
    ) -> HarnessConfigRecord:
        """Insert a default harness_configs row if missing and return current row."""
        ...

    async def list_harnesses(self, *, include_disabled: bool = True) -> list[HarnessConfigRecord]:
        """List configured harnesses ordered by name."""
        ...

    async def get_harness(self, name: HarnessName) -> HarnessConfigRecord | None:
        """Return a single harness configuration by name."""
        ...

    async def update_harness(
        self,
        name: HarnessName,
        *,
        image: str | None = None,
        default_timeout_seconds: int | None = None,
        max_turns_per_stage: int | None = None,
        enabled: bool | None = None,
        actor: str = "system",
    ) -> HarnessConfigRecord:
        """Update a harness_configs row and emit compact harness_updated notification."""
        ...

    # --- HTTP-only MCP servers & revisions ---

    async def list_mcp_servers(self, *, include_disabled: bool = True) -> list[McpServerRecord]:
        """List MCP servers ordered by id."""
        ...

    async def get_mcp_server(self, mcp_id: int) -> McpServerRecord | None:
        """Return one MCP server by id."""
        ...

    async def create_mcp_server(
        self,
        *,
        slug: str,
        display_name: str,
        transport: McpTransport,
        url: str,
        allow_private_host: bool = False,
        auth_header_name: str | None = None,
        auth_token_env: str | None = None,
        risk_level: McpRiskLevel = "read_only",
        declared_tools: Sequence[str] = (),
        enabled: bool = True,
        actor: str = "system",
        change_summary: str = "Created MCP server",
    ) -> McpServerRecord:
        """Create an MCP server, append revision 1, write audit_events, and notify."""
        ...

    async def update_mcp_server(
        self,
        mcp_id: int,
        *,
        display_name: str | None = None,
        transport: McpTransport | None = None,
        url: str | None = None,
        allow_private_host: bool | None = None,
        auth_header_name: str | None = None,
        clear_auth_header: bool = False,
        auth_token_env: str | None = None,
        clear_auth_token_env: bool = False,
        risk_level: McpRiskLevel | None = None,
        declared_tools: Sequence[str] | None = None,
        enabled: bool | None = None,
        actor: str = "system",
        change_summary: str = "Updated MCP server",
    ) -> McpServerRecord:
        """Update an MCP server, increment version, append revision, audit, and notify."""
        ...

    async def delete_mcp_server(self, mcp_id: int, *, actor: str = "system") -> bool:
        """Delete an MCP server (raises ValueError if bound to any agent profile)."""
        ...

    async def list_revisions(self, entity_kind: RevisionEntityKind, entity_id: int) -> list[RevisionRecord]:
        """List immutable revision snapshots newest-first for an agent profile or MCP server."""
        ...

    async def rollback_mcp_server(
        self,
        mcp_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> McpServerRecord:
        """Restore an MCP server to target_version as a new incremented revision, audit, and notify."""
        ...

    # --- Agent profiles, bindings & revisions ---

    async def list_agent_profiles(self, *, include_disabled: bool = True) -> list[AgentProfileRecord]:
        """List agent profiles with attached MCP bindings ordered by id."""
        ...

    async def get_agent_profile(self, agent_id: int) -> AgentProfileRecord | None:
        """Return one agent profile with MCP bindings by id."""
        ...

    async def create_agent_profile(
        self,
        *,
        slug: str,
        display_name: str,
        role: AgentRole,
        harness_name: HarnessName,
        provider_name: str | None,
        model: str | None,
        max_concurrent_runs: int,
        prompt_body: str,
        allowed_builtins: Sequence[str] = (),
        allowed_tool_kinds: Sequence[str] = (),
        mcps: Sequence[AgentMcpBinding] = (),
        enabled: bool = True,
        actor: str = "system",
        change_summary: str = "Created agent profile",
    ) -> AgentProfileRecord:
        """Create an agent profile, append revision 1, write audit_events, and notify."""
        ...

    async def update_agent_profile(
        self,
        agent_id: int,
        *,
        display_name: str | None = None,
        role: AgentRole | None = None,
        harness_name: HarnessName | None = None,
        provider_name: str | None = None,
        clear_provider: bool = False,
        model: str | None = None,
        clear_model: bool = False,
        max_concurrent_runs: int | None = None,
        prompt_body: str | None = None,
        allowed_builtins: Sequence[str] | None = None,
        allowed_tool_kinds: Sequence[str] | None = None,
        mcps: Sequence[AgentMcpBinding] | None = None,
        enabled: bool | None = None,
        actor: str = "system",
        change_summary: str = "Updated agent profile",
    ) -> AgentProfileRecord:
        """Update an agent profile, increment version, append revision, audit, and notify."""
        ...

    async def delete_agent_profile(self, agent_id: int, *, actor: str = "system") -> bool:
        """Delete an agent profile (raises ValueError if referenced by allocation rules)."""
        ...

    async def rollback_agent_profile(
        self,
        agent_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> AgentProfileRecord:
        """Restore an agent profile to target_version as a new incremented revision, audit, and notify."""
        ...

    # --- Allocation rules & utilization ---

    async def list_allocation_rules(
        self,
        *,
        stage: AllocationStage | None = None,
        repo_id: int | None = None,
        include_disabled: bool = True,
    ) -> list[AllocationRuleRecord]:
        """List allocation rules ordered by priority ASC, id ASC."""
        ...

    async def get_allocation_rule(self, rule_id: int) -> AllocationRuleRecord | None:
        """Return one allocation rule by id."""
        ...

    async def create_allocation_rule(
        self,
        *,
        repo_id: int | None,
        mode: TicketMode | None,
        stage: AllocationStage,
        domain_tag: str | None,
        label_tag: str | None,
        priority: int,
        agent_profile_id: int,
        enabled: bool = True,
        actor: str = "system",
    ) -> AllocationRuleRecord:
        """Create an allocation rule and emit compact allocation_updated notification."""
        ...

    async def update_allocation_rule(
        self,
        rule_id: int,
        *,
        repo_id: int | None = None,
        clear_repo: bool = False,
        mode: TicketMode | None = None,
        clear_mode: bool = False,
        stage: AllocationStage | None = None,
        domain_tag: str | None = None,
        clear_domain_tag: bool = False,
        label_tag: str | None = None,
        clear_label_tag: bool = False,
        priority: int | None = None,
        agent_profile_id: int | None = None,
        enabled: bool | None = None,
        actor: str = "system",
    ) -> AllocationRuleRecord:
        """Update an allocation rule and emit compact allocation_updated notification."""
        ...

    async def delete_allocation_rule(self, rule_id: int, *, actor: str = "system") -> bool:
        """Delete an allocation rule."""
        ...

    async def list_active_runtime_leases(self) -> list[RuntimeLeaseRecord]:
        """Return unexpired runtime_leases rows for utilization bars."""
        ...

    async def acquire_runtime_lease(
        self,
        lease_id: str,
        *,
        provider_name: str,
        provider_max_concurrent: int,
        worker_id: str,
        agent_profile_id: int | None = None,
        agent_max_concurrent: int | None = None,
        ceiling: int | None = None,
        ticket_id: int | None = None,
        ttl_seconds: int = 120,
    ) -> bool:
        """Atomically reclaim expired leases and acquire a lease honoring provider, agent, and ceiling caps."""
        ...

    async def heartbeat_runtime_lease(
        self,
        lease_id: str,
        *,
        worker_id: str,
        ttl_seconds: int = 120,
    ) -> bool:
        """Extend an active lease owned by worker_id; return False if missing or expired/reclaimed."""
        ...

    async def release_runtime_lease(self, lease_id: str, *, worker_id: str | None = None) -> bool:
        """Release a runtime lease (optionally scoped by worker_id) and emit lease_changed."""
        ...
