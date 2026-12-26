"""Dedicated Starlette ASGI Console Ops API for operator reads, SSE, and audited mutations."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import math
import os
import re
import uuid
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlparse

import anyio
import httpx
import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from eidos_factory.config.schema import FactoryConfig
from eidos_factory.db.repository import (
    ALL_TICKET_STATES,
    AuditEventRecord,
    DeltaLockRecord,
    FactoryStateStore,
    RepoRecord,
    TicketMode,
    TicketRecord,
    TicketState,
    WaveBatchRecord,
    WaveBatchState,
    WorkerRunRecord,
    locks_conflict,
)
from eidos_factory.forge_broker import CommitStatusReport, ForgeBroker, ForgeBrokerError
from eidos_factory.index_service import BlastConfidence, IndexServiceError, ReadOnlyIndexService
from eidos_factory.metrics import (
    CONCURRENCY_RAMP_LADDER,
    BreakerState,
    RampThresholds,
    TicketMetricSample,
    WaveCircuitBreaker,
    evaluate_ramp_gate,
)
from eidos_factory.scheduler.locks import _normalize_file_path
from eidos_factory.workflows import (
    DeltaArchiveInput,
    DeltaArchiveWorkflow,
    SinglePRTicketWorkflow,
    SpecApprovalSignal,
    TicketWorkflowInput,
    WorkflowMode,
    provider_task_queue,
)

DEFAULT_MAX_CONSOLE_BODY_BYTES = 256 * 1024
_MAX_TITLE_LEN = 300
_MAX_BODY_BYTES = 64 * 1024
_MAX_FILE_PATHS = 200
_MAX_BIGINT = (1 << 63) - 1
_MIN_INT32 = -(1 << 31)
_MAX_INT32 = (1 << 31) - 1
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_PROVIDER_NAME_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_-]*\Z")
_VALID_MODES: frozenset[str] = frozenset({"planned", "direct", "exploration"})
_VALID_STATES: frozenset[str] = frozenset(ALL_TICKET_STATES)
_VALID_WAVE_STATES: frozenset[str] = frozenset({"assembling", "testing", "bisecting", "merged", "aborted"})
_ACTIVE_TICKET_STATES: frozenset[str] = frozenset(
    {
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
    }
)


class ConsoleMutationError(RuntimeError):
    """Raised when an operator mutation fails preconditions or upstream orchestrator calls."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ArchiveTriggerReceipt:
    """Receipt returned when starting DeltaArchiveWorkflow."""

    workflow_id: str
    repo_id: int
    repo_slug: str
    keep_recent: int


class ConsoleWorkflowController(Protocol):
    """Control-plane Temporal operations executed on behalf of operator console actions."""

    async def start_ticket_workflow(
        self,
        *,
        workflow_id: str,
        repo_id: int,
        ticket_id: int,
        mode: WorkflowMode,
        title: str,
        body: str,
        provider: str,
        model: str,
        priority: int,
        file_paths: tuple[str, ...],
    ) -> str:
        """Start a SinglePRTicketWorkflow and return workflow_id."""
        ...

    async def signal_spec_approval(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        approver: str,
        contract_hash: str,
        attempts: int = 0,
    ) -> None:
        """Send SinglePRTicketWorkflow.approve_spec signal."""
        ...

    async def cancel_ticket_workflow(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        attempts: int = 0,
    ) -> bool:
        """Request cancellation of the active Temporal ticket workflow."""
        ...

    async def trigger_delta_archive(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        keep_recent: int,
    ) -> ArchiveTriggerReceipt:
        """Start a DeltaArchiveWorkflow run."""
        ...


class TemporalConsoleController:
    """ConsoleWorkflowController backed by temporalio.client.Client."""

    def __init__(self, client: Any, *, base_queue: str = "eidos-factory") -> None:
        self._client = client
        self._base_queue = base_queue

    @staticmethod
    def _workflow_id(repo_id: int, ticket_id: int, attempts: int = 0) -> str:
        if attempts > 0:
            return f"ticket-{repo_id}-{ticket_id}-attempt-{attempts}"
        return f"ticket-{repo_id}-{ticket_id}"

    async def start_ticket_workflow(
        self,
        *,
        workflow_id: str,
        repo_id: int,
        ticket_id: int,
        mode: WorkflowMode,
        title: str,
        body: str,
        provider: str,
        model: str,
        priority: int,
        file_paths: tuple[str, ...],
    ) -> str:
        wf_input = TicketWorkflowInput(
            repo_id=repo_id,
            ticket_id=ticket_id,
            mode=mode,
            title=title,
            body=body,
            priority=priority,
            provider=provider,
            model=model,
            base_queue=self._base_queue,
            file_paths=file_paths,
        )
        try:
            await self._client.start_workflow(
                SinglePRTicketWorkflow.run,
                wf_input,
                id=workflow_id,
                task_queue=self._base_queue,
            )
        except WorkflowAlreadyStartedError as exc:
            raise ConsoleMutationError(f"Workflow '{workflow_id}' already exists.", status_code=409) from exc
        except RPCError as exc:
            raise ConsoleMutationError("Temporal orchestrator unavailable.", status_code=503) from exc
        return workflow_id

    async def signal_spec_approval(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        approver: str,
        contract_hash: str,
        attempts: int = 0,
    ) -> None:
        workflow_id = self._workflow_id(repo_id, ticket_id, attempts=attempts)
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            await handle.signal(
                SinglePRTicketWorkflow.approve_spec,
                SpecApprovalSignal(
                    approver=approver,
                    contract_hash=contract_hash,
                    pr_number=pr_number,
                ),
            )
        except RPCError as exc:
            raise ConsoleMutationError("Temporal orchestrator unavailable.", status_code=503) from exc

    async def cancel_ticket_workflow(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        attempts: int = 0,
    ) -> bool:
        workflow_id = self._workflow_id(repo_id, ticket_id, attempts=attempts)
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            await handle.cancel()
        except RPCError:
            return False
        return True

    async def trigger_delta_archive(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        keep_recent: int,
    ) -> ArchiveTriggerReceipt:
        workflow_id = f"delta-archive-{repo_id}-{uuid.uuid4().hex[:8]}"
        try:
            await self._client.start_workflow(
                DeltaArchiveWorkflow.run,
                DeltaArchiveInput(repo_id=repo_id, repo_slug=repo_slug, keep_recent=keep_recent),
                id=workflow_id,
                task_queue=self._base_queue,
            )
        except RPCError as exc:
            raise ConsoleMutationError("Temporal orchestrator unavailable.", status_code=503) from exc
        return ArchiveTriggerReceipt(
            workflow_id=workflow_id,
            repo_id=repo_id,
            repo_slug=repo_slug,
            keep_recent=keep_recent,
        )


class BlastRadiusClient(Protocol):
    """Read-only Eidos blast-radius lookup for pre-submission impact previews."""

    async def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]: ...


class LocalBlastRadiusClient:
    """BlastRadiusClient executing ReadOnlyIndexService in a worker thread."""

    def __init__(self, service: ReadOnlyIndexService) -> None:
        self._service = service

    async def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]:
        return await anyio.to_thread.run_sync(
            lambda: self._service.get_blast_radius(target, depth=depth, min_confidence=min_confidence)
        )


