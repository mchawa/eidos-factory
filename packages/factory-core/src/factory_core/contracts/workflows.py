"""Shared temporalio-free Temporal workflow names, DTOs, and queue helpers.

Keeping these definitions inside factory_core lets intake, console-api, and worker stay
completely decoupled from one another while sharing exact wire-compatible payload shapes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

WorkflowMode = Literal["planned", "direct", "exploration"]
WorkflowStatus = Literal[
    "ready_for_merge",
    "exploration_complete",
    "awaiting_approval_timeout",
    "lock_timeout",
    "verification_failed",
    "review_rejected",
]
WaveMergeState = Literal["merged", "partial", "empty", "aborted", "breaker_open"]

SINGLE_PR_WORKFLOW_NAME = "SinglePRTicketWorkflow"
DELTA_ARCHIVE_WORKFLOW_NAME = "DeltaArchiveWorkflow"
WAVE_MERGE_WORKFLOW_NAME = "WaveMergeWorkflow"
APPROVE_SPEC_SIGNAL_NAME = "approve_spec"

_QUEUE_TOKEN_RE = re.compile(r"[^a-z0-9-]+")


def provider_task_queue(provider: str, *, base_queue: str = "eidos-factory") -> str:
    """Return a sanitized per-provider Temporal task queue name for semaphore throttling."""
    slug = _QUEUE_TOKEN_RE.sub("-", provider.strip().lower()).strip("-")
    if not slug:
        raise ValueError("Provider name must contain alphanumeric characters.")
    return f"{base_queue.strip('-')}-provider-{slug}"


@dataclass(frozen=True, slots=True)
class TicketWorkflowInput:
    """Immutable workflow input for a single ticket lifecycle."""

    repo_id: int
    ticket_id: int
    mode: WorkflowMode
    title: str
    provider: str
    model: str
    base_queue: str = "eidos-factory"
    approval_timeout_seconds: int = 7 * 24 * 3600
    lock_wait_attempts: int = 60
    lock_poll_seconds: int = 30
    stage_timeout_seconds: int = 1800
    backoff_max_retries: int = 5
    file_paths: tuple[str, ...] = ()
    year: int | None = None
    body: str = ""
    priority: int = 100
    reviewer_provider: str | None = None
    domain_tag: str | None = None
    labels: tuple[str, ...] = ()
    agent_overrides: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedMcpSpec:
    """Immutable non-secret HTTP MCP binding snapshotted into Temporal activity payloads."""

    slug: str
    transport: Literal["streamable_http", "sse"]
    url: str
    allow_private_host: bool = False
    auth_header_name: str | None = None
    auth_token_env: str | None = None
    allowed_tools: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedAgentSpec:
    """Versioned agent profile snapshot resolved before dispatching a stage activity."""

    stage: Literal["triage", "research", "plan", "build", "review"]
    agent_profile_id: int | None
    agent_slug: str
    agent_version: int | None
    role: Literal["triage", "researcher", "planner", "builder", "reviewer"]
    harness_name: Literal["goose", "opencode"]
    provider_name: str
    provider_api_key_env: str
    provider_max_concurrent_runs: int
    model: str
    max_concurrent_runs: int
    prompt_body: str
    allowed_builtins: tuple[str, ...] = ()
    allowed_tool_kinds: tuple[str, ...] = ()
    mcps: tuple[ResolvedMcpSpec, ...] = ()
    harness_image: str = ""
    default_timeout_seconds: int = 1800
    max_turns_per_stage: int = 40
    backoff_max_retries: int = 5


@dataclass(frozen=True, slots=True)
class TriageOutcome:
    """Outcome of the optional read-only triage stage."""

    ok: bool
    summary: str = ""


@dataclass(frozen=True, slots=True)
class SpecApprovalSignal:
    """Verified Option 1 approval signal delivered by the Forge Broker webhook handler."""

    approver: str
    contract_hash: str
    pr_number: int


@dataclass(frozen=True, slots=True)
class DraftSpecPlan:
    """Stage 1 Draft PR planning outcome."""

    pr_number: int
    branch: str
    head_sha: str
    contract_hash: str
    lock_scopes: tuple[str, ...] = ()
    delta_path: str = ""


@dataclass(frozen=True, slots=True)
class LockAttemptResult:
    """Outcome of one atomic lock acquisition attempt."""

    acquired: bool
    conflicting_ticket_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class BuildVerifyOutcome:
    """Outcome of sandboxed build plus deterministic Gatekeeper verification."""

    ok: bool
    patch_sha256: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """Outcome of independent adversarial review."""

    approved: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """Outcome of pushing verified commits and marking the PR/MR ready for review."""

    pr_number: int
    head_sha: str


@dataclass(frozen=True, slots=True)
class TicketWorkflowResult:
    """Final durable state returned by SinglePRTicketWorkflow."""

    ticket_id: int
    mode: WorkflowMode
    status: WorkflowStatus
    spec_id: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None
    approved_by: str | None = None
    error: str = ""
    rejected_approvals: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class DeltaArchiveInput:
    """Parameters for archiving terminal SpecDeltas."""

    repo_id: int
    repo_slug: str
    keep_recent: int = 15


@dataclass(frozen=True, slots=True)
class DeltaArchiveResult:
    """Outcome of a delta archive maintenance run."""

    archived_count: int
    pr_number: int | None = None


@dataclass(frozen=True, slots=True)
class WaveMergeInput:
    """Parameters for selecting and merging one disjoint wave batch."""

    repo_id: int
    repo_slug: str
    wave_prefix: str = "eidos/wave"
    max_batch_size: int = 15
    check_baseline: bool = True
    max_wave_calls: int | None = None


@dataclass(frozen=True, slots=True)
class WaveCandidateSelection:
    """Outcome of selecting mutually disjoint awaiting_merge ticket candidates."""

    allowed: bool
    ticket_ids: tuple[int, ...] = ()
    reason: str = ""


@dataclass(frozen=True, slots=True)
class WaveMergeOutcome:
    """Durable outcome of a WaveMergeWorkflow execution."""

    batch_id: int | None
    selected_ticket_ids: tuple[int, ...]
    merged_ticket_ids: tuple[int, ...]
    culprit_ticket_ids: tuple[int, ...]
    wave_calls: int
    state: WaveMergeState
    error: str = ""
