"""Starlette ASGI intake server for bearer-authenticated tickets and GitHub/GitLab webhooks."""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from eidos_factory.db.repository import FactoryStateStore
from eidos_factory.forge_broker import (
    ApprovalEvidence,
    ForgeBroker,
    ForgeBrokerError,
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    PRClosedEvent,
)
from eidos_factory.scheduler.locks import _normalize_file_path
from eidos_factory.workflows import (
    SinglePRTicketWorkflow,
    SpecApprovalSignal,
    TicketWorkflowInput,
    WorkflowMode,
    provider_task_queue,
)

DEFAULT_MAX_WEBHOOK_BYTES = 1024 * 1024
DEFAULT_MAX_TICKET_BYTES = 256 * 1024
_MAX_TITLE_LEN = 300
_MAX_BODY_BYTES = 64 * 1024
_MAX_FILE_PATHS = 200
_MAX_BIGINT = (1 << 63) - 1
_MIN_INT32 = -(1 << 31)
_MAX_INT32 = (1 << 31) - 1
_PROVIDER_NAME_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_-]*\Z")
_WORKFLOW_ID_RE = re.compile(r"\Aticket-(\d+)-(\d+)(?:-attempt-\d+)?\Z")
_VALID_MODES: frozenset[str] = frozenset({"planned", "direct", "exploration"})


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
            return None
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
        )
        try:
            await self._client.start_workflow(
                SinglePRTicketWorkflow.run,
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
                SinglePRTicketWorkflow.approve_spec,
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
            return []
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


async def _read_bounded_body(request: Request, *, max_bytes: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _is_positive_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def create_intake_app(
    *,
    dispatcher: TicketDispatcher,
    github_broker: ForgeBroker | None = None,
    gitlab_broker: ForgeBroker | None = None,
    api_token_env: str = "FACTORY_API_TOKEN",
    approval_label: str = "spec:approved",
    approval_command: str = "/approve-spec",
    allowed_providers: frozenset[str] | None = None,
    max_webhook_bytes: int = DEFAULT_MAX_WEBHOOK_BYTES,
    max_ticket_bytes: int = DEFAULT_MAX_TICKET_BYTES,
    host_env: Mapping[str, str] | None = None,
) -> Starlette:
    """Create the ASGI intake server for ticket submission and GitHub/GitLab approval webhooks."""
    if max_webhook_bytes < 1 or max_ticket_bytes < 1:
        raise ValueError("max_webhook_bytes and max_ticket_bytes must be >= 1.")

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "eidos-factory-intake",
                "github_enabled": github_broker is not None,
                "gitlab_enabled": gitlab_broker is not None,
            }
        )

    async def submit_ticket(request: Request) -> JSONResponse:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        raw_body = await _read_bounded_body(request, max_bytes=max_ticket_bytes)
        if raw_body is None:
            return JSONResponse({"error": "Ticket payload exceeds maximum size."}, status_code=413)
        try:
            payload = orjson.loads(raw_body)
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            return JSONResponse({"error": "Request body must be valid JSON."}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)

        repo_id = payload.get("repo_id", 1)
        ticket_id = payload.get("ticket_id")
        title = payload.get("title")
        body = payload.get("body", "")
        mode = payload.get("mode", "planned")
        provider = payload.get("provider")
        model = payload.get("model")
        priority = payload.get("priority", 100)
        file_paths = payload.get("file_paths", [])

        if (
            not _is_positive_int(repo_id)
            or not _is_positive_int(ticket_id)
            or repo_id > _MAX_BIGINT
            or ticket_id > _MAX_BIGINT
        ):
            return JSONResponse({"error": "'repo_id' and 'ticket_id' must be positive BIGINT values."}, status_code=400)
        if not isinstance(title, str) or len(title) > _MAX_TITLE_LEN or not title.strip():
            return JSONResponse({"error": "'title' must be a non-empty string (<=300 chars)."}, status_code=400)
        if not isinstance(body, str) or len(body.encode("utf-8")) > _MAX_BODY_BYTES:
            return JSONResponse({"error": "'body' must be a string (<=64 KiB)."}, status_code=400)
        if not isinstance(mode, str) or mode not in _VALID_MODES:
            return JSONResponse({"error": "'mode' must be planned, direct, or exploration."}, status_code=400)
        if not isinstance(provider, str) or not provider.strip():
            return JSONResponse({"error": "'provider' must be a non-empty string."}, status_code=400)
        clean_provider = provider.strip()
        if not _PROVIDER_NAME_RE.fullmatch(clean_provider):
            return JSONResponse({"error": "'provider' must match [a-zA-Z0-9][a-zA-Z0-9_-]*."}, status_code=400)
        try:
            provider_task_queue(clean_provider)
        except ValueError:
            return JSONResponse({"error": "'provider' must contain alphanumeric characters."}, status_code=400)
        if allowed_providers is not None and clean_provider not in allowed_providers:
            return JSONResponse({"error": f"Provider '{clean_provider}' is not configured."}, status_code=400)
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            return JSONResponse({"error": "'model' must be a non-empty string (<=200 chars)."}, status_code=400)
        if isinstance(priority, bool) or not isinstance(priority, int) or not (_MIN_INT32 <= priority <= _MAX_INT32):
            return JSONResponse({"error": "'priority' must be a 32-bit integer."}, status_code=400)
        if (
            not isinstance(file_paths, list)
            or len(file_paths) > _MAX_FILE_PATHS
            or not all(isinstance(p, str) for p in file_paths)
        ):
            return JSONResponse({"error": "'file_paths' must be a list of at most 200 strings."}, status_code=400)
        try:
            normalized_paths = tuple(_normalize_file_path(p) for p in file_paths)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        typed_mode: Literal["planned", "direct", "exploration"] = mode  # type: ignore[assignment]
        try:
            receipt = await dispatcher.submit_ticket(
                TicketSubmission(
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    title=title.strip(),
                    body=body,
                    mode=typed_mode,
                    provider=clean_provider,
                    model=model.strip(),
                    priority=priority,
                    file_paths=normalized_paths,
                )
            )
        except DuplicateTicketError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except CircuitBreakerOpenError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        except DispatchUnavailableError:
            return JSONResponse({"error": "Orchestrator temporarily unavailable."}, status_code=503)
        return JSONResponse(
            {"ticket_id": receipt.ticket_id, "workflow_id": receipt.workflow_id, "mode": receipt.mode},
            status_code=202,
        )

    async def _handle_webhook(request: Request, broker: ForgeBroker | None, forge_name: str) -> JSONResponse:
        if broker is None:
            return JSONResponse({"error": f"{forge_name} webhook handler is not configured."}, status_code=404)
        raw_body = await _read_bounded_body(request, max_bytes=max_webhook_bytes)
        if raw_body is None:
            return JSONResponse({"error": "Webhook payload exceeds maximum size."}, status_code=413)
        closed_event = None
        try:
            evidence = broker.verify_and_parse_approval(
                headers=dict(request.headers),
                raw_body=raw_body,
                approval_label=approval_label,
                approval_command=approval_command,
            )
            if evidence is None:
                closed_event = broker.verify_and_parse_pr_closed(
                    headers=dict(request.headers),
                    raw_body=raw_body,
                )
        except ForgeWebhookAuthError:
            return JSONResponse({"error": "Webhook authentication failed."}, status_code=401)
        except ForgeConfigurationError:
            return JSONResponse({"error": f"{forge_name} webhook secret not configured."}, status_code=503)
        except ForgeBrokerError:
            return JSONResponse({"error": "Malformed webhook payload."}, status_code=400)

        if evidence is None:
            if closed_event is not None:
                try:
                    released_tickets = await dispatcher.handle_pr_closed(closed_event)
                except DispatchUnavailableError:
                    return JSONResponse({"error": "Orchestrator temporarily unavailable."}, status_code=503)
                return JSONResponse(
                    {
                        "handled": True,
                        "event": "pr_merged" if closed_event.merged else "pr_closed",
                        "forge": closed_event.forge,
                        "pr_number": closed_event.pr_number,
                        "merged": closed_event.merged,
                        "released_tickets": released_tickets,
                    },
                    status_code=200,
                )
            return JSONResponse({"ignored": True, "forge": forge_name}, status_code=200)
        head_sha_fn: Any = getattr(broker, "get_pr_head_sha", None)
        if evidence.head_sha is None and callable(head_sha_fn):
            try:
                live_sha = await head_sha_fn(evidence.pr_number)
                if isinstance(live_sha, str) and live_sha:
                    evidence = evidence.model_copy(update={"head_sha": live_sha})
            except ForgeConfigurationError:
                # Token may not be configured on webhook-only intake nodes; defer SHA verification to Stage 2.
                pass
            except ForgeBrokerError:
                return JSONResponse({"error": "Unable to verify live PR head SHA."}, status_code=503)
        try:
            signaled = await dispatcher.signal_approval(evidence)
        except DispatchUnavailableError:
            return JSONResponse({"error": "Orchestrator temporarily unavailable."}, status_code=503)
        return JSONResponse(
            {
                "accepted": signaled,
                "forge": evidence.forge,
                "pr_number": evidence.pr_number,
                "approver": evidence.approver,
                "trigger": evidence.trigger,
            },
            status_code=202 if signaled else 200,
        )

    async def github_webhook(request: Request) -> JSONResponse:
        return await _handle_webhook(request, github_broker, "github")

    async def gitlab_webhook(request: Request) -> JSONResponse:
        return await _handle_webhook(request, gitlab_broker, "gitlab")

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/tickets", submit_ticket, methods=["POST"]),
            Route("/webhooks/github", github_webhook, methods=["POST"]),
            Route("/webhooks/gitlab", gitlab_webhook, methods=["POST"]),
        ]
    )
