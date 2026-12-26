"""Dedicated Starlette ASGI Console Ops API for operator reads, SSE, and audited mutations."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Literal, cast

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from console_api.api.config_routes import _build_config_routes, _build_sanitized_index_admin_payload
from console_api.api.serializers import (
    _MAX_BIGINT,
    _build_pr_url,
    _check_bearer_auth,
    _extract_actor,
    _is_positive_int,
    _orjson_response,
    _parse_float_query,
    _parse_int_query,
    _parse_ticket_id_path,
    _read_bounded_json,
    _serialize_audit_event,
    _serialize_repo,
    _serialize_sanitized_config,
    _serialize_ticket,
    _serialize_wave_batch,
    _serialize_worker_run,
    build_lock_contention_graph,
)
from console_api.services.clients import (
    ArchiveTriggerReceipt,
    BlastConfidence,
    BlastRadiusClient,
    ConsoleMutationError,
    ConsoleWorkflowController,
    HttpBlastRadiusClient,
    HttpIndexAdminClient,
    IndexAdminClient,
    IndexOnlyConsoleController,
    IndexServiceError,
    LocalBlastRadiusClient,
    SyncBlastRadiusProvider,
    TemporalConsoleController,
    WaveTriggerReceipt,
)
from console_api.services.events import (
    EventBroadcaster,
    PersistentCircuitBreaker,
    run_event_listener_bridge,
)
from factory_core.config.schema import FactoryConfig
from factory_core.contracts.workflows import provider_task_queue
from factory_core.db.repository import (
    ALL_TICKET_STATES,
    FACTORY_EVENTS_CHANNEL,
    VALID_ALLOCATION_STAGES,
    AllocationStage,
    DeploymentMode,
    FactoryStateStore,
    RepoRecord,
    TicketMode,
    TicketState,
    WaveBatchState,
    match_allocation_rule,
)
from factory_core.db.seed import build_factory_config_snapshot
from factory_core.forge_broker import CommitStatusReport, ForgeBroker, ForgeBrokerError
from factory_core.metrics import (
    CONCURRENCY_RAMP_LADDER,
    RampThresholds,
    TicketMetricSample,
    WaveCircuitBreaker,
    evaluate_ramp_gate,
)
from factory_core.scheduler.locks import _normalize_file_path
from factory_core.scheduler.waves import _validate_wave_prefix

DEFAULT_MAX_CONSOLE_BODY_BYTES = 256 * 1024
_MAX_TITLE_LEN = 300
_MAX_BODY_BYTES = 64 * 1024
_MAX_FILE_PATHS = 200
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


def create_console_api_app(
    *,
    store: FactoryStateStore,
    controller: ConsoleWorkflowController,
    config: FactoryConfig | None = None,
    github_broker: ForgeBroker | None = None,
    gitlab_broker: ForgeBroker | None = None,
    blast_radius_client: BlastRadiusClient | None = None,
    index_admin_client: IndexAdminClient | None = None,
    default_deployment_mode: DeploymentMode = "full",
    circuit_breaker: WaveCircuitBreaker | None = None,
    api_token_env: str = "FACTORY_API_TOKEN",
    max_body_bytes: int = DEFAULT_MAX_CONSOLE_BODY_BYTES,
    host_env: Mapping[str, str] | None = None,
    sse_heartbeat_seconds: float = 15.0,
    sse_max_events: int | None = None,
    event_listener_dsn: str | None = None,
    event_listener_channel: str = FACTORY_EVENTS_CHANNEL,
    event_stream_factory: Callable[[asyncio.Event], AsyncIterator[dict[str, Any]]] | None = None,
) -> Starlette:
    """Create the dedicated Bearer-authenticated Console Ops Starlette ASGI application."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")
    if sse_heartbeat_seconds <= 0.0:
        raise ValueError("sse_heartbeat_seconds must be > 0.")

    breaker = PersistentCircuitBreaker(store, initial_breaker=circuit_breaker)
    broadcaster = EventBroadcaster()

    async def _effective_config() -> FactoryConfig:
        settings = await store.get_factory_settings()
        if settings is None and config is not None:
            return config
        repos = await store.list_repos()
        providers = await store.list_providers(include_disabled=False)
        harnesses = await store.list_harnesses(include_disabled=False)
        h = harnesses[0] if harnesses else None
        return build_factory_config_snapshot(
            settings=settings,
            repos=repos,
            providers=providers,
            harness_image=h.image if h is not None else "ghcr.io/mchawa/eidos-factory/worker:0.1",
            default_timeout_seconds=h.default_timeout_seconds if h is not None else 1800,
            max_turns_per_stage=h.max_turns_per_stage if h is not None else 40,
            default_harness=h.name if h is not None else "goose",
        )

    async def _allowed_providers() -> frozenset[str]:
        all_providers = await store.list_providers(include_disabled=True)
        if all_providers:
            return frozenset(p.name for p in all_providers if p.enabled)
        if await store.get_factory_settings() is not None:
            return frozenset()
        if config is not None:
            return frozenset(config.x_eidos.providers)
        return frozenset()

    def _publish_local_fallback(event: str, payload: dict[str, Any]) -> None:
        if not broadcaster.store_listener_active:
            broadcaster.publish(event, payload)

    async def _startup_sync_index_config() -> None:
        if index_admin_client is None:
            return
        with contextlib.suppress(Exception):
            settings = await store.get_factory_settings()
            repos = await store.list_repos()
            if (settings is not None and settings.setup_completed) or repos:
                await index_admin_client.push_admin_config(_build_sanitized_index_admin_payload(settings, repos))

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncGenerator[None]:
        stop_event = asyncio.Event()
        listener_task: asyncio.Task[None] | None = None
        sync_task: asyncio.Task[None] | None = None
        unsub_memory: Callable[[], None] | None = None

        add_listener = getattr(store, "add_event_listener", None)
        if callable(add_listener):
            unsub_memory = cast(Callable[[], None], add_listener(broadcaster.publish_raw))
            broadcaster.set_store_listener_active(True)
        if event_stream_factory is not None or event_listener_dsn:
            broadcaster.set_store_listener_active(True)
            listener_task = asyncio.create_task(
                run_event_listener_bridge(
                    broadcaster,
                    database_url=event_listener_dsn,
                    channel=event_listener_channel,
                    stream_factory=event_stream_factory,
                    stop_event=stop_event,
                )
            )
        if index_admin_client is not None:
            sync_task = asyncio.create_task(_startup_sync_index_config())
        try:
            yield
        finally:
            stop_event.set()
            broadcaster.set_store_listener_active(False)
            if unsub_memory is not None:
                unsub_memory()
            if sync_task is not None and not sync_task.done():
                sync_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sync_task
            if listener_task is not None:
                listener_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await listener_task

    async def _repos_map() -> dict[int, RepoRecord]:
        repos = await store.list_repos()
        return {repo.id: repo for repo in repos}

    async def _resolve_repo_slug(repo_id: int) -> str | None:
        repo = await store.get_repo(repo_id)
        if repo is not None:
            return repo.slug
        eff = await _effective_config()
        if repo_id == 1 and eff.repositories and not (await store.list_repos()):
            primary = eff.repositories[0]
            if primary.owner != "unconfigured":
                return f"{primary.owner}/{primary.name}"
        return None

    async def _build_overview_payload(repo_id: int | None = None) -> dict[str, Any]:
        eff = await _effective_config()
        settings = await store.get_factory_settings()
        counts = await store.count_tickets_by_state(repo_id=repo_id)
        active_locks = await store.list_all_active_locks(repo_id=repo_id)
        waves = await store.list_wave_batches(repo_id=repo_id, limit=25)
        active_runs = await store.list_worker_runs(active_only=True, limit=500)
        active_leases = await store.list_active_runtime_leases()
        repos = await store.list_repos()
        breaker_snap = await breaker.snapshot()
        total_tickets = sum(counts.values())
        active_tickets = sum(counts.get(state, 0) for state in _ACTIVE_TICKET_STATES)

        provider_active: dict[str, int] = dict.fromkeys(eff.x_eidos.providers, 0)
        if active_leases:
            for lease in active_leases:
                provider_active[lease.provider_name] = provider_active.get(lease.provider_name, 0) + 1
        else:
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
            for name, pcfg in sorted(eff.x_eidos.providers.items())
        ]
        active_waves = sum(1 for wb in waves if wb.state in ("assembling", "testing", "bisecting"))
        return {
            "factory_name": eff.name,
            "deployment_mode": settings.deployment_mode if settings is not None else default_deployment_mode,
            "index_service_configured": index_admin_client is not None,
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
            "circuit_breaker": breaker_snap,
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
        breaker_snap = await breaker.snapshot()
        decision = evaluate_ramp_gate(
            samples,
            current_concurrency=current_concurrency,
            thresholds=thresholds,
            circuit_breaker_open=breaker_snap["state"] == "open",
        )
        return {
            "ladder": list(CONCURRENCY_RAMP_LADDER),
            "decision": asdict(decision),
            "thresholds": asdict(thresholds),
            "circuit_breaker": breaker_snap,
        }

    async def healthz(_request: Request) -> Response:
        db_ok = True
        deployment_mode: str = default_deployment_mode
        try:
            breaker_state: str = await breaker.state()
            settings = await store.get_factory_settings()
            if settings is not None:
                deployment_mode = settings.deployment_mode
        except Exception:
            db_ok = False
            breaker_state = "unknown"
        return _orjson_response(
            {
                "status": "ok",
                "service": "eidos-factory-console-api",
                "deployment_mode": deployment_mode,
                "db_ok": db_ok,
                "github_enabled": github_broker is not None,
                "gitlab_enabled": gitlab_broker is not None,
                "index_enabled": blast_radius_client is not None,
                "index_service_configured": index_admin_client is not None,
                "circuit_breaker_state": breaker_state,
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
        eff = await _effective_config()
        repos = await store.list_repos()
        gh_ok = github_broker is not None or any(r.enabled and r.forge == "github" for r in repos)
        gl_ok = gitlab_broker is not None or any(r.enabled and r.forge == "gitlab" for r in repos)
        return _orjson_response(
            _serialize_sanitized_config(
                eff,
                github_enabled=gh_ok,
                gitlab_enabled=gl_ok,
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
        eff = await _effective_config()
        serialized = []
        for t in items:
            row = _serialize_ticket(t, repos_by_id=repos_by_id, config=eff)
            row["active_locks"] = locks_by_ticket.get(t.id, [])
            serialized.append(row)
        return _orjson_response({"items": serialized, "total": total, "limit": limit, "offset": offset})

    async def create_ticket_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if not await breaker.allow_dispatch():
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
        raw_domain_tag = payload.get("domain_tag")
        raw_labels = payload.get("labels", [])
        raw_overrides = payload.get("agent_overrides")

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

        domain_tag: str | None = None
        if raw_domain_tag is not None:
            if not isinstance(raw_domain_tag, str) or len(raw_domain_tag.strip()) > 80:
                return _orjson_response({"error": "'domain_tag' must be a string (<=80 chars)."}, status_code=400)
            domain_tag = raw_domain_tag.strip() or None
        if (
            not isinstance(raw_labels, list)
            or len(raw_labels) > 50
            or not all(isinstance(lbl, str) and len(lbl.strip()) <= 80 for lbl in raw_labels)
        ):
            return _orjson_response({"error": "'labels' must be a list of at most 50 short strings."}, status_code=400)
        labels = tuple(lbl.strip() for lbl in raw_labels if lbl.strip())
        override_pairs: list[tuple[str, int]] = []
        if raw_overrides is not None:
            if not isinstance(raw_overrides, dict):
                return _orjson_response({"error": "'agent_overrides' must be a JSON object."}, status_code=400)
            for st, aid in raw_overrides.items():
                if not isinstance(st, str) or st not in VALID_ALLOCATION_STAGES:
                    return _orjson_response({"error": f"Invalid stage '{st}' in 'agent_overrides'."}, status_code=400)
                if not _is_positive_int(aid) or aid > _MAX_BIGINT:
                    return _orjson_response(
                        {"error": f"Override for '{st}' must be a positive integer."}, status_code=400
                    )
                override_pairs.append((st, int(aid)))
            override_pairs.sort(key=lambda item: item[0])
        agent_overrides = tuple(override_pairs)

        clean_provider = provider.strip() if isinstance(provider, str) else ""
        clean_model = model.strip() if isinstance(model, str) else ""
        if not clean_provider or not clean_model:
            primary_stage: AllocationStage = "research" if mode == "exploration" else "build"
            agent_id = dict(agent_overrides).get(primary_stage)
            if agent_id is None:
                rules = await store.list_allocation_rules(stage=primary_stage, include_disabled=False)
                matched = match_allocation_rule(
                    rules,
                    stage=primary_stage,
                    repo_id=repo_id,
                    mode=cast(TicketMode, mode),
                    domain_tag=domain_tag,
                    labels=labels,
                )
                agent_id = matched.agent_profile_id if matched is not None else None
            if agent_id is not None:
                agent = await store.get_agent_profile(agent_id)
                if agent is not None and agent.enabled:
                    if not clean_provider and agent.provider_name:
                        clean_provider = agent.provider_name
                    if not clean_model and agent.model:
                        clean_model = agent.model

        if not clean_provider:
            return _orjson_response(
                {"error": "'provider' must be a non-empty string or supplied by an allocation rule."},
                status_code=400,
            )
        if not _PROVIDER_NAME_RE.fullmatch(clean_provider):
            return _orjson_response({"error": "'provider' must match [a-zA-Z0-9][a-zA-Z0-9_-]*."}, status_code=400)
        try:
            provider_task_queue(clean_provider)
        except ValueError:
            return _orjson_response({"error": "'provider' must contain alphanumeric characters."}, status_code=400)
        eff_providers = await _allowed_providers()
        if clean_provider not in eff_providers:
            return _orjson_response({"error": f"Provider '{clean_provider}' is not configured."}, status_code=400)
        if not clean_model or len(clean_model) > 200:
            return _orjson_response(
                {"error": "'model' must be a non-empty string (<=200 chars) or supplied by an allocation rule."},
                status_code=400,
            )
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
                model=clean_model,
                priority=created.priority,
                file_paths=normalized_paths,
                domain_tag=domain_tag,
                labels=labels,
                agent_overrides=agent_overrides,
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
                "model": clean_model,
                "file_paths": list(normalized_paths),
                "domain_tag": domain_tag,
                "labels": list(labels),
            },
        )
        repos_by_id = await _repos_map()
        eff = await _effective_config()
        _publish_local_fallback(
            "ticket_submitted", {"ticket_id": created.id, "workflow_id": started_wf_id, "actor": actor}
        )
        return _orjson_response(
            {
                "ticket": _serialize_ticket(created, repos_by_id=repos_by_id, config=eff),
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
        eff = await _effective_config()
        runs = await store.list_worker_runs(ticket_id=ticket_id, limit=100)
        locks = await store.list_ticket_locks(ticket_id=ticket_id, active_only=False)
        children = await store.list_child_tickets(ticket_id)
        audit_items, _audit_total = await store.list_audit_events(ticket_id=ticket_id, limit=100)
        return _orjson_response(
            {
                "ticket": _serialize_ticket(ticket, repos_by_id=repos_by_id, config=eff),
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
                "children": [_serialize_ticket(c, repos_by_id=repos_by_id, config=eff) for c in children],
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
        eff = await _effective_config()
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
                            context=eff.x_eidos.spec_approval.status_context,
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
        _publish_local_fallback(
            "spec_approved", {"ticket_id": ticket.id, "actor": actor, "pr_number": ticket.pr_number}
        )
        return _orjson_response(
            {
                "approved": True,
                "ticket": _serialize_ticket(updated or ticket, repos_by_id=repos_by_id, config=eff),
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
        try:
            workflow_cancelled = await controller.cancel_ticket_workflow(
                repo_id=ticket.repo_id,
                ticket_id=ticket.id,
                attempts=ticket.attempts,
            )
        except ConsoleMutationError as exc:
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)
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
        eff = await _effective_config()
        _publish_local_fallback("ticket_cancelled", {"ticket_id": ticket.id, "actor": actor})
        return _orjson_response(
            {
                "ticket": _serialize_ticket(updated or ticket, repos_by_id=repos_by_id, config=eff),
                "released_locks": released,
                "workflow_cancelled": workflow_cancelled,
            }
        )

    async def retry_ticket_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if not await breaker.allow_dispatch():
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
        eff_providers = await _allowed_providers()
        default_provider = runs[0].provider if runs else next(iter(sorted(eff_providers)), "anthropic")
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
        if provider not in eff_providers:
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
        eff = await _effective_config()
        _publish_local_fallback(
            "ticket_retried", {"ticket_id": retried.id, "attempt": retried.attempts, "actor": actor}
        )
        return _orjson_response(
            {
                "ticket": _serialize_ticket(retried, repos_by_id=repos_by_id, config=eff),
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
        _publish_local_fallback("locks_released", {"ticket_id": ticket.id, "released_count": released, "actor": actor})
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
        eff = await _effective_config()
        _publish_local_fallback("ticket_flags_updated", {"ticket_id": updated.id, "actor": actor})
        return _orjson_response({"ticket": _serialize_ticket(updated, repos_by_id=repos_by_id, config=eff)})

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

    async def run_wave_endpoint(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        if not await breaker.allow_dispatch():
            return _orjson_response(
                {"error": "Wave circuit breaker is open; reset breaker before running a merge wave."},
                status_code=503,
            )
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload

        eff = await _effective_config()
        repo_id = payload.get("repo_id", 1)
        max_batch_size = payload.get("max_batch_size", eff.x_eidos.merge_policy.wave_batch_size)
        raw_prefix = payload.get("wave_prefix", "eidos/wave")
        check_baseline = payload.get("check_baseline", True)

        if not _is_positive_int(repo_id) or repo_id > _MAX_BIGINT:
            return _orjson_response({"error": "'repo_id' must be a positive BIGINT."}, status_code=400)
        if (
            isinstance(max_batch_size, bool)
            or not isinstance(max_batch_size, int)
            or max_batch_size < 1
            or max_batch_size > 100
        ):
            return _orjson_response(
                {"error": "'max_batch_size' must be an integer between 1 and 100."}, status_code=400
            )
        if not isinstance(raw_prefix, str):
            return _orjson_response({"error": "'wave_prefix' must be a string."}, status_code=400)
        try:
            wave_prefix = _validate_wave_prefix(raw_prefix)
        except ValueError as exc:
            return _orjson_response({"error": str(exc)}, status_code=400)
        if not isinstance(check_baseline, bool):
            return _orjson_response({"error": "'check_baseline' must be a boolean."}, status_code=400)

        repo_slug = await _resolve_repo_slug(repo_id)
        if repo_slug is None:
            return _orjson_response({"error": f"Repository {repo_id} not found."}, status_code=404)

        try:
            receipt = await controller.trigger_wave_merge(
                repo_id=repo_id,
                repo_slug=repo_slug,
                wave_prefix=wave_prefix,
                max_batch_size=max_batch_size,
                check_baseline=check_baseline,
            )
        except ConsoleMutationError as exc:
            return _orjson_response({"error": str(exc)}, status_code=exc.status_code)

        actor = _extract_actor(request)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="wave_merge_triggered",
            payload=asdict(receipt),
        )
        _publish_local_fallback("wave_merge_triggered", asdict(receipt))
        return _orjson_response(asdict(receipt), status_code=202)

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
                min_confidence=cast(BlastConfidence, min_confidence),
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
                        for field_name in ("id", "entity_id", "path", "target", "scope_key"):
                            val = entry.get(field_name)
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
        return _orjson_response(await breaker.snapshot())

    async def trip_circuit_breaker(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "Manual operator trip")).strip()[:300] or "Manual operator trip"
        actor = _extract_actor(request)
        snap = await breaker.trip(actor=actor, reason=reason)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="circuit_breaker_tripped",
            payload={"reason": reason},
        )
        _publish_local_fallback("circuit_breaker_changed", snap)
        return _orjson_response(snap)

    async def reset_circuit_breaker(request: Request) -> Response:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return _orjson_response({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, Response):
            return payload
        reason = str(payload.get("reason", "Manual operator reset")).strip()[:300] or "Manual operator reset"
        actor = _extract_actor(request)
        snap = await breaker.reset(actor=actor, reason=reason)
        await store.append_audit_event(
            ticket_id=None,
            actor=actor,
            event_type="circuit_breaker_reset",
            payload={"reason": reason},
        )
        _publish_local_fallback("circuit_breaker_changed", snap)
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

        repo_slug = await _resolve_repo_slug(repo_id)
        if repo_slug is None:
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
        _publish_local_fallback("delta_archive_triggered", asdict(receipt))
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
            unsub_fallback: Callable[[], None] | None = None
            if not broadcaster.store_listener_active:
                add_listener = getattr(store, "add_event_listener", None)
                if callable(add_listener):
                    # Use a per-connection wrapper so concurrent clients never unsubscribe each other.
                    def _forward_event(payload: dict[str, Any]) -> None:
                        broadcaster.publish_raw(payload)

                    unsub_fallback = cast(Callable[[], None], add_listener(_forward_event))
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
                        raw_event = str(msg.get("event", "update")).replace("\r", "").replace("\n", "").strip()
                        event_name = (raw_event or "update").encode("utf-8")
                        yield b"event: " + event_name + b"\ndata: " + orjson.dumps(msg) + b"\n\n"
                        sent += 1
                    except TimeoutError:
                        yield b": keepalive\n\n"
                        if sse_max_events is not None:
                            sent += 1
            finally:
                if unsub_fallback is not None:
                    unsub_fallback()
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
        lifespan=_lifespan,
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
            Route("/v1/waves/run", run_wave_endpoint, methods=["POST"]),
            Route("/v1/blast-radius", post_blast_radius, methods=["POST"]),
            Route("/v1/circuit-breaker", get_circuit_breaker, methods=["GET"]),
            Route("/v1/circuit-breaker/trip", trip_circuit_breaker, methods=["POST"]),
            Route("/v1/circuit-breaker/reset", reset_circuit_breaker, methods=["POST"]),
            Route("/v1/maintenance/archive", trigger_archive_endpoint, methods=["POST"]),
            Route("/v1/audit-events", get_audit_events, methods=["GET"]),
            Route("/v1/events/stream", events_stream, methods=["GET"]),
            *_build_config_routes(
                store=store,
                api_token_env=api_token_env,
                host_env=host_env,
                max_body_bytes=max_body_bytes,
                index_admin_client=index_admin_client,
                default_deployment_mode=default_deployment_mode,
                publish_event=broadcaster.publish,
            ),
        ],
    )


__all__ = [
    "DEFAULT_MAX_CONSOLE_BODY_BYTES",
    "ArchiveTriggerReceipt",
    "BlastConfidence",
    "BlastRadiusClient",
    "ConsoleMutationError",
    "ConsoleWorkflowController",
    "EventBroadcaster",
    "HttpBlastRadiusClient",
    "HttpIndexAdminClient",
    "IndexAdminClient",
    "IndexOnlyConsoleController",
    "LocalBlastRadiusClient",
    "PersistentCircuitBreaker",
    "SyncBlastRadiusProvider",
    "TemporalConsoleController",
    "WaveTriggerReceipt",
    "_build_pr_url",
    "build_lock_contention_graph",
    "create_console_api_app",
]
