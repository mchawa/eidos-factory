"""Starlette ASGI intake server for bearer-authenticated tickets and GitHub/GitLab webhooks."""

from __future__ import annotations

import hmac
import logging
import os
import re
from collections.abc import Mapping
from typing import Any, Literal, cast

import httpx
import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from factory_core.contracts.index import validate_index_service_url
from factory_core.contracts.workflows import provider_task_queue
from factory_core.db.repository import (
    VALID_ALLOCATION_STAGES,
    AllocationStage,
    FactoryStateStore,
    RepoRecord,
    match_allocation_rule,
)
from factory_core.forge_broker import (
    DEFAULT_GITHUB_API_URL,
    DEFAULT_GITLAB_API_URL,
    ForgeBroker,
    ForgeBrokerError,
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    GitHubForgeBroker,
    GitLabForgeBroker,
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

_logger = logging.getLogger(__name__)
_MAX_TITLE_LEN = 300
_MAX_BODY_BYTES = 64 * 1024
_MAX_FILE_PATHS = 200
_MAX_LABELS = 50
_MAX_TAG_LEN = 80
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


def _parse_agent_overrides(raw: Any) -> tuple[tuple[str, int], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ValueError("'agent_overrides' must be an object mapping stage name to agent_profile_id.")
    pairs: list[tuple[str, int]] = []
    for stage, agent_id in raw.items():
        if not isinstance(stage, str) or stage not in VALID_ALLOCATION_STAGES:
            raise ValueError(f"Invalid stage '{stage}' in 'agent_overrides'.")
        if not _is_positive_int(agent_id) or agent_id > _MAX_BIGINT:
            raise ValueError(f"Override for stage '{stage}' must be a positive integer agent_profile_id.")
        pairs.append((stage, int(agent_id)))
    pairs.sort(key=lambda item: item[0])
    return tuple(pairs)


def create_intake_app(
    *,
    dispatcher: TicketDispatcher,
    github_broker: ForgeBroker | None = None,
    gitlab_broker: ForgeBroker | None = None,
    state_store: FactoryStateStore | None = None,
    index_service_url: str | None = None,
    index_http_client: httpx.AsyncClient | None = None,
    api_token_env: str = "FACTORY_API_TOKEN",
    approval_label: str = "spec:approved",
    approval_command: str = "/approve-spec",
    allowed_providers: frozenset[str] | None = None,
    max_webhook_bytes: int = DEFAULT_MAX_WEBHOOK_BYTES,
    max_ticket_bytes: int = DEFAULT_MAX_TICKET_BYTES,
    host_env: Mapping[str, str] | None = None,
) -> Starlette:
    """Create the ASGI intake server for ticket submission and GitHub/GitLab webhooks.

    When ``state_store`` is supplied, enabled repositories, forge webhook brokers, allowed providers,
    and ``spec_approval`` settings are resolved dynamically from PostgreSQL 18 on each request.
    When ``index_service_url`` is supplied, verified default-branch push webhooks trigger
    idempotent, fail-open snapshot rebuilds on ``index-service``.
    """
    if max_webhook_bytes < 1 or max_ticket_bytes < 1:
        raise ValueError("max_webhook_bytes and max_ticket_bytes must be >= 1.")

    env_source = os.environ if host_env is None else host_env
    clean_index_url = (
        validate_index_service_url(index_service_url) if index_service_url and index_service_url.strip() else None
    )

    async def _trigger_index_rebuild(repo_id: int, commit_sha: str) -> bool:
        if not clean_index_url:
            return False
        token = env_source.get(api_token_env, "").strip()
        if not token:
            _logger.warning("Skipping index snapshot rebuild trigger: '%s' is unset.", api_token_env)
            return False
        url = f"{clean_index_url}/v1/repos/{repo_id}/index-snapshot/rebuild"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        payload = {"sha": commit_sha, "wait": False}
        try:
            if index_http_client is not None:
                resp = await index_http_client.post(url, headers=headers, json=payload, timeout=5.0)
            else:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.post(url, headers=headers, json=payload)
            if 200 <= resp.status_code < 300:
                return True
            _logger.warning(
                "Fail-open: index-service rebuild returned HTTP %d for repo %d@%s.",
                resp.status_code,
                repo_id,
                commit_sha[:12],
            )
            return False
        except (httpx.HTTPError, OSError) as exc:
            _logger.warning("Fail-open: unable to reach index-service for repo %d rebuild: %s", repo_id, exc)
            return False

    async def _load_dynamic_state() -> tuple[bool, str, str, tuple[str, ...], frozenset[str] | None]:
        if state_store is None:
            return (True, approval_label, approval_command, (), allowed_providers)
        settings = await state_store.get_factory_settings()
        setup_done = bool(settings.setup_completed) if settings is not None else False
        spec_app = settings.spec_approval if settings is not None else {}
        eff_label = str(spec_app.get("label") or approval_label)
        eff_command = str(spec_app.get("command") or approval_command)
        eff_approvers = tuple(str(a).strip() for a in (spec_app.get("allowed_approvers") or ()) if str(a).strip())
        all_providers = await state_store.list_providers(include_disabled=True)
        if all_providers or settings is not None:
            eff_providers: frozenset[str] | None = frozenset(p.name for p in all_providers if p.enabled)
        else:
            eff_providers = allowed_providers
        return (setup_done, eff_label, eff_command, eff_approvers, eff_providers)

    def _extract_webhook_repo_slug(forge_name: Literal["github", "gitlab"], raw_body: bytes) -> str | None:
        try:
            data = orjson.loads(raw_body)
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        if forge_name == "github":
            repo_obj = data.get("repository")
            slug = repo_obj.get("full_name") if isinstance(repo_obj, dict) else None
        else:
            proj_obj = data.get("project")
            slug = proj_obj.get("path_with_namespace") if isinstance(proj_obj, dict) else None
        if not isinstance(slug, str):
            return None
        cleaned = slug.strip("/").lower()
        return cleaned or None

    async def _resolve_dynamic_broker(
        forge_name: Literal["github", "gitlab"],
        allowed_approvers: tuple[str, ...],
        repo_slug: str | None = None,
    ) -> tuple[ForgeBroker | None, bool, str | None, RepoRecord | None]:
        """Return (broker, should_close_after_use, matched_repo_slug, matched_repo_record) for a forge."""
        matched_repo: RepoRecord | None = None
        if state_store is not None:
            repos = [r for r in await state_store.list_repos() if r.enabled and r.forge == forge_name]
            if repo_slug is not None:
                matched_repo = next((r for r in repos if r.slug.strip("/").lower() == repo_slug), None)
            elif len(repos) == 1:
                matched_repo = repos[0]

        static = github_broker if forge_name == "github" else gitlab_broker
        if static is not None:
            return static, False, (matched_repo.slug if matched_repo is not None else repo_slug), matched_repo
        if matched_repo is None:
            return None, False, None, None
        owner, _, name = matched_repo.slug.rpartition("/")
        if not owner or not name:
            return None, False, None, None
        if forge_name == "github":
            secret_env = matched_repo.webhook_secret_env or "GITHUB_WEBHOOK_SECRET"
            token_env = matched_repo.token_env or "GITHUB_TOKEN"
            return (
                GitHubForgeBroker(
                    owner=owner,
                    repo=name,
                    token_env=token_env,
                    webhook_secret_env=secret_env,
                    api_base_url=matched_repo.api_base_url or DEFAULT_GITHUB_API_URL,
                    allowed_approvers=allowed_approvers,
                    host_env=env_source,
                ),
                True,
                matched_repo.slug,
                matched_repo,
            )
        secret_env = matched_repo.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN"
        token_env = matched_repo.token_env or "GITLAB_TOKEN"
        # GitLabForgeBroker._is_approver_allowed fails closed when allowed_approvers is empty,
        # while still allowing verified Push Hook and merge_request close/merge events.
        return (
            GitLabForgeBroker(
                owner=owner,
                repo=name,
                token_env=token_env,
                webhook_secret_env=secret_env,
                api_base_url=matched_repo.api_base_url or DEFAULT_GITLAB_API_URL,
                allowed_approvers=allowed_approvers,
                host_env=env_source,
            ),
            True,
            matched_repo.slug,
            matched_repo,
        )

    async def healthz(_request: Request) -> JSONResponse:
        setup_done = True
        gh_enabled = github_broker is not None
        gl_enabled = gitlab_broker is not None
        db_ok = True
        if state_store is not None:
            try:
                settings = await state_store.get_factory_settings()
                setup_done = bool(settings.setup_completed) if settings is not None else False
                repos = await state_store.list_repos()
                gh_enabled = gh_enabled or any(r.enabled and r.forge == "github" for r in repos)
                gl_enabled = gl_enabled or any(r.enabled and r.forge == "gitlab" for r in repos)
            except Exception:
                db_ok = False
                setup_done = False
        return JSONResponse(
            {
                "status": "ok",
                "service": "eidos-factory-intake",
                "db_ok": db_ok,
                "setup_completed": setup_done,
                "github_enabled": gh_enabled,
                "gitlab_enabled": gl_enabled,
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

        setup_done, _eff_label, _eff_cmd, _eff_approvers, eff_providers = await _load_dynamic_state()
        if state_store is not None and not setup_done:
            return JSONResponse(
                {"error": "Factory setup is not complete yet; finish the Setup Wizard before submitting tickets."},
                status_code=503,
            )

        repo_id = payload.get("repo_id", 1)
        ticket_id = payload.get("ticket_id")
        title = payload.get("title")
        body = payload.get("body", "")
        mode = payload.get("mode", "planned")
        raw_provider = payload.get("provider")
        raw_model = payload.get("model")
        priority = payload.get("priority", 100)
        file_paths = payload.get("file_paths", [])
        raw_domain_tag = payload.get("domain_tag")
        raw_labels = payload.get("labels", [])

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

        domain_tag: str | None = None
        if raw_domain_tag is not None:
            if not isinstance(raw_domain_tag, str) or len(raw_domain_tag.strip()) > _MAX_TAG_LEN:
                return JSONResponse({"error": "'domain_tag' must be a string (<=80 chars)."}, status_code=400)
            domain_tag = raw_domain_tag.strip() or None

        if (
            not isinstance(raw_labels, list)
            or len(raw_labels) > _MAX_LABELS
            or not all(isinstance(lbl, str) and len(lbl.strip()) <= _MAX_TAG_LEN for lbl in raw_labels)
        ):
            return JSONResponse({"error": "'labels' must be a list of at most 50 short strings."}, status_code=400)
        labels = tuple(lbl.strip() for lbl in raw_labels if lbl.strip())

        try:
            agent_overrides = _parse_agent_overrides(payload.get("agent_overrides"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        typed_mode: Literal["planned", "direct", "exploration"] = mode  # type: ignore[assignment]
        clean_provider = raw_provider.strip() if isinstance(raw_provider, str) else ""
        clean_model = raw_model.strip() if isinstance(raw_model, str) else ""

        if (not clean_provider or not clean_model) and state_store is not None:
            # Auto-resolve omitted provider/model from matching allocation rule for primary execution stage.
            stage: AllocationStage = "research" if typed_mode == "exploration" else "build"
            override_map = dict(agent_overrides)
            matched_agent_id = override_map.get(stage)
            if matched_agent_id is None:
                rules = await state_store.list_allocation_rules(stage=stage, include_disabled=False)
                matched = match_allocation_rule(
                    rules,
                    stage=stage,
                    repo_id=repo_id,
                    mode=typed_mode,
                    domain_tag=domain_tag,
                    labels=labels,
                )
                matched_agent_id = matched.agent_profile_id if matched is not None else None
            if matched_agent_id is not None:
                agent = await state_store.get_agent_profile(matched_agent_id)
                if agent is not None and agent.enabled:
                    if not clean_provider and agent.provider_name:
                        clean_provider = agent.provider_name
                    if not clean_model and agent.model:
                        clean_model = agent.model

        if not clean_provider:
            return JSONResponse(
                {"error": "'provider' is required when no matching allocation rule supplies a provider."},
                status_code=400,
            )
        if not _PROVIDER_NAME_RE.fullmatch(clean_provider):
            return JSONResponse({"error": "'provider' must match [a-zA-Z0-9][a-zA-Z0-9_-]*."}, status_code=400)
        try:
            provider_task_queue(clean_provider)
        except ValueError:
            return JSONResponse({"error": "'provider' must contain alphanumeric characters."}, status_code=400)
        if eff_providers is not None and clean_provider not in eff_providers:
            return JSONResponse({"error": f"Provider '{clean_provider}' is not configured."}, status_code=400)
        if not clean_model or len(clean_model) > 200:
            return JSONResponse(
                {"error": "'model' must be a non-empty string (<=200 chars) or supplied by an allocation rule."},
                status_code=400,
            )

        try:
            receipt = await dispatcher.submit_ticket(
                TicketSubmission(
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    title=title.strip(),
                    body=body,
                    mode=typed_mode,
                    provider=clean_provider,
                    model=clean_model,
                    priority=priority,
                    file_paths=normalized_paths,
                    domain_tag=domain_tag,
                    labels=labels,
                    agent_overrides=agent_overrides,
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

    async def _handle_webhook(request: Request, forge_name: Literal["github", "gitlab"]) -> JSONResponse:
        raw_body = await _read_bounded_body(request, max_bytes=max_webhook_bytes)
        if raw_body is None:
            return JSONResponse({"error": "Webhook payload exceeds maximum size."}, status_code=413)
        _setup_done, eff_label, eff_command, eff_approvers, _eff_providers = await _load_dynamic_state()
        repo_slug = _extract_webhook_repo_slug(forge_name, raw_body)
        broker, should_close, matched_slug, matched_repo = await _resolve_dynamic_broker(
            forge_name, eff_approvers, repo_slug=repo_slug
        )
        if broker is None:
            return JSONResponse({"error": f"{forge_name} webhook handler is not configured."}, status_code=404)
        try:
            closed_event = None
            push_event = None
            headers_dict = dict(request.headers)
            try:
                evidence = broker.verify_and_parse_approval(
                    headers=headers_dict,
                    raw_body=raw_body,
                    approval_label=eff_label,
                    approval_command=eff_command,
                )
                if evidence is None:
                    closed_event = broker.verify_and_parse_pr_closed(
                        headers=headers_dict,
                        raw_body=raw_body,
                    )
                if evidence is None and closed_event is None:
                    push_fn = getattr(broker, "verify_and_parse_push", None)
                    if callable(push_fn):
                        push_event = push_fn(headers=headers_dict, raw_body=raw_body)
            except ForgeWebhookAuthError:
                return JSONResponse({"error": "Webhook authentication failed."}, status_code=401)
            except ForgeConfigurationError:
                return JSONResponse({"error": f"{forge_name} webhook secret not configured."}, status_code=503)
            except ForgeBrokerError:
                return JSONResponse({"error": "Malformed webhook payload."}, status_code=400)

            if evidence is None:
                if closed_event is not None:
                    if matched_slug is not None and closed_event.repo_slug is None:
                        closed_event = closed_event.model_copy(update={"repo_slug": matched_slug})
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
                if push_event is not None:
                    target_branch = matched_repo.default_branch if matched_repo is not None else "main"
                    target_repo_id = matched_repo.id if matched_repo is not None else 1
                    index_enabled = matched_repo.index_enabled if matched_repo is not None else True
                    if push_event.branch != target_branch:
                        return JSONResponse(
                            {
                                "ignored": True,
                                "reason": "non_default_branch",
                                "forge": forge_name,
                                "branch": push_event.branch,
                            },
                            status_code=200,
                        )
                    if not index_enabled:
                        return JSONResponse(
                            {"ignored": True, "reason": "index_disabled", "forge": forge_name},
                            status_code=200,
                        )
                    triggered = await _trigger_index_rebuild(target_repo_id, push_event.commit_sha)
                    return JSONResponse(
                        {
                            "handled": True,
                            "event": "push",
                            "forge": push_event.forge,
                            "repo_id": target_repo_id,
                            "branch": push_event.branch,
                            "commit_sha": push_event.commit_sha,
                            "rebuild_triggered": triggered,
                        },
                        status_code=202 if triggered else 200,
                    )
                return JSONResponse({"ignored": True, "forge": forge_name}, status_code=200)
            if matched_slug is not None and evidence.repo_slug is None:
                evidence = evidence.model_copy(update={"repo_slug": matched_slug})
            head_sha_fn: Any = getattr(broker, "get_pr_head_sha", None)
            if evidence.head_sha is None and callable(head_sha_fn):
                try:
                    live_sha = await head_sha_fn(evidence.pr_number)
                    if isinstance(live_sha, str) and live_sha:
                        evidence = evidence.model_copy(update={"head_sha": live_sha})
                except ForgeConfigurationError:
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
        finally:
            aclose_fn = getattr(broker, "aclose", None)
            if should_close and callable(aclose_fn):
                await cast(Any, aclose_fn)()

    async def github_webhook(request: Request) -> JSONResponse:
        return await _handle_webhook(request, "github")

    async def gitlab_webhook(request: Request) -> JSONResponse:
        return await _handle_webhook(request, "gitlab")

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/tickets", submit_ticket, methods=["POST"]),
            Route("/webhooks/github", github_webhook, methods=["POST"]),
            Route("/webhooks/gitlab", gitlab_webhook, methods=["POST"]),
        ]
    )