class HttpBlastRadiusClient:
    """BlastRadiusClient querying a remote CNT-FACTORY-INDEX-SERVICE over HTTP."""

    def __init__(
        self,
        base_url: str,
        *,
        api_token_env: str = "FACTORY_API_TOKEN",
        host_env: Mapping[str, str] | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_token_env = api_token_env
        self._host_env = host_env
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    async def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]:
        source = os.environ if self._host_env is None else self._host_env
        token = source.get(self._api_token_env, "").strip()
        if not token:
            raise IndexServiceError("Index service token unavailable.", status_code=503)
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    "/v1/blast-radius",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    content=orjson.dumps({"target": target, "depth": depth, "min_confidence": min_confidence}),
                )
        except httpx.HTTPError as exc:
            raise IndexServiceError(
                f"Index service unreachable: {exc}",
                status_code=502,
                public_message="Index service unreachable.",
            ) from exc
        if resp.status_code != 200:
            raise IndexServiceError(
                f"Index service returned HTTP {resp.status_code}",
                status_code=resp.status_code if 400 <= resp.status_code < 600 else 502,
                public_message="Index blast-radius query failed.",
            )
        try:
            parsed = orjson.loads(resp.content)
        except orjson.JSONDecodeError as exc:
            raise IndexServiceError(
                "Index service returned invalid JSON.",
                status_code=502,
                public_message="Index service returned invalid JSON.",
            ) from exc
        if not isinstance(parsed, dict):
            raise IndexServiceError(
                "Index service returned non-object JSON.",
                status_code=502,
                public_message="Index service returned invalid JSON.",
            )
        return parsed


class _ManagedCircuitBreaker:
    """Operator-controllable wrapper around WaveCircuitBreaker preserving manual trip/reset state."""

    def __init__(self, inner: WaveCircuitBreaker | None = None) -> None:
        self._inner = inner or WaveCircuitBreaker()
        self._manual_open: bool = False
        self._reason: str | None = None
        self._updated_by: str | None = None
        self._updated_at: datetime | None = None

    @property
    def state(self) -> BreakerState:
        if self._manual_open:
            return "open"
        return self._inner.state

    def allow_dispatch(self) -> bool:
        if self._manual_open:
            return False
        return self._inner.allow_dispatch()

    def trip(self, *, actor: str, reason: str) -> dict[str, Any]:
        self._manual_open = True
        self._reason = reason
        self._updated_by = actor
        self._updated_at = datetime.now(UTC)
        return self.snapshot()

    def reset(self, *, actor: str, reason: str) -> dict[str, Any]:
        self._manual_open = False
        self._inner = WaveCircuitBreaker()
        self._reason = reason
        self._updated_by = actor
        self._updated_at = datetime.now(UTC)
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "manual_override": self._manual_open,
            "failure_rate": round(self._inner.failure_rate, 4),
            "reason": self._reason,
            "updated_by": self._updated_by,
            "updated_at": self._updated_at.isoformat() if self._updated_at else None,
        }


