"""Starlette ASGI intake server for bearer-authenticated tickets and GitHub/GitLab webhooks."""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Mapping
from typing import Any, Literal

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from factory_core.contracts.workflows import provider_task_queue
from factory_core.forge_broker import (
    ForgeBroker,
    ForgeBrokerError,
    ForgeConfigurationError,
    ForgeWebhookAuthError,
)
from factory_core.scheduler.locks import _normalize_file_path
from intake.services.dispatcher import (
    DEFAULT_MAX_TICKET_BYTES,
    DEFAULT_MAX_WEBHOOK_BYTES,
    CircuitBreakerOpenError,
    DispatchUnavailableError,
    DuplicateTicketError,
    TicketDispatcher,
    TicketSubmission,
)

_MAX_TITLE_LEN = 300
_MAX_BODY_BYTES = 64 * 1024
_MAX_FILE_PATHS = 200
_MAX_BIGINT = (1 << 63) - 1
_MIN_INT32 = -(1 << 31)
_MAX_INT32 = (1 << 31) - 1
_PROVIDER_NAME_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_-]*\Z")
_VALID_MODES: frozenset[str] = frozenset({"planned", "direct", "exploration"})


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
