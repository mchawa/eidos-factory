"""Temporal workflow controller and blast-radius clients for the Console Ops API."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import anyio
import httpx
import orjson
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from factory_core.contracts.index import BlastConfidence, IndexServiceError, validate_index_service_url
from factory_core.contracts.workflows import (
    APPROVE_SPEC_SIGNAL_NAME,
    DELTA_ARCHIVE_WORKFLOW_NAME,
    SINGLE_PR_WORKFLOW_NAME,
    WAVE_MERGE_WORKFLOW_NAME,
    DeltaArchiveInput,
    SpecApprovalSignal,
    TicketWorkflowInput,
    WaveMergeInput,
    WorkflowMode,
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


@dataclass(frozen=True, slots=True)
class WaveTriggerReceipt:
    """Receipt returned when starting WaveMergeWorkflow."""

    workflow_id: str
    repo_id: int
    repo_slug: str
    wave_prefix: str
    max_batch_size: int
    check_baseline: bool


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
        domain_tag: str | None = None,
        labels: tuple[str, ...] = (),
        agent_overrides: tuple[tuple[str, int], ...] = (),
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

    async def trigger_wave_merge(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str = "eidos/wave",
        max_batch_size: int = 15,
        check_baseline: bool = True,
    ) -> WaveTriggerReceipt:
        """Start a WaveMergeWorkflow run."""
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
        domain_tag: str | None = None,
        labels: tuple[str, ...] = (),
        agent_overrides: tuple[tuple[str, int], ...] = (),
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
            domain_tag=domain_tag,
            labels=labels,
            agent_overrides=agent_overrides,
        )
        try:
            await self._client.start_workflow(
                SINGLE_PR_WORKFLOW_NAME,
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
                APPROVE_SPEC_SIGNAL_NAME,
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
                DELTA_ARCHIVE_WORKFLOW_NAME,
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

    async def trigger_wave_merge(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str = "eidos/wave",
        max_batch_size: int = 15,
        check_baseline: bool = True,
    ) -> WaveTriggerReceipt:
        workflow_id = f"wave-merge-{repo_id}"
        try:
            await self._client.start_workflow(
                WAVE_MERGE_WORKFLOW_NAME,
                WaveMergeInput(
                    repo_id=repo_id,
                    repo_slug=repo_slug,
                    wave_prefix=wave_prefix,
                    max_batch_size=max_batch_size,
                    check_baseline=check_baseline,
                ),
                id=workflow_id,
                task_queue=self._base_queue,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
        except WorkflowAlreadyStartedError as exc:
            raise ConsoleMutationError(
                f"A WaveMergeWorkflow ({workflow_id}) is already running for repository #{repo_id}.",
                status_code=409,
            ) from exc
        except RPCError as exc:
            raise ConsoleMutationError("Temporal orchestrator unavailable.", status_code=503) from exc
        return WaveTriggerReceipt(
            workflow_id=workflow_id,
            repo_id=repo_id,
            repo_slug=repo_slug,
            wave_prefix=wave_prefix,
            max_batch_size=max_batch_size,
            check_baseline=check_baseline,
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


class SyncBlastRadiusProvider(Protocol):
    """Structural protocol for synchronous local index providers (e.g. ReadOnlyIndexService)."""

    def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]: ...


class LocalBlastRadiusClient:
    """BlastRadiusClient executing a synchronous local index provider in a worker thread."""

    def __init__(self, service: SyncBlastRadiusProvider) -> None:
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


class IndexOnlyConsoleController:
    """Temporal-free ConsoleWorkflowController for Remote Index Only deployments (rejects workflow ops with 503)."""

    _MSG = "Factory is running in Remote Index Only mode (Temporal workflows are disabled)."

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
        domain_tag: str | None = None,
        labels: tuple[str, ...] = (),
        agent_overrides: tuple[tuple[str, int], ...] = (),
    ) -> str:
        raise ConsoleMutationError(self._MSG, status_code=503)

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
        raise ConsoleMutationError(self._MSG, status_code=503)

    async def cancel_ticket_workflow(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        attempts: int = 0,
    ) -> bool:
        raise ConsoleMutationError(self._MSG, status_code=503)

    async def trigger_delta_archive(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        keep_recent: int,
    ) -> ArchiveTriggerReceipt:
        raise ConsoleMutationError(self._MSG, status_code=503)

    async def trigger_wave_merge(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str = "eidos/wave",
        max_batch_size: int = 15,
        check_baseline: bool = True,
    ) -> WaveTriggerReceipt:
        raise ConsoleMutationError(self._MSG, status_code=503)


class IndexAdminClient(Protocol):
    """Control-plane client syncing sanitized repo/index config and triggering rebuilds on DB-free index-service."""

    async def get_admin_config(self) -> dict[str, Any]:
        """Fetch sanitized active config and live repo/embedding status from GET /v1/admin/config."""
        ...

    async def push_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Push sanitized repo/index config (env-var refs only) to PUT /v1/admin/config."""
        ...

    async def trigger_rebuild(
        self,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
        wait: bool = False,
    ) -> dict[str, Any]:
        """Trigger a snapshot rebuild via POST /v1/repos/{repo_id}/index-snapshot/rebuild."""
        ...


class HttpIndexAdminClient:
    """IndexAdminClient talking to DB-free CNT-FACTORY-INDEX-SERVICE using FACTORY_API_TOKEN."""

    def __init__(
        self,
        base_url: str,
        *,
        api_token_env: str = "FACTORY_API_TOKEN",
        host_env: Mapping[str, str] | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = validate_index_service_url(base_url)
        self._api_token_env = api_token_env
        self._host_env = host_env
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def _resolve_token(self) -> str:
        source = os.environ if self._host_env is None else self._host_env
        token = source.get(self._api_token_env, "").strip()
        if not token:
            raise IndexServiceError("Index service admin token unavailable.", status_code=503)
        return token

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = self._resolve_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        content: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            content = orjson.dumps(dict(payload))
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = await client.request(method, path, headers=headers, content=content)
        except httpx.HTTPError as exc:
            raise IndexServiceError(
                f"Index service unreachable: {exc}",
                status_code=502,
                public_message="Index service unreachable.",
            ) from exc

        if not (200 <= resp.status_code < 300):
            detail = ""
            try:
                err_obj = orjson.loads(resp.content)
                if isinstance(err_obj, dict) and isinstance(err_obj.get("error"), str):
                    detail = err_obj["error"]
            except orjson.JSONDecodeError:
                detail = ""
            raise IndexServiceError(
                detail or f"Index service returned HTTP {resp.status_code}.",
                status_code=resp.status_code if 400 <= resp.status_code < 600 else 502,
                public_message=detail or f"Index service returned HTTP {resp.status_code}.",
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

    async def get_admin_config(self) -> dict[str, Any]:
        return await self._request_json("GET", "/v1/admin/config")

    async def push_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return await self._request_json("PUT", "/v1/admin/config", payload=payload)

    async def trigger_rebuild(
        self,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
        wait: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"wait": bool(wait)}
        if sha is not None:
            body["sha"] = sha
        if branch is not None:
            body["branch"] = branch
        return await self._request_json("POST", f"/v1/repos/{repo_id}/index-snapshot/rebuild", payload=body)