class _EventBroadcaster:
    """Bounded in-process SSE event fan-out for live operator notifications."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        message = {"event": event, "data": payload, "ts": datetime.now(UTC).isoformat()}
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(message)


def _orjson_response(payload: Any, *, status_code: int = 200) -> Response:
    return Response(
        content=orjson.dumps(payload),
        status_code=status_code,
        media_type="application/json",
    )


def _check_bearer_auth(request: Request, *, token_env: str, host_env: Mapping[str, str] | None) -> bool:
    source = os.environ if host_env is None else host_env
    expected = source.get(token_env, "").strip()
    if not expected:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    supplied = auth[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


async def _read_bounded_json(request: Request, *, max_bytes: int) -> dict[str, Any] | Response:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return _orjson_response({"error": "Request body exceeds maximum size."}, status_code=413)
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.strip():
        return {}
    try:
        parsed = orjson.loads(raw)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        return _orjson_response({"error": "Request body must be valid JSON."}, status_code=400)
    if not isinstance(parsed, dict):
        return _orjson_response({"error": "Request body must be a JSON object."}, status_code=400)
    return parsed


def _extract_actor(request: Request) -> str:
    raw = request.headers.get("x-factory-actor", "").strip()
    cleaned = "".join(ch for ch in raw if 32 <= ord(ch) < 127).strip()
    if not cleaned:
        return "console-operator"
    return cleaned[:120]


def _is_positive_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def _parse_ticket_id_path(request: Request) -> int:
    ticket_id = int(request.path_params["ticket_id"])
    if ticket_id < 1 or ticket_id > _MAX_BIGINT:
        raise ValueError("Invalid ticket_id.")
    return ticket_id


def _parse_int_query(value: str | None, *, default: int, minimum: int, maximum: int, name: str) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"Query parameter '{name}' must be an integer.") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"Query parameter '{name}' must be between {minimum} and {maximum}.")
    return parsed


def _parse_float_query(value: str | None, *, default: float, minimum: float, maximum: float, name: str) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"Query parameter '{name}' must be a number.") from exc
    if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
        raise ValueError(f"Query parameter '{name}' must be a finite number in [{minimum}, {maximum}].")
    return parsed


def _build_pr_url(repo: RepoRecord | None, pr_number: int | None, *, config: FactoryConfig | None = None) -> str | None:
    if repo is None or pr_number is None:
        return None
    base_host: str | None = None
    if config is not None:
        for cfg_repo in config.repositories:
            slug = f"{cfg_repo.owner.strip('/').lower()}/{cfg_repo.name.strip('/').lower()}"
            if slug == repo.slug.lower() and cfg_repo.api_base_url:
                parsed = urlparse(cfg_repo.api_base_url)
                if parsed.scheme in ("http", "https") and parsed.netloc:
                    host = parsed.netloc
                    if host == "api.github.com":
                        host = "github.com"
                    base_host = f"{parsed.scheme}://{host}"
                break
    if repo.forge == "github":
        origin = base_host or "https://github.com"
        return f"{origin}/{repo.slug}/pull/{pr_number}"
    if repo.forge == "gitlab":
        origin = base_host or "https://gitlab.com"
        return f"{origin}/{repo.slug}/-/merge_requests/{pr_number}"
    return None


def _serialize_repo(repo: RepoRecord) -> dict[str, Any]:
    return {
        "id": repo.id,
        "slug": repo.slug,
        "forge": repo.forge,
        "default_branch": repo.default_branch,
        "indexed_main_sha": repo.indexed_main_sha,
        "created_at": repo.created_at.isoformat(),
    }


def _serialize_ticket(
    ticket: TicketRecord,
    *,
    repos_by_id: Mapping[int, RepoRecord],
    config: FactoryConfig | None,
) -> dict[str, Any]:
    repo = repos_by_id.get(ticket.repo_id)
    return {
        "id": ticket.id,
        "repo_id": ticket.repo_id,
        "repo_slug": repo.slug if repo else f"repo-{ticket.repo_id}",
        "forge": repo.forge if repo else ticket.external_forge,
        "parent_ticket_id": ticket.parent_ticket_id,
        "external_forge": ticket.external_forge,
        "external_issue_id": ticket.external_issue_id,
        "title": ticket.title,
        "body": ticket.body,
        "mode": ticket.mode,
        "state": ticket.state,
        "branch_name": ticket.branch_name,
        "pr_number": ticket.pr_number,
        "pr_url": _build_pr_url(repo, ticket.pr_number, config=config),
        "exp_id": ticket.exp_id,
        "dlt_id": ticket.dlt_id,
        "base_commit_sha": ticket.base_commit_sha,
        "approved_contract_hash": ticket.approved_contract_hash,
        "approved_by": ticket.approved_by,
        "approved_at": ticket.approved_at.isoformat() if ticket.approved_at else None,
        "priority": ticket.priority,
        "attempts": ticket.attempts,
        "max_attempts": ticket.max_attempts,
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat(),
        "gate_passed_at": ticket.gate_passed_at.isoformat() if ticket.gate_passed_at else None,
        "merged_at": ticket.merged_at.isoformat() if ticket.merged_at else None,
        "missed_conflict": ticket.missed_conflict,
        "reverted": ticket.reverted,
    }


def _serialize_worker_run(run: WorkerRunRecord) -> dict[str, Any]:
    duration_seconds: float | None = None
    if run.finished_at is not None:
        duration_seconds = max(0.0, round((run.finished_at - run.started_at).total_seconds(), 2))
    return {
        "id": run.id,
        "ticket_id": run.ticket_id,
        "stage": run.stage,
        "provider": run.provider,
        "model": run.model,
        "harness": run.harness,
        "sandbox_name": run.sandbox_name,
        "exit_code": run.exit_code,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "total_tokens": (run.input_tokens or 0) + (run.output_tokens or 0),
        "patch_sha256": run.patch_sha256,
        "artifact_uri": run.artifact_uri,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "duration_seconds": duration_seconds,
    }


def _serialize_wave_batch(
    batch: WaveBatchRecord,
    *,
    tickets_by_id: Mapping[int, TicketRecord],
    repos_by_id: Mapping[int, RepoRecord],
) -> dict[str, Any]:
    repo = repos_by_id.get(batch.repo_id)
    members = []
    for tid in batch.ticket_ids:
        ticket = tickets_by_id.get(tid)
        members.append(
            {
                "ticket_id": tid,
                "title": ticket.title if ticket else f"Ticket #{tid}",
                "state": ticket.state if ticket else "unknown",
                "dlt_id": ticket.dlt_id if ticket else None,
                "pr_number": ticket.pr_number if ticket else None,
                "missed_conflict": ticket.missed_conflict if ticket else False,
            }
        )
    return {
        "id": batch.id,
        "repo_id": batch.repo_id,
        "repo_slug": repo.slug if repo else f"repo-{batch.repo_id}",
        "wave_branch": batch.wave_branch,
        "state": batch.state,
        "ticket_ids": list(batch.ticket_ids),
        "tickets": members,
        "created_at": batch.created_at.isoformat(),
        "merged_at": batch.merged_at.isoformat() if batch.merged_at else None,
    }


def _serialize_audit_event(event: AuditEventRecord) -> dict[str, Any]:
    return {
        "id": event.id,
        "ticket_id": event.ticket_id,
        "actor": event.actor,
        "event_type": event.event_type,
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }


def _serialize_sanitized_config(
    config: FactoryConfig,
    *,
    github_enabled: bool,
    gitlab_enabled: bool,
    index_enabled: bool,
) -> dict[str, Any]:
    """Serialize factory.yaml metadata strictly with env-var names and zero secret values."""
    return {
        "schema_version": config.schema_version,
        "name": config.name,
        "worker_defaults": {
            "harness": config.worker_defaults.harness,
            "runner": config.worker_defaults.runner,
        },
        "secret_env_names": list(config.secrets),
        "repositories": [
            {
                "owner": repo.owner,
                "name": repo.name,
                "slug": f"{repo.owner}/{repo.name}",
                "forge": repo.forge,
                "token_env": repo.token_env,
                "webhook_secret_env": repo.webhook_secret_env,
                "api_base_url": repo.api_base_url,
            }
            for repo in config.repositories
        ],
        "network_policy": {
            "allow_egress_hosts": list(config.network_policy.allow_egress_hosts),
        },
        "x_eidos": {
            "base_ref": config.x_eidos.base_ref,
            "strict_drift": config.x_eidos.strict_drift,
            "fail_on_warnings": config.x_eidos.fail_on_warnings,
            "spec_approval": {
                "label": config.x_eidos.spec_approval.label,
                "command": config.x_eidos.spec_approval.command,
                "status_context": config.x_eidos.spec_approval.status_context,
                "hash_sections": list(config.x_eidos.spec_approval.hash_sections),
            },
            "protected_paths": list(config.x_eidos.protected_paths),
            "merge_policy": {
                "mode": config.x_eidos.merge_policy.mode,
                "wave_batch_size": config.x_eidos.merge_policy.wave_batch_size,
                "require_independent_review": config.x_eidos.merge_policy.require_independent_review,
            },
            "providers": {
                name: {
                    "api_key_env": pcfg.api_key_env,
                    "max_concurrent_runs": pcfg.max_concurrent_runs,
                    "backoff_max_retries": pcfg.backoff_max_retries,
                }
                for name, pcfg in sorted(config.x_eidos.providers.items())
            },
            "runners": {
                "default_timeout_seconds": config.x_eidos.runners.default_timeout_seconds,
                "max_turns_per_stage": config.x_eidos.runners.max_turns_per_stage,
                "prebaked_image": config.x_eidos.runners.prebaked_image,
            },
            "temporal": {
                "address": config.x_eidos.temporal.address,
                "namespace": config.x_eidos.temporal.namespace,
                "task_queue": config.x_eidos.temporal.task_queue,
            },
        },
        "integrations": {
            "github_enabled": github_enabled,
            "gitlab_enabled": gitlab_enabled,
            "index_enabled": index_enabled,
        },
    }


def build_lock_contention_graph(
    locks: Sequence[DeltaLockRecord],
    tickets_by_id: Mapping[int, TicketRecord],
) -> dict[str, Any]:
    """Compute active lock ledger, blocking dependency edges, and hot-entity rankings."""
    held_by_scope: dict[tuple[int, str], list[DeltaLockRecord]] = {}
    entity_stats: dict[tuple[int, str], dict[str, Any]] = {}
    ticket_roles: dict[int, set[str]] = {}
    serialized_locks: list[dict[str, Any]] = []

    for lock in locks:
        ticket = tickets_by_id.get(lock.ticket_id)
        serialized_locks.append(
            {
                "repo_id": lock.repo_id,
                "ticket_id": lock.ticket_id,
                "ticket_title": ticket.title if ticket else f"Ticket #{lock.ticket_id}",
                "ticket_state": ticket.state if ticket else "unknown",
                "dlt_id": ticket.dlt_id if ticket else None,
                "pr_number": ticket.pr_number if ticket else None,
                "scope_kind": lock.scope_kind,
                "scope_key": lock.scope_key,
                "operation": lock.operation,
                "lock_state": lock.lock_state,
                "updated_at": lock.updated_at.isoformat(),
            }
        )
        if lock.lock_state == "held":
            held_by_scope.setdefault((lock.repo_id, lock.scope_key), []).append(lock)
            ticket_roles.setdefault(lock.ticket_id, set()).add("holding")
        else:
            ticket_roles.setdefault(lock.ticket_id, set()).add("waiting")

        stat = entity_stats.setdefault(
            (lock.repo_id, lock.scope_key),
            {
                "repo_id": lock.repo_id,
                "scope_key": lock.scope_key,
                "scope_kind": lock.scope_kind,
                "held_count": 0,
                "waiting_count": 0,
                "ticket_ids": set(),
            },
        )
        if lock.lock_state == "held":
            stat["held_count"] += 1
        else:
            stat["waiting_count"] += 1
        stat["ticket_ids"].add(lock.ticket_id)

    blocking_edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[int, int, str]] = set()
    for lock in locks:
        if lock.lock_state != "declared":
            continue
        for holder in held_by_scope.get((lock.repo_id, lock.scope_key), ()):
            if holder.ticket_id == lock.ticket_id:
                continue
            if not locks_conflict(holder.operation, lock.operation):
                continue
            edge_key = (lock.ticket_id, holder.ticket_id, lock.scope_key)
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            ticket_roles.setdefault(holder.ticket_id, set()).add("blocker")
            blocking_edges.append(
                {
                    "repo_id": lock.repo_id,
                    "blocked_ticket_id": lock.ticket_id,
                    "blocking_ticket_id": holder.ticket_id,
                    "scope_key": lock.scope_key,
                    "scope_kind": lock.scope_kind,
                    "blocked_operation": lock.operation,
                    "blocking_operation": holder.operation,
                }
            )

    nodes: list[dict[str, Any]] = []
    for tid in sorted(ticket_roles):
        roles = ticket_roles[tid]
        if "blocker" in roles and "waiting" in roles:
            role = "both"
        elif "blocker" in roles:
            role = "blocker"
        elif "waiting" in roles:
            role = "waiting"
        else:
            role = "holding"
        ticket = tickets_by_id.get(tid)
        nodes.append(
            {
                "ticket_id": tid,
                "title": ticket.title if ticket else f"Ticket #{tid}",
                "state": ticket.state if ticket else "unknown",
                "mode": ticket.mode if ticket else "planned",
                "dlt_id": ticket.dlt_id if ticket else None,
                "pr_number": ticket.pr_number if ticket else None,
                "role": role,
            }
        )

    hot_entities_list: list[dict[str, Any]] = [
        {
            "repo_id": int(item["repo_id"]),
            "scope_key": str(item["scope_key"]),
            "scope_kind": str(item["scope_kind"]),
            "held_count": int(item["held_count"]),
            "waiting_count": int(item["waiting_count"]),
            "total_count": int(item["held_count"]) + int(item["waiting_count"]),
            "ticket_ids": sorted(item["ticket_ids"]),
        }
        for item in entity_stats.values()
    ]
    hot_entities = sorted(
        hot_entities_list,
        key=lambda row: (
            -int(row["waiting_count"]),
            -int(row["total_count"]),
            int(row["repo_id"]),
            str(row["scope_key"]),
        ),
    )

    return {
        "locks": serialized_locks,
        "nodes": nodes,
        "blocking_edges": blocking_edges,
        "hot_entities": hot_entities,
        "summary": {
            "active_lock_count": len(serialized_locks),
            "held_count": sum(1 for item in serialized_locks if item["lock_state"] == "held"),
            "waiting_count": sum(1 for item in serialized_locks if item["lock_state"] == "declared"),
            "blocking_edge_count": len(blocking_edges),
        },
    }


def create_console_api_app(
    *,
    store: FactoryStateStore,
    controller: ConsoleWorkflowController,
    config: FactoryConfig,
    github_broker: ForgeBroker | None = None,
    gitlab_broker: ForgeBroker | None = None,
    blast_radius_client: BlastRadiusClient | None = None,
    circuit_breaker: WaveCircuitBreaker | None = None,
    api_token_env: str = "FACTORY_API_TOKEN",
    max_body_bytes: int = DEFAULT_MAX_CONSOLE_BODY_BYTES,
    host_env: Mapping[str, str] | None = None,
    sse_heartbeat_seconds: float = 15.0,
    sse_max_events: int | None = None,
) -> Starlette:
    """Create the dedicated Bearer-authenticated Console Ops Starlette ASGI application."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")
    if sse_heartbeat_seconds <= 0.0:
        raise ValueError("sse_heartbeat_seconds must be > 0.")

    breaker = _ManagedCircuitBreaker(circuit_breaker)
    broadcaster = _EventBroadcaster()
    allowed_providers = frozenset(config.x_eidos.providers)

    async def _repos_map() -> dict[int, RepoRecord]:
        repos = await store.list_repos()
        return {repo.id: repo for repo in repos}

    async def _build_overview_payload(repo_id: int | None = None) -> dict[str, Any]:
        counts = await store.count_tickets_by_state(repo_id=repo_id)
        active_locks = await store.list_all_active_locks(repo_id=repo_id)
        waves = await store.list_wave_batches(repo_id=repo_id, limit=25)
        active_runs = await store.list_worker_runs(active_only=True, limit=500)
        repos = await store.list_repos()
        total_tickets = sum(counts.values())
        active_tickets = sum(counts.get(state, 0) for state in _ACTIVE_TICKET_STATES)

        provider_active: dict[str, int] = dict.fromkeys(config.x_eidos.providers, 0)
        for run in active_runs:
            provider_active[run.provider] = provider_active.get(run.provider, 0) + 1
        providers = [
            {
                "provider": name,
                "active_runs": provider_active.get(name, 0),
                "max_concurrent_runs": pcfg.max_concurrent_runs,
                "utilization": round(
                    min(1.0, provider_active.get(name, 0) / max(1, pcfg.max_concurrent_runs)),
                    4,
                ),
            }
            for name, pcfg in sorted(config.x_eidos.providers.items())
        ]
        active_waves = sum(1 for wb in waves if wb.state in ("assembling", "testing", "bisecting"))
        return {
            "factory_name": config.name,
            "repo_id": repo_id,
            "repos": [_serialize_repo(r) for r in repos],
            "total_tickets": total_tickets,
            "active_tickets": active_tickets,
            "awaiting_spec_approval": counts.get("awaiting_spec_approval", 0),
            "waiting_lock": counts.get("waiting_lock", 0),
            "merged_tickets": counts.get("merged", 0),
            "failed_tickets": counts.get("failed", 0),
            "funnel": [{"state": st, "count": counts.get(st, 0)} for st in ALL_TICKET_STATES],
            "active_locks": len(active_locks),
            "held_locks": sum(1 for lk in active_locks if lk.lock_state == "held"),
            "waiting_locks": sum(1 for lk in active_locks if lk.lock_state == "declared"),
            "active_waves": active_waves,
            "total_waves": len(waves),
            "providers": providers,
            "circuit_breaker": breaker.snapshot(),
            "generated_at": datetime.now(UTC).isoformat(),
        }

    async def _compute_readiness_payload(
        *,
        repo_id: int | None,
        current_concurrency: int,
        min_samples: int,
        min_merge_rate: float,
    ) -> dict[str, Any]:
        completed_or_dispatched = await store.list_recent_tickets_for_metrics(
            repo_id=repo_id,
            limit=max(min_samples, 1000),
        )
        run_totals = await store.summarize_worker_runs_by_ticket([t.id for t in completed_or_dispatched])
        samples: list[TicketMetricSample] = []
        for ticket in completed_or_dispatched:
            tokens, compute_seconds = run_totals.get(ticket.id, (0, 0.0))
            wave_latency: float | None = None
            if ticket.gate_passed_at is not None and ticket.merged_at is not None:
                delta = (ticket.merged_at - ticket.gate_passed_at).total_seconds()
                if delta >= 0.0:
                    wave_latency = delta
            samples.append(
                TicketMetricSample(
                    ticket_id=ticket.id,
                    merged=ticket.state == "merged",
                    missed_conflict=ticket.missed_conflict,
                    reverted=ticket.reverted if ticket.state == "merged" else False,
                    wave_latency_seconds=wave_latency,
                    total_tokens=tokens,
                    compute_seconds=compute_seconds,
                )
            )
        thresholds = RampThresholds(
            min_sample_size=min_samples,
            min_merge_success_rate=min_merge_rate,
        )
        decision = evaluate_ramp_gate(
            samples,
            current_concurrency=current_concurrency,
            thresholds=thresholds,
            circuit_breaker_open=breaker.state == "open",
        )
        return {
            "ladder": list(CONCURRENCY_RAMP_LADDER),
            "decision": asdict(decision),
            "thresholds": asdict(thresholds),
            "circuit_breaker": breaker.snapshot(),
        }

    async def healthz(_request: Request) -> Response:
        return _orjson_response(
            {
                "status": "ok",
                "service": "eidos-factory-console-api",
                "github_enabled": github_broker is not None,
                "gitlab_enabled": gitlab_broker is not None,
                "index_enabled": blast_radius_client is not None,
                "circuit_breaker_state": breaker.state,
            }
        )

    async def get_overview(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_repo = request.query_params.get("repo_id")
        try:
            repo_id = (
                _parse_int_query(raw_repo, default=0, minimum=1, maximum=_MAX_BIGINT, name="repo_id")
                if raw_repo
                else None
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        return _orjson_response(await _build_overview_payload(repo_id=repo_id))

    async def get_config(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        return _orjson_response(
            _serialize_sanitized_config(
                config,
                github_enabled=github_broker is not None,
                gitlab_enabled=gitlab_broker is not None,
                index_enabled=blast_radius_client is not None,
            )
        )

    async def get_readiness_metrics(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_repo = request.query_params.get("repo_id")
        try:
            repo_id = (
                _parse_int_query(raw_repo, default=0, minimum=1, maximum=_MAX_BIGINT, name="repo_id")
                if raw_repo
                else None
            )
            current_concurrency = _parse_int_query(
                request.query_params.get("current_concurrency"),
                default=5,
                minimum=5,
                maximum=1000,
                name="current_concurrency",
            )
            if current_concurrency not in CONCURRENCY_RAMP_LADDER:
                raise ValueError(f"current_concurrency must be one of {CONCURRENCY_RAMP_LADDER}.")
            min_samples = _parse_int_query(
                request.query_params.get("min_samples"),
                default=20,
                minimum=1,
                maximum=10_000,
                name="min_samples",
            )
            min_merge_rate = _parse_float_query(
                request.query_params.get("min_merge_rate"),
                default=0.75,
                minimum=0.01,
                maximum=1.0,
                name="min_merge_rate",
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        payload = await _compute_readiness_payload(
            repo_id=repo_id,
            current_concurrency=current_concurrency,
            min_samples=min_samples,
            min_merge_rate=min_merge_rate,
        )
        return _orjson_response(payload)

    async def list_tickets_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_repo = request.query_params.get("repo_id")
        raw_state = request.query_params.get("state")
        raw_mode = request.query_params.get("mode")
        query = request.query_params.get("q")
        try:
            repo_id = (
                _parse_int_query(raw_repo, default=0, minimum=1, maximum=_MAX_BIGINT, name="repo_id")
                if raw_repo
                else None
            )
            limit = _parse_int_query(
                request.query_params.get("limit"), default=200, minimum=1, maximum=2000, name="limit"
            )
            offset = _parse_int_query(
                request.query_params.get("offset"), default=0, minimum=0, maximum=1_000_000, name="offset"
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        state: TicketState | None = None
        if raw_state and raw_state.strip():
            if raw_state not in _VALID_STATES:
                return _orjson_response({"error": f"Invalid state filter: '{raw_state}'."}, status_code=400)
            state = cast(TicketState, raw_state)
        mode: TicketMode | None = None
        if raw_mode and raw_mode.strip():
            if raw_mode not in _VALID_MODES:
                return _orjson_response({"error": f"Invalid mode filter: '{raw_mode}'."}, status_code=400)
            mode = cast(TicketMode, raw_mode)

        items, total = await store.list_tickets(
            repo_id=repo_id,
            state=state,
            mode=mode,
            query=query,
            limit=limit,
            offset=offset,
        )
        repos_by_id = await _repos_map()
        active_locks = await store.list_all_active_locks(repo_id=repo_id)
        locks_by_ticket: dict[int, list[dict[str, Any]]] = {}
        for lk in active_locks:
            locks_by_ticket.setdefault(lk.ticket_id, []).append(
                {
                    "scope_kind": lk.scope_kind,
                    "scope_key": lk.scope_key,
                    "operation": lk.operation,
                    "lock_state": lk.lock_state,
                }
            )
        serialized = []
        for t in items:
            row = _serialize_ticket(t, repos_by_id=repos_by_id, config=config)
            row["active_locks"] = locks_by_ticket.get(t.id, [])
            serialized.append(row)
        return _orjson_response({"items": serialized, "total": total, "limit": limit, "offset": offset})

    async def create_ticket_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if not breaker.allow_dispatch():
            return _orjson_response(
                {"error": "Wave circuit breaker is open; reset breaker before dispatching new tickets."},
                status_code=503,
            )
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload

        repo_id = payload.get("repo_id", 1)
        raw_ticket_id = payload.get("ticket_id")
        title = payload.get("title")
        body = payload.get("body", "")
        mode = payload.get("mode", "planned")
        provider = payload.get("provider")
        model = payload.get("model")
        priority = payload.get("priority", 100)
        file_paths = payload.get("file_paths", [])
        parent_ticket_id = payload.get("parent_ticket_id")

        if not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT:
            return _orjson_response({"error": "'repo_id' must be a positive BIGINT."}, status_code=400)
        if raw_ticket_id is not None and (not _is_positive_int(raw_ticket_id) or raw_ticket_id > _MAX_BIGINT):
            return _orjson_response({"error": "'ticket_id' must be a positive BIGINT when specified."}, status_code=400)
        if parent_ticket_id is not None and (not _is_positive_int(parent_ticket_id) or parent_ticket_id > _MAX_BIGINT):
            return _orjson_response({"error": "'parent_ticket_id' must be a positive BIGINT."}, status_code=400)
        if not isinstance(title, str) or len(title) > _MAX_TITLE_LEN or not title.strip():
            return _orjson_response({"error": "'title' must be a non-empty string (<=300 chars)."}, status_code=400)
        if not isinstance(body, str) or len(body.encode("utf-8")) > _MAX_BODY_BYTES:
            return _orjson_response({"error": "'body' must be a string (<=64 KiB)."}, status_code=400)
        if not isinstance(mode, str) or mode not in _VALID_MODES:
            return _orjson_response({"error": "'mode' must be planned, direct, or exploration."}, status_code=400)
        if not isinstance(provider, str) or not provider.strip():
            return _orjson_response({"error": "'provider' must be a non-empty string."}, status_code=400)
        clean_provider = provider.strip()
        if not _PROVIDER_NAME_RE.fullmatch(clean_provider):
            return _orjson_response({"error": "'provider' must match [a-zA-Z0-9][a-zA-Z0-9_-]*."}, status_code=400)
        try:
            provider_task_queue(clean_provider)
        except ValueError:
            return _orjson_response({"error": "'provider' must contain alphanumeric characters."}, status_code=400)
        if allowed_providers and clean_provider not in allowed_providers:
            return _orjson_response({"error": f"Provider '{clean_provider}' is not configured."}, status_code=400)
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            return _orjson_response({"error": "'model' must be a non-empty string (<=200 chars)."}, status_code=400)
        if isinstance(priority, bool) or not isinstance(priority, int) or not (_MIN_INT32 <= priority <= _MAX_INT32):
            return _orjson_response({"error": "'priority' must be a 32-bit integer."}, status_code=400)
        if (
            not isinstance(file_paths, list)
            or len(file_paths) > _MAX_FILE_PATHS
            or not all(isinstance(p, str) for p in file_paths)
        ):
            return _orjson_response({"error": "'file_paths' must be a list of at most 200 strings."}, status_code=400)
        try:
            normalized_paths = tuple(_normalize_file_path(p) for p in file_paths if p.strip())
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)

        typed_mode: Literal["planned", "direct", "exploration"] = mode  # type: ignore[assignment]
        actor = _extract_actor(request)
        try:
            created = await store.create_ticket(
                repo_id=repo_id,
                title=title.strip(),
                body=body,
                mode=typed_mode,
                priority=priority,
                ticket_id=raw_ticket_id,
                parent_ticket_id=parent_ticket_id,
            )
        except KeyError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)

        workflow_id = f"ticket-{created.repo_id}-{created.id}"
        try:
            started_wf_id = await controller.start_ticket_workflow(
                workflow_id=workflow_id,
                repo_id=created.repo_id,
                ticket_id=created.id,
                mode=typed_mode,
                title=created.title,
                body=created.body,
                provider=clean_provider,
                model=model.strip(),
                priority=created.priority,
                file_paths=normalized_paths,
            )
        except ConsoleMutationError as exc:
            await store.update_ticket_state(created.id, "failed")
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)

        await store.append_audit_event(
            ticket_id=created.id,
            actor=actor,
            event_type="ticket_submitted",
            payload={
                "workflow_id": started_wf_id,
                "mode": typed_mode,
                "provider": clean_provider,
                "model": model.strip(),
                "file_paths": list(normalized_paths),
            },
        )
        repos_by_id = await _repos_map()
        broadcaster.publish("ticket_submitted", {"ticket_id": created.id, "workflow_id": started_wf_id, "actor": actor})
        return _orjson_response(
            {
                "ticket": _serialize_ticket(created, repos_by_id=repos_by_id, config=config),
                "workflow_id": started_wf_id,
            },
            status_code=202,
        )

    async def get_ticket_detail(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        ticket = await store.fetch_ticket(ticket_id)
        if ticket is None:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)
        repos_by_id = await _repos_map()
        runs = await store.list_worker_runs(ticket_id=ticket_id, limit=100)
        locks = await store.list_ticket_locks(ticket_id=ticket_id, active_only=False)
        children = await store.list_child_tickets(ticket_id)
        audit_items, _audit_total = await store.list_audit_events(ticket_id=ticket_id, limit=100)
        return _orjson_response(
            {
                "ticket": _serialize_ticket(ticket, repos_by_id=repos_by_id, config=config),
                "worker_runs": [_serialize_worker_run(r) for r in runs],
                "locks": [
                    {
                        "repo_id": lk.repo_id,
                        "ticket_id": lk.ticket_id,
                        "scope_kind": lk.scope_kind,
                        "scope_key": lk.scope_key,
                        "operation": lk.operation,
                        "lock_state": lk.lock_state,
                        "updated_at": lk.updated_at.isoformat(),
                    }
                    for lk in locks
                ],
                "children": [_serialize_ticket(c, repos_by_id=repos_by_id, config=config) for c in children],
                "audit_events": [_serialize_audit_event(ev) for ev in audit_items],
            }
        )

    async def approve_spec_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload

        raw_hash = payload.get("contract_hash")
        if not isinstance(raw_hash, str):
            return _orjson_response({"error": "'contract_hash' must be a 64-char hex SHA-256 string."}, status_code=400)
        normalized_hash = raw_hash.strip().lower()
        if not _HEX64_RE.fullmatch(normalized_hash):
            return _orjson_response({"error": "'contract_hash' must be a 64-char hex SHA-256 string."}, status_code=400)
        post_forge_status = payload.get("post_forge_status", True)
        if not isinstance(post_forge_status, bool):
            return _orjson_response({"error": "'post_forge_status' must be a boolean."}, status_code=400)

        ticket = await store.fetch_ticket(ticket_id)
        if ticket is None:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)
        if ticket.state != "awaiting_spec_approval":
            return _orjson_response(
                {"error": f"Ticket {ticket_id} is in state '{ticket.state}', not 'awaiting_spec_approval'."},
                status_code=409,
            )
        if ticket.pr_number is None:
            return _orjson_response(
                {"error": f"Ticket {ticket_id} has no attached Draft PR/MR number."},
                status_code=409,
            )
        expected_hash = (ticket.approved_contract_hash or "").strip().lower()
        if not _HEX64_RE.fullmatch(expected_hash):
            return _orjson_response(
                {"error": f"Ticket {ticket_id} has no valid Stage-1 contract hash recorded."},
                status_code=409,
            )
        if not hmac.compare_digest(normalized_hash.encode("utf-8"), expected_hash.encode("utf-8")):
            return _orjson_response(
                {"error": "Supplied contract_hash does not match the ticket's recorded Stage-1 contract hash."},
                status_code=409,
            )

        actor = _extract_actor(request)
        prior_approved_by = ticket.approved_by
        prior_approved_at = ticket.approved_at
        claimed = await store.claim_ticket_approval(
            ticket.id,
            expected_contract_hash=expected_hash,
            approved_by=actor,
        )
        if not claimed:
            return _orjson_response(
                {"error": f"Ticket {ticket_id} is no longer awaiting approval for this contract hash."},
                status_code=409,
            )
        try:
            await controller.signal_spec_approval(
                repo_id=ticket.repo_id,
                ticket_id=ticket.id,
                pr_number=ticket.pr_number,
                approver=actor,
                contract_hash=expected_hash,
                attempts=ticket.attempts,
            )
        except ConsoleMutationError as exc:
            await store.release_ticket_approval_claim(
                ticket.id,
                expected_approved_by=actor,
                restore_approved_by=prior_approved_by,
                restore_approved_at=prior_approved_at,
            )
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)

        forge_status_posted = False
        if post_forge_status and ticket.base_commit_sha:
            repo = await store.get_repo(ticket.repo_id)
            broker: ForgeBroker | None = None
            if repo is not None:
                broker = (
                    github_broker if repo.forge == "github" else (gitlab_broker if repo.forge == "gitlab" else None)
                )
            if broker is not None:
                try:
                    await broker.set_commit_status(
                        CommitStatusReport(
                            sha=ticket.base_commit_sha,
                            context=config.x_eidos.spec_approval.status_context,
                            state="success",
                            description=f"Approved by {actor} via Console ({expected_hash[:12]})",
                        )
                    )
                    forge_status_posted = True
                except ForgeBrokerError:
                    forge_status_posted = False

        await store.append_audit_event(
            ticket_id=ticket.id,
            actor=actor,
            event_type="spec_approved_via_console",
            payload={
                "pr_number": ticket.pr_number,
                "contract_hash": expected_hash,
                "forge_status_posted": forge_status_posted,
            },
        )
        updated = await store.fetch_ticket(ticket.id)
        repos_by_id = await _repos_map()
        broadcaster.publish("spec_approved", {"ticket_id": ticket.id, "actor": actor, "pr_number": ticket.pr_number})
        return _orjson_response(
            {
                "approved": True,
                "ticket": _serialize_ticket(updated or ticket, repos_by_id=repos_by_id, config=config),
                "forge_status_posted": forge_status_posted,
            },
            status_code=202,
        )

    async def cancel_ticket_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "")).strip()[:300]

        ticket = await store.fetch_ticket(ticket_id)
        if ticket is None:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)
        if ticket.state == "merged":
            return _orjson_response({"error": "Merged tickets cannot be cancelled."}, status_code=409)

        actor = _extract_actor(request)
        workflow_cancelled = await controller.cancel_ticket_workflow(
            repo_id=ticket.repo_id,
            ticket_id=ticket.id,
            attempts=ticket.attempts,
        )
        released = await store.release_locks(ticket.repo_id, ticket.id)
        await store.update_ticket_state(ticket.id, "cancelled")
        await store.append_audit_event(
            ticket_id=ticket.id,
            actor=actor,
            event_type="ticket_cancelled",
            payload={"reason": reason, "released_locks": released, "workflow_cancelled": workflow_cancelled},
        )
        updated = await store.fetch_ticket(ticket.id)
        repos_by_id = await _repos_map()
        broadcaster.publish("ticket_cancelled", {"ticket_id": ticket.id, "actor": actor})
        return _orjson_response(
            {
                "ticket": _serialize_ticket(updated or ticket, repos_by_id=repos_by_id, config=config),
                "released_locks": released,
                "workflow_cancelled": workflow_cancelled,
            }
        )

    async def retry_ticket_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if not breaker.allow_dispatch():
            return _orjson_response(
                {"error": "Wave circuit breaker is open; reset breaker before retrying tickets."},
                status_code=503,
            )
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload

        ticket = await store.fetch_ticket(ticket_id)
        if ticket is None:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)

        runs = await store.list_worker_runs(ticket_id=ticket_id, limit=1)
        default_provider = runs[0].provider if runs else next(iter(sorted(config.x_eidos.providers)), "anthropic")
        default_model = runs[0].model if runs else "claude-sonnet-4-6"
        raw_provider = payload.get("provider")
        raw_model = payload.get("model")
        if raw_provider is not None and not isinstance(raw_provider, str):
            return _orjson_response({"error": "'provider' must be a string."}, status_code=400)
        if raw_model is not None and not isinstance(raw_model, str):
            return _orjson_response({"error": "'model' must be a string."}, status_code=400)
        provider = raw_provider.strip() if isinstance(raw_provider, str) and raw_provider.strip() else default_provider
        model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else default_model
        if not _PROVIDER_NAME_RE.fullmatch(provider):
            return _orjson_response({"error": "'provider' must match [a-zA-Z0-9][a-zA-Z0-9_-]*."}, status_code=400)
        try:
            provider_task_queue(provider)
        except ValueError:
            return _orjson_response({"error": "'provider' must contain alphanumeric characters."}, status_code=400)
        if allowed_providers and provider not in allowed_providers:
            return _orjson_response({"error": f"Provider '{provider}' is not configured."}, status_code=400)
        if not model or len(model) > 200:
            return _orjson_response({"error": "'model' must be a non-empty string (<=200 chars)."}, status_code=400)

        try:
            retried = await store.retry_ticket(ticket_id)
        except KeyError:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=409)

        workflow_id = f"ticket-{retried.repo_id}-{retried.id}-attempt-{retried.attempts}"
        try:
            started_wf_id = await controller.start_ticket_workflow(
                workflow_id=workflow_id,
                repo_id=retried.repo_id,
                ticket_id=retried.id,
                mode=retried.mode,
                title=retried.title,
                body=retried.body,
                provider=provider,
                model=model,
                priority=retried.priority,
                file_paths=(),
            )
        except ConsoleMutationError as exc:
            await store.update_ticket_state(retried.id, "failed")
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)

        actor = _extract_actor(request)
        await store.append_audit_event(
            ticket_id=retried.id,
            actor=actor,
            event_type="ticket_retried",
            payload={"workflow_id": started_wf_id, "attempt": retried.attempts, "provider": provider, "model": model},
        )
        repos_by_id = await _repos_map()
        broadcaster.publish("ticket_retried", {"ticket_id": retried.id, "attempt": retried.attempts, "actor": actor})
        return _orjson_response(
            {
                "ticket": _serialize_ticket(retried, repos_by_id=repos_by_id, config=config),
                "workflow_id": started_wf_id,
            },
            status_code=202,
        )

    async def release_locks_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "")).strip()[:300]

        ticket = await store.fetch_ticket(ticket_id)
        if ticket is None:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)

        actor = _extract_actor(request)
        released = await store.release_locks(ticket.repo_id, ticket.id)
        await store.append_audit_event(
            ticket_id=ticket.id,
            actor=actor,
            event_type="locks_force_released",
            payload={"released_count": released, "reason": reason},
        )
        broadcaster.publish("locks_released", {"ticket_id": ticket.id, "released_count": released, "actor": actor})
        return _orjson_response({"ticket_id": ticket.id, "released_count": released})

    async def update_flags_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        try:
            ticket_id = _parse_ticket_id_path(request)
        except ValueError:
            return _orjson_response({"error": "Invalid ticket_id."}, status_code=400)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload

        missed_conflict = payload.get("missed_conflict")
        reverted = payload.get("reverted")
        if missed_conflict is None and reverted is None:
            return _orjson_response(
                {"error": "Provide at least one of 'missed_conflict' or 'reverted'."}, status_code=400
            )
        if missed_conflict is not None and not isinstance(missed_conflict, bool):
            return _orjson_response({"error": "'missed_conflict' must be a boolean."}, status_code=400)
        if reverted is not None and not isinstance(reverted, bool):
            return _orjson_response({"error": "'reverted' must be a boolean."}, status_code=400)

        try:
            updated = await store.update_ticket_flags(
                ticket_id,
                missed_conflict=missed_conflict,
                reverted=reverted,
            )
        except KeyError:
            return _orjson_response({"error": f"Ticket {ticket_id} not found."}, status_code=404)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)

        actor = _extract_actor(request)
        await store.append_audit_event(
            ticket_id=updated.id,
            actor=actor,
            event_type="ticket_flags_updated",
            payload={"missed_conflict": updated.missed_conflict, "reverted": updated.reverted},
        )
        repos_by_id = await _repos_map()
        broadcaster.publish("ticket_flags_updated", {"ticket_id": updated.id, "actor": actor})
        return _orjson_response({"ticket": _serialize_ticket(updated, repos_by_id=repos_by_id, config=config)})

    async def get_locks_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_repo = request.query_params.get("repo_id")
        try:
            repo_id = (
                _parse_int_query(raw_repo, default=0, minimum=1, maximum=_MAX_BIGINT, name="repo_id")
                if raw_repo
                else None
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        active_locks = await store.list_all_active_locks(repo_id=repo_id)
        referenced_ids = sorted({lk.ticket_id for lk in active_locks})
        tickets = await store.fetch_tickets_by_ids(referenced_ids)
        tickets_by_id = {t.id: t for t in tickets}
        return _orjson_response(build_lock_contention_graph(active_locks, tickets_by_id))

    async def get_waves_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_repo = request.query_params.get("repo_id")
        raw_state = request.query_params.get("state")
        try:
            repo_id = (
                _parse_int_query(raw_repo, default=0, minimum=1, maximum=_MAX_BIGINT, name="repo_id")
                if raw_repo
                else None
            )
            limit = _parse_int_query(
                request.query_params.get("limit"), default=50, minimum=1, maximum=200, name="limit"
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        wave_state: WaveBatchState | None = None
        if raw_state and raw_state.strip():
            if raw_state not in _VALID_WAVE_STATES:
                return _orjson_response({"error": f"Invalid wave state filter: '{raw_state}'."}, status_code=400)
            wave_state = cast(WaveBatchState, raw_state)
        batches = await store.list_wave_batches(repo_id=repo_id, state=wave_state, limit=limit)
        referenced_ids = sorted({tid for wb in batches for tid in wb.ticket_ids})
        tickets = await store.fetch_tickets_by_ids(referenced_ids)
        tickets_by_id = {t.id: t for t in tickets}
        repos_by_id = await _repos_map()
        return _orjson_response(
            {
                "items": [
                    _serialize_wave_batch(wb, tickets_by_id=tickets_by_id, repos_by_id=repos_by_id) for wb in batches
                ],
                "total": len(batches),
            }
        )

    async def post_blast_radius(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if blast_radius_client is None:
            return _orjson_response({"error": "Index blast-radius backend is not configured."}, status_code=503)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        target = payload.get("target")
        depth = payload.get("depth", 2)
        min_confidence = payload.get("min_confidence", "derived")
        repo_id = payload.get("repo_id", 1)
        if not isinstance(target, str) or not target.strip():
            return _orjson_response({"error": "'target' must be a non-empty string."}, status_code=400)
        if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1 or depth > 3:
            return _orjson_response({"error": "'depth' must be an integer between 1 and 3."}, status_code=400)
        if min_confidence not in ("observed", "derived", "inferred"):
            return _orjson_response(
                {"error": "'min_confidence' must be observed, derived, or inferred."}, status_code=400
            )
        if not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT:
            return _orjson_response({"error": "'repo_id' must be a positive BIGINT."}, status_code=400)
        try:
            result = await blast_radius_client.get_blast_radius(
                target.strip(),
                depth=depth,
                min_confidence=min_confidence,  # type: ignore[arg-type]
            )
        except IndexServiceError as exc:
            return _orjson_response({"error": exc.public_message}, status_code=exc.status_code)

        # Annotate active delta_locks that overlap with the target or impacted entities/paths
        active_locks = await store.list_all_active_locks(repo_id=repo_id)
        impacted_keys: set[str] = {target.strip()}
        for key in ("affected_entities", "entities", "dependents", "nodes", "impacted_files", "files"):
            raw_list = result.get(key)
            if isinstance(raw_list, list):
                for entry in raw_list:
                    if isinstance(entry, str):
                        impacted_keys.add(entry)
                    elif isinstance(entry, dict):
                        for field in ("id", "entity_id", "path", "target", "scope_key"):
                            val = entry.get(field)
                            if isinstance(val, str):
                                impacted_keys.add(val)
        collisions = [
            {
                "ticket_id": lk.ticket_id,
                "scope_kind": lk.scope_kind,
                "scope_key": lk.scope_key,
                "operation": lk.operation,
                "lock_state": lk.lock_state,
            }
            for lk in active_locks
            if lk.scope_key in impacted_keys
        ]
        return _orjson_response({"blast_radius": result, "lock_collisions": collisions})

    async def get_circuit_breaker(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        return _orjson_response(breaker.snapshot())

    async def trip_circuit_breaker(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "Manual operator trip")).strip()[:300] or "Manual operator trip"
        actor = _extract_actor(request)
        snap = breaker.trip(actor=actor, reason=reason)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="circuit_breaker_tripped",
            payload={"reason": reason},
        )
        broadcaster.publish("circuit_breaker_changed", snap)
        return _orjson_response(snap)

    async def reset_circuit_breaker(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "Manual operator reset")).strip()[:300] or "Manual operator reset"
        actor = _extract_actor(request)
        snap = breaker.reset(actor=actor, reason=reason)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="circuit_breaker_reset",
            payload={"reason": reason},
        )
        broadcaster.publish("circuit_breaker_changed", snap)
        return _orjson_response(snap)

    async def trigger_archive_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        repo_id = payload.get("repo_id", 1)
        keep_recent = payload.get("keep_recent", 15)
        if not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT:
            return _orjson_response({"error": "'repo_id' must be a positive BIGINT."}, status_code=400)
        if isinstance(keep_recent, bool) or not isinstance(keep_recent, int) or keep_recent < 1 or keep_recent > 500:
            return _orjson_response({"error": "'keep_recent' must be an integer between 1 and 500."}, status_code=400)

        repo = await store.get_repo(repo_id)
        if repo is not None:
            repo_slug = repo.slug
        elif repo_id == 1 and config.repositories and not (await store.list_repos()):
            primary = config.repositories[0]
            repo_slug = f"{primary.owner}/{primary.name}"
        else:
            return _orjson_response({"error": f"Repository {repo_id} not found."}, status_code=404)

        try:
            receipt = await controller.trigger_delta_archive(
                repo_id=repo_id,
                repo_slug=repo_slug,
                keep_recent=keep_recent,
            )
        except ConsoleMutationError as exc:
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)

        actor = _extract_actor(request)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="delta_archive_triggered",
            payload={
                "workflow_id": receipt.workflow_id,
                "repo_id": receipt.repo_id,
                "repo_slug": receipt.repo_slug,
                "keep_recent": receipt.keep_recent,
            },
        )
        broadcaster.publish("delta_archive_triggered", asdict(receipt))
        return _orjson_response(asdict(receipt), status_code=202)

    async def get_audit_events(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        raw_ticket = request.query_params.get("ticket_id")
        actor = request.query_params.get("actor")
        event_type = request.query_params.get("event_type")
        try:
            ticket_id = (
                _parse_int_query(raw_ticket, default=0, minimum=1, maximum=_MAX_BIGINT, name="ticket_id")
                if raw_ticket
                else None
            )
            limit = _parse_int_query(
                request.query_params.get("limit"), default=100, minimum=1, maximum=500, name="limit"
            )
            offset = _parse_int_query(
                request.query_params.get("offset"), default=0, minimum=0, maximum=1_000_000, name="offset"
            )
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        items, total = await store.list_audit_events(
            ticket_id=ticket_id,
            actor=actor,
            event_type=event_type,
            limit=limit,
            offset=offset,
        )
        return _orjson_response(
            {
                "items": [_serialize_audit_event(ev) for ev in items],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    async def events_stream(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)

        async def _generator() -> AsyncGenerator[bytes]:
            queue = broadcaster.subscribe()
            sent = 0
            try:
                initial = await _build_overview_payload()
                yield b"event: overview\ndata: " + orjson.dumps(initial) + b"\n\n"
                sent += 1
                while sse_max_events is None or sent < sse_max_events:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=sse_heartbeat_seconds)
                        event_name = str(msg.get("event", "update")).encode("utf-8")
                        yield b"event: " + event_name + b"\ndata: " + orjson.dumps(msg) + b"\n\n"
                        sent += 1
                    except TimeoutError:
                        yield b": keepalive\n\n"
                        if sse_max_events is not None:
                            sent += 1
            finally:
                broadcaster.unsubscribe(queue)

        return StreamingResponse(
            _generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/overview", get_overview, methods=["GET"]),
            Route("/v1/config", get_config, methods=["GET"]),
            Route("/v1/metrics/readiness", get_readiness_metrics, methods=["GET"]),
            Route("/v1/tickets", list_tickets_endpoint, methods=["GET"]),
            Route("/v1/tickets", create_ticket_endpoint, methods=["POST"]),
            Route("/v1/tickets/{ticket_id:int}", get_ticket_detail, methods=["GET"]),
            Route("/v1/tickets/{ticket_id:int}/approve-spec", approve_spec_endpoint, methods=["POST"]),
            Route("/v1/tickets/{ticket_id:int}/cancel", cancel_ticket_endpoint, methods=["POST"]),
            Route("/v1/tickets/{ticket_id:int}/retry", retry_ticket_endpoint, methods=["POST"]),
            Route("/v1/tickets/{ticket_id:int}/release-locks", release_locks_endpoint, methods=["POST"]),
            Route("/v1/tickets/{ticket_id:int}/flags", update_flags_endpoint, methods=["POST"]),
            Route("/v1/locks", get_locks_endpoint, methods=["GET"]),
            Route("/v1/waves", get_waves_endpoint, methods=["GET"]),
            Route("/v1/blast-radius", post_blast_radius, methods=["POST"]),
            Route("/v1/circuit-breaker", get_circuit_breaker, methods=["GET"]),
            Route("/v1/circuit-breaker/trip", trip_circuit_breaker, methods=["POST"]),
            Route("/v1/circuit-breaker/reset", reset_circuit_breaker, methods=["POST"]),
            Route("/v1/maintenance/archive", trigger_archive_endpoint, methods=["POST"]),
            Route("/v1/audit-events", get_audit_events, methods=["GET"]),
            Route("/v1/events/stream", events_stream, methods=["GET"]),
        ]
    )
