"""Ticket submission and verified approval dispatch layer for the intake service."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from factory_core.contracts.workflows import (
    APPROVE_SPEC_SIGNAL_NAME,
    SINGLE_PR_WORKFLOW_NAME,
    SpecApprovalSignal,
    TicketWorkflowInput,
    WorkflowMode,
)
from factory_core.db.repository import FactoryStateStore
from factory_core.forge_broker import ApprovalEvidence, PRClosedEvent

DEFAULT_MAX_WEBHOOK_BYTES = 1024 * 1024
DEFAULT_MAX_TICKET_BYTES = 256 * 1024
_WORKFLOW_ID_RE = re.compile(r"\Aticket-(\d+)-(\d+)(?:-attempt-\d+)?\Z")


@dataclass(frozen=True, slots=True)
class TicketSubmission:
    """Validated request payload accepted by POST /v1/tickets."""

    repo_id: int
    ticket_id: int
    title: str
    body: str
    mode: WorkflowMode
    provider: str
    model: str
    priority: int = 100
    file_paths: tuple[str, ...] = ()
    domain_tag: str | None = None
    labels: tuple[str, ...] = ()
    agent_overrides: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class DispatchReceipt:
    """Workflow start receipt returned by TicketDispatcher.submit_ticket."""

    ticket_id: int
    workflow_id: str
    mode: WorkflowMode


class DuplicateTicketError(RuntimeError):
    """Raised when a workflow for (repo_id, ticket_id) already exists."""


class DispatchUnavailableError(RuntimeError):
    """Raised when the workflow orchestrator is temporarily unreachable."""


class CircuitBreakerOpenError(DispatchUnavailableError):
    """Raised when the persisted wave/dispatch circuit breaker is open."""


class ApprovalTargetResolver(Protocol):
    """Resolves a verified PR/MR approval event into the waiting Temporal workflow and contract hash."""

    async def resolve(
        self,
        evidence: ApprovalEvidence,
    ) -> tuple[str, str] | None:
        """Return (workflow_id, approved_contract_hash) or None if no waiting workflow matches."""
        ...


class StoreApprovalResolver:
    """Resolves PR/MR approval events against FactoryStateStore scoped strictly by forge -> repo_id."""

    def __init__(
        self,
        store: FactoryStateStore,
        *,
        repo_ids_by_forge: Mapping[Literal["github", "gitlab"], int],
    ) -> None:
        self._store = store
        self._repo_ids_by_forge: dict[Literal["github", "gitlab"], int] = dict(repo_ids_by_forge)

    async def resolve(self, evidence: ApprovalEvidence) -> tuple[str, str] | None:
        repo_id = self._repo_ids_by_forge.get(evidence.forge)
        if repo_id is None:
            if evidence.repo_slug:
                matched = await self._store.get_repo_by_forge_slug(evidence.forge, evidence.repo_slug)
                if matched is None or not matched.enabled:
                    return None
                repo_id = matched.id
            else:
                enabled_repos = [r for r in await self._store.list_repos() if r.enabled and r.forge == evidence.forge]
                if len(enabled_repos) != 1:
                    return None
                repo_id = enabled_repos[0].id
        found = await self._store.find_waiting_ticket_by_pr(
            repo_id,
            evidence.pr_number,
            head_sha=evidence.head_sha,
        )
        if found is None:
            return None
        ticket_id, contract_hash = found
        ticket = await self._store.fetch_ticket(ticket_id)
        attempts = ticket.attempts if ticket is not None else 0
        workflow_id = (
            f"ticket-{repo_id}-{ticket_id}-attempt-{attempts}" if attempts > 0 else f"ticket-{repo_id}-{ticket_id}"
        )
        return (workflow_id, contract_hash)


class TicketDispatcher(Protocol):
    """Starts ticket workflows, delivers verified Option 1 approval signals, and handles PR close/merge."""

    async def submit_ticket(self, submission: TicketSubmission) -> DispatchReceipt: ...

    async def signal_approval(self, evidence: ApprovalEvidence) -> bool: ...

    async def handle_pr_closed(self, event: PRClosedEvent) -> list[int]: ...


class TemporalTicketDispatcher:
    """TicketDispatcher backed by temporalio.client.Client and FactoryStateStore."""

    def __init__(
        self,
        client: Any,
        *,
        base_queue: str = "eidos-factory",
        approval_resolver: ApprovalTargetResolver | None = None,
        state_store: FactoryStateStore | None = None,
        repo_ids_by_forge: Mapping[Literal["github", "gitlab"], int] | None = None,
        reviewer_provider: str | None = None,
    ) -> None:
        self._client = client
        self._base_queue = base_queue
        self._approval_resolver = approval_resolver
        self._state_store = state_store
        self._repo_ids_by_forge: dict[Literal["github", "gitlab"], int] = dict(repo_ids_by_forge or {})
        self._reviewer_provider = reviewer_provider

    async def submit_ticket(self, submission: TicketSubmission) -> DispatchReceipt:
        workflow_id = f"ticket-{submission.repo_id}-{submission.ticket_id}"
        if self._state_store is not None:
            if not await self._state_store.is_dispatch_allowed():
                raise CircuitBreakerOpenError(
                    "Wave circuit breaker is open; reset breaker before submitting new tickets."
                )
            ticket_rec = await self._state_store.upsert_ticket(
                submission.ticket_id,
                repo_id=submission.repo_id,
                title=submission.title,
                body=submission.body,
                mode=submission.mode,
                state="queued",
                priority=submission.priority,
            )
            if ticket_rec.repo_id != submission.repo_id:
                raise DuplicateTicketError(
                    f"Ticket ID {submission.ticket_id} already belongs to repo_id={ticket_rec.repo_id}."
                )
        wf_input = TicketWorkflowInput(
            repo_id=submission.repo_id,
            ticket_id=submission.ticket_id,
            mode=submission.mode,
            title=submission.title,
            body=submission.body,
            priority=submission.priority,
            provider=submission.provider,
            model=submission.model,
            base_queue=self._base_queue,
            file_paths=submission.file_paths,
            reviewer_provider=self._reviewer_provider,
            domain_tag=submission.domain_tag,
            labels=submission.labels,
            agent_overrides=submission.agent_overrides,
        )
        try:
            await self._client.start_workflow(
                SINGLE_PR_WORKFLOW_NAME,
                wf_input,
                id=workflow_id,
                task_queue=self._base_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError as exc:
            raise DuplicateTicketError(f"Ticket workflow '{workflow_id}' already exists.") from exc
        except RPCError as exc:
            raise DispatchUnavailableError("Temporal orchestrator unavailable.") from exc
        return DispatchReceipt(ticket_id=submission.ticket_id, workflow_id=workflow_id, mode=submission.mode)

    async def signal_approval(self, evidence: ApprovalEvidence) -> bool:
        if self._approval_resolver is None:
            return False
        resolved = await self._approval_resolver.resolve(evidence)
        if resolved is None:
            return False
        workflow_id, contract_hash = resolved
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            await handle.signal(
                APPROVE_SPEC_SIGNAL_NAME,
                SpecApprovalSignal(
                    approver=evidence.approver,
                    contract_hash=contract_hash,
                    pr_number=evidence.pr_number,
                ),
            )
        except RPCError as exc:
            if exc.status in (RPCStatusCode.NOT_FOUND, RPCStatusCode.FAILED_PRECONDITION):
                return False
            raise DispatchUnavailableError("Temporal orchestrator unavailable.") from exc
        if self._state_store is not None:
            match = _WORKFLOW_ID_RE.fullmatch(workflow_id)
            if match is not None:
                ticket_id = int(match.group(2))
                await self._state_store.record_ticket_approval(
                    ticket_id,
                    approved_contract_hash=contract_hash,
                    approved_by=evidence.approver,
                )
                await self._state_store.append_audit_event(
                    ticket_id=ticket_id,
                    actor=f"webhook:{evidence.forge}:{evidence.approver}",
                    event_type="spec_approved",
                    payload={
                        "pr_number": evidence.pr_number,
                        "trigger": evidence.trigger,
                        "contract_hash": contract_hash,
                    },
                )
        return True

    async def handle_pr_closed(self, event: PRClosedEvent) -> list[int]:
        if self._state_store is None:
            return []
        repo_id = self._repo_ids_by_forge.get(event.forge)
        if repo_id is None:
            if event.repo_slug:
                matched = await self._state_store.get_repo_by_forge_slug(event.forge, event.repo_slug)
                if matched is None or not matched.enabled:
                    return []
                repo_id = matched.id
            else:
                enabled_repos = [
                    r for r in await self._state_store.list_repos() if r.enabled and r.forge == event.forge
                ]
                if len(enabled_repos) != 1:
                    return []
                repo_id = enabled_repos[0].id
        released_ticket_ids = await self._state_store.record_ticket_pr_closed(
            repo_id,
            event.pr_number,
            merged=event.merged,
        )
        for tid in released_ticket_ids:
            await self._state_store.append_audit_event(
                ticket_id=tid,
                actor=f"webhook:{event.forge}",
                event_type="pr_merged" if event.merged else "pr_closed",
                payload={"pr_number": event.pr_number, "merged": event.merged, "branch": event.branch},
            )
        return released_ticket_ids


__all__ = [
    "DEFAULT_MAX_TICKET_BYTES",
    "DEFAULT_MAX_WEBHOOK_BYTES",
    "ApprovalTargetResolver",
    "CircuitBreakerOpenError",
    "DispatchReceipt",
    "DispatchUnavailableError",
    "DuplicateTicketError",
    "StoreApprovalResolver",
    "TemporalTicketDispatcher",
    "TicketDispatcher",
    "TicketSubmission",
]
