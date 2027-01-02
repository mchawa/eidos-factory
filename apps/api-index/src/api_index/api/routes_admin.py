"""Admin FastAPI router (/v1/admin/*) for overview, repos CRUD/bulk, jobs, scoped API tokens, settings, and audit."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, cast

from fastapi import APIRouter, Request, Response
from pydantic import ValidationError

from api_index.api.app import (
    ApiIndexRuntime,
    authenticate_request,
    default_server_settings,
    error_response,
    format_iso,
    get_effective_settings,
    orjson_response,
    parse_pagination_params,
    parse_positive_int,
    read_bounded_json,
    sanitize_actor_header,
    serialize_admin_repo,
    serialize_audit_event,
    serialize_discovery_source,
    serialize_forge_credential,
    serialize_job,
    serialize_settings,
    serialize_snapshot,
    serialize_token,
)
from api_index.api.schemas import (
    CancelJobRequest,
    DiscoverySourceCreateRequest,
    DiscoverySourceUpdateRequest,
    ForgeCredentialCreateRequest,
    ForgeCredentialUpdateRequest,
    RebuildRequest,
    RepoBulkItem,
    RepoBulkRequest,
    RepoCreateRequest,
    RepoUpdateRequest,
    SettingsUpdateRequest,
    TokenCreateRequest,
    format_validation_error,
)
from api_index.services.auth import AuthenticatedPrincipal, generate_api_token
from factory_core.db.types import (
    VALID_CREDENTIAL_AUTH_KINDS,
    VALID_CREDENTIAL_FORGES,
    VALID_DISCOVERY_FORGES,
    VALID_FORGES,
    VALID_JOB_STATUSES,
    CredentialAuthKind,
    CredentialInUseError,
    DiscoveryForgeKind,
    DiscoverySourceRecord,
    ForgeKind,
    IndexJobRecord,
    JobStateConflictError,
    JobStatus,
    QueueStats,
    RepoRecord,
    RepoUpsertInput,
    TokenRole,
    TokenScopeMode,
    validate_repo_bounds,
    validate_server_settings_bounds,
)
from factory_core.security import (
    default_clone_url_for_repo,
    match_branch_pattern,
    redact_secrets,
    validate_api_base_origin_match,
    validate_auth_profile_exclusivity,
    validate_clone_url,
    validate_forge_credential_profile,
    validate_github_app_config,
    validate_secret_env_ref,
    validate_tracked_branches,
)
from factory_core.storage import S3SnapshotStore


@contextlib.asynccontextmanager
async def _noop_transaction() -> AsyncGenerator[None]:
    yield


def _store_transaction(store: Any) -> AbstractAsyncContextManager[None]:
    tx_fn = getattr(store, "transaction", None)
    if callable(tx_fn):
        return cast(AbstractAsyncContextManager[None], tx_fn())
    return _noop_transaction()


def _parse_optional_query_text(
    request: Request,
    name: str,
    *,
    lowercase: bool = False,
) -> tuple[str | None, Response | None]:
    """Read an optional query string filter, rejecting NUL bytes cleanly with HTTP 400."""
    raw = request.query_params.get(name)
    if raw is None:
        return None, None
    if "\x00" in raw:
        return None, error_response(f"Invalid '{name}' query parameter: NUL bytes are not allowed.", status_code=400)
    cleaned = raw.strip()
    if not cleaned:
        return None, None
    return (cleaned.lower() if lowercase else cleaned), None


def _initial_rebuild_branches(repo: RepoRecord) -> list[str]:
    """Return exact tracked branches plus repo.default_branch when matched by a glob-only pattern."""
    branches = [pat for pat in repo.tracked_branches if "*" not in pat and "?" not in pat]
    if repo.default_branch not in branches and any(
        match_branch_pattern(repo.default_branch, pat) for pat in repo.tracked_branches
    ):
        branches.insert(0, repo.default_branch)
    return branches


def _actor_for_request(request: Request, principal: AuthenticatedPrincipal) -> str:
    return sanitize_actor_header(request.headers.get("x-eidos-actor"), fallback=principal.actor_label)


def _validate_api_base_url(url: str, *, runtime: ApiIndexRuntime) -> str:
    """Validate an optional discovery api_base_url using SSRF rules and report errors under 'api_base_url'."""
    try:
        return validate_clone_url(
            url.strip().rstrip("/"),
            allow_local_paths=False,
            allow_private_host=runtime.allow_private_clone_hosts,
            allow_loopback=runtime.allow_loopback_clone_hosts,
        )
    except ValueError as exc:
        raise ValueError(str(exc).replace("'clone_url'", "'api_base_url'")) from exc


def _repo_auth_mode(repo: RepoRecord) -> str:
    if repo.credential_profile_id is not None:
        return "profile"
    if repo.github_app_id is not None:
        return "github_app"
    if repo.token_env:
        return "pat"
    return "none"


def _discovery_source_auth_mode(source: DiscoverySourceRecord) -> str:
    if source.credential_profile_id is not None:
        return "profile"
    if source.token_env:
        return "pat"
    return "none"


def _repo_model_to_upsert_input(
    model: RepoCreateRequest,
    *,
    runtime: ApiIndexRuntime,
) -> tuple[RepoUpsertInput, bool]:
    """Convert a validated RepoCreateRequest/RepoBulkItem into RepoUpsertInput with runtime SSRF & env-ref policy."""
    forge = cast(ForgeKind, model.forge)
    default_branch = model.default_branch or "main"
    tracked_branches = (
        validate_tracked_branches(model.tracked_branches, default_branch=default_branch)
        if model.tracked_branches is not None
        else None
    )

    if model.clone_url is None or not model.clone_url.strip():
        if forge == "bare_git":
            raise ValueError("'clone_url' is required when forge='bare_git'.")
        clone_url = default_clone_url_for_repo(forge, model.slug)
    else:
        clone_url = validate_clone_url(
            model.clone_url.strip(),
            forge=forge,
            allow_local_paths=False,
            allow_private_host=runtime.allow_private_clone_hosts,
            allow_loopback=runtime.allow_loopback_clone_hosts,
        )

    token_env = validate_secret_env_ref(
        model.token_env,
        label="token_env",
        allowed_envs=runtime.allowed_secret_envs,
    )
    webhook_secret_env = validate_secret_env_ref(
        model.webhook_secret_env,
        label="webhook_secret_env",
        allowed_envs=runtime.allowed_secret_envs,
    )
    validate_auth_profile_exclusivity(
        forge=forge,
        credential_profile_id=model.credential_profile_id,
        token_env=token_env,
        app_id=model.github_app_id,
        installation_id=model.github_app_installation_id,
        private_key_env=model.github_app_private_key_env,
        private_key_file=model.github_app_private_key_file,
    )
    github_app_cfg = validate_github_app_config(
        forge=forge,
        token_env=token_env,
        app_id=model.github_app_id,
        installation_id=model.github_app_installation_id,
        private_key_env=model.github_app_private_key_env,
        private_key_file=model.github_app_private_key_file,
        allowed_envs=runtime.allowed_secret_envs,
        allowed_secret_file_dirs=runtime.allowed_secret_file_dirs,
    )
    validate_repo_bounds(
        history_depth=model.history_depth,
        max_snapshots=model.max_snapshots,
        poll_interval_seconds=model.poll_interval_seconds,
    )
    update_auth = bool(
        model.model_fields_set
        & {
            "credential_profile_id",
            "token_env",
            "github_app_id",
            "github_app_installation_id",
            "github_app_private_key_env",
            "github_app_private_key_file",
        }
    )
    return (
        RepoUpsertInput(
            forge=forge,
            slug=model.slug,
            default_branch=default_branch,
            tracked_branches=tracked_branches,
            clone_url=clone_url,
            token_env=token_env,
            webhook_secret_env=webhook_secret_env,
            enabled=model.enabled,
            index_enabled=model.index_enabled,
            portal_enabled=model.portal_enabled,
            history_depth=model.history_depth,
            max_snapshots=model.max_snapshots,
            poll_interval_seconds=model.poll_interval_seconds,
            github_app_id=github_app_cfg.app_id if github_app_cfg is not None else None,
            github_app_installation_id=github_app_cfg.installation_id if github_app_cfg is not None else None,
            github_app_private_key_env=github_app_cfg.private_key_env if github_app_cfg is not None else None,
            github_app_private_key_file=github_app_cfg.private_key_file if github_app_cfg is not None else None,
            credential_profile_id=model.credential_profile_id,
            update_auth=update_auth,
        ),
        model.trigger_rebuild,
    )


async def _enrich_repo(
    runtime: ApiIndexRuntime,
    repo: RepoRecord,
    *,
    active_jobs: Mapping[int, list[IndexJobRecord]] | None = None,
) -> dict[str, Any]:
    branch_snaps_map = await runtime.store.get_branch_latest_snapshots_for_repos([repo.id])
    branch_snaps = branch_snaps_map.get(repo.id, [])
    latest = next((s for s in branch_snaps if s.branch == repo.default_branch), None)
    counts = await runtime.store.count_snapshots_for_repos([repo.id])
    if active_jobs is not None:
        repo_active_jobs = active_jobs.get(repo.id, [])
    else:
        active_by_repo = await runtime.store.get_active_jobs_for_repos([repo.id])
        repo_active_jobs = active_by_repo.get(repo.id, [])
    cred_profile = (
        await runtime.store.get_forge_credential(repo.credential_profile_id)
        if repo.credential_profile_id is not None
        else None
    )
    return serialize_admin_repo(
        repo,
        credential_profile=cred_profile,
        latest_snapshot=latest,
        branch_snapshots=branch_snaps,
        snapshot_count=counts.get(repo.id, 0),
        active_jobs=repo_active_jobs,
    )


def build_admin_router(runtime: ApiIndexRuntime) -> APIRouter:
    """Build FastAPI APIRouter for all /v1/admin/* endpoints guarded by admin role and append-only audit logging."""
    router = APIRouter()

    @router.get("/v1/admin/overview")
    async def admin_overview(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        async def _check_db() -> tuple[bool, str | None]:
            try:
                ok = await asyncio.wait_for(
                    runtime.store.check_health(),
                    timeout=max(0.05, runtime.readyz_probe_timeout_seconds),
                )
                return bool(ok), (None if ok else "Database schema or connection unavailable.")
            except Exception as exc:
                return False, redact_secrets(str(exc))[:300]

        async def _check_storage() -> tuple[bool, str | None]:
            timeout = max(0.05, runtime.readyz_probe_timeout_seconds)
            try:
                if isinstance(runtime.snapshot_store, S3SnapshotStore):
                    coro = runtime.snapshot_store.check_health(timeout_seconds=timeout)
                else:
                    coro = runtime.snapshot_store.check_health()
                ok = await asyncio.wait_for(coro, timeout=timeout)
                return bool(ok), None
            except Exception as exc:
                return False, redact_secrets(str(exc))[:300]

        # Probe DB health BEFORE running overview DB queries so DB-unhealthy status is reachable without 500.
        (db_healthy, db_error), (storage_healthy, storage_error) = await asyncio.gather(
            _check_db(),
            _check_storage(),
        )

        if db_healthy:
            try:
                stats, settings, repos_indexed = await asyncio.gather(
                    runtime.store.get_queue_stats(),
                    get_effective_settings(runtime.store),
                    runtime.store.count_indexed_repos(),
                )
            except Exception as exc:
                db_healthy = False
                db_error = redact_secrets(str(exc))[:300]
                stats = QueueStats(
                    repos_total=0,
                    repos_enabled=0,
                    snapshots_total=0,
                    active_tokens=0,
                    jobs_queued=0,
                    jobs_running=0,
                    jobs_succeeded=0,
                    jobs_failed=0,
                    jobs_cancelled=0,
                )
                settings = default_server_settings()
                repos_indexed = 0
        else:
            stats = QueueStats(
                repos_total=0,
                repos_enabled=0,
                snapshots_total=0,
                active_tokens=0,
                jobs_queued=0,
                jobs_running=0,
                jobs_succeeded=0,
                jobs_failed=0,
                jobs_cancelled=0,
            )
            settings = default_server_settings()
            repos_indexed = 0

        embed_health = await runtime.embed_proxy.check_health(embeddings_enabled_setting=settings.enable_embeddings)

        if isinstance(runtime.snapshot_store, S3SnapshotStore):
            storage_summary: dict[str, Any] = {
                "backend": "s3",
                "healthy": storage_healthy,
                "bucket": runtime.snapshot_store.config.bucket,
                "endpoint": runtime.snapshot_store.config.endpoint_url,
                "error": storage_error,
            }
        else:
            root_dir = getattr(runtime.snapshot_store, "root_dir", None)
            storage_summary = {
                "backend": "filesystem",
                "healthy": storage_healthy,
                "bucket": None,
                "endpoint": str(root_dir) if root_dir is not None else None,
                "error": storage_error,
            }

        return orjson_response(
            {
                "repos_total": stats.repos_total,
                "repos_enabled": stats.repos_enabled,
                "repos_indexed": repos_indexed,
                "snapshots_total": stats.snapshots_total,
                "jobs_queued": stats.jobs_queued,
                "jobs_running": stats.jobs_running,
                "jobs_succeeded": stats.jobs_succeeded,
                "jobs_failed": stats.jobs_failed,
                "jobs_cancelled": stats.jobs_cancelled,
                "tokens_active": stats.active_tokens,
                "storage": storage_summary,
                "embed_service": embed_health.to_dict(),
                "database": {"healthy": db_healthy, "error": db_error},
                "settings": serialize_settings(settings),
            }
        )

    @router.get("/v1/admin/repos")
    async def admin_list_repos(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=50, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        q, q_err = _parse_optional_query_text(request, "q")
        if q_err is not None:
            return q_err
        forge_raw = (request.query_params.get("forge") or "").strip().lower()
        forge_filter: ForgeKind | None = None
        if forge_raw:
            if forge_raw not in VALID_FORGES:
                return error_response(
                    f"Invalid 'forge' filter; expected one of {sorted(VALID_FORGES)}.",
                    status_code=400,
                )
            forge_filter = cast(ForgeKind, forge_raw)

        enabled_raw = (request.query_params.get("enabled") or "").strip().lower()
        enabled_filter: bool | None = None
        if enabled_raw:
            if enabled_raw == "true":
                enabled_filter = True
            elif enabled_raw == "false":
                enabled_filter = False
            else:
                return error_response("Invalid 'enabled' filter; expected 'true' or 'false'.", status_code=400)

        total, page_repos = await asyncio.gather(
            runtime.store.count_repos(search=q, forge=forge_filter, enabled=enabled_filter),
            runtime.store.list_repos(
                search=q,
                forge=forge_filter,
                enabled=enabled_filter,
                limit=limit,
                offset=offset,
            ),
        )
        if page_repos:
            page_ids = [repo.id for repo in page_repos]
            profile_ids = sorted({r.credential_profile_id for r in page_repos if r.credential_profile_id is not None})
            branch_snaps_by_repo, counts_by_repo, active_jobs_by_repo = await asyncio.gather(
                runtime.store.get_branch_latest_snapshots_for_repos(page_ids),
                runtime.store.count_snapshots_for_repos(page_ids),
                runtime.store.get_active_jobs_for_repos(page_ids),
            )
            profiles_by_id = await runtime.store.get_forge_credentials_by_ids(profile_ids) if profile_ids else {}
            items = [
                serialize_admin_repo(
                    repo,
                    credential_profile=(
                        profiles_by_id.get(repo.credential_profile_id)
                        if repo.credential_profile_id is not None
                        else None
                    ),
                    latest_snapshot=next(
                        (s for s in branch_snaps_by_repo.get(repo.id, ()) if s.branch == repo.default_branch),
                        None,
                    ),
                    branch_snapshots=branch_snaps_by_repo.get(repo.id, ()),
                    snapshot_count=counts_by_repo.get(repo.id, 0),
                    active_jobs=active_jobs_by_repo.get(repo.id, ()),
                )
                for repo in page_repos
            ]
        else:
            items = []

        return orjson_response({"items": items, "total": total, "limit": limit, "offset": offset})

    @router.post("/v1/admin/repos")
    async def admin_create_repo(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            repo_req = RepoCreateRequest.model_validate(payload_or_err)
            item, trigger_rebuild = _repo_model_to_upsert_input(repo_req, runtime=runtime)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        active_job: IndexJobRecord | None = None
        enqueued_jobs: list[IndexJobRecord] = []
        enqueued_branches: list[str] = []
        try:
            async with _store_transaction(runtime.store):
                repo = await runtime.store.create_repo(
                    forge=item.forge,
                    slug=item.slug,
                    default_branch=item.default_branch,
                    tracked_branches=item.tracked_branches,
                    clone_url=item.clone_url,
                    token_env=item.token_env,
                    webhook_secret_env=item.webhook_secret_env,
                    enabled=item.enabled,
                    index_enabled=item.index_enabled,
                    portal_enabled=item.portal_enabled,
                    history_depth=item.history_depth,
                    max_snapshots=item.max_snapshots,
                    poll_interval_seconds=item.poll_interval_seconds,
                    github_app_id=item.github_app_id,
                    github_app_installation_id=item.github_app_installation_id,
                    github_app_private_key_env=item.github_app_private_key_env,
                    github_app_private_key_file=item.github_app_private_key_file,
                    credential_profile_id=item.credential_profile_id,
                )
                if trigger_rebuild and repo.enabled and repo.index_enabled:
                    for exact_branch in _initial_rebuild_branches(repo):
                        job = await runtime.store.enqueue_job(
                            repo.id,
                            branch=exact_branch,
                            trigger_source="admin",
                        )
                        enqueued_jobs.append(job)
                        enqueued_branches.append(exact_branch)
                        if active_job is None or exact_branch == repo.default_branch:
                            active_job = job
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="repo.create",
                    target_type="repo",
                    target_id=str(repo.id),
                    details={
                        "forge": repo.forge,
                        "slug": repo.slug,
                        "default_branch": repo.default_branch,
                        "tracked_branches": list(repo.tracked_branches),
                        "auth_mode": _repo_auth_mode(repo),
                        "credential_profile_id": repo.credential_profile_id,
                        "trigger_rebuild": trigger_rebuild,
                        "enqueued_branches": enqueued_branches,
                        "job_id": active_job.id if active_job is not None else None,
                    },
                )
        except KeyError:
            return error_response("Repository was removed concurrently.", status_code=404)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)

        cred_profile = (
            await runtime.store.get_forge_credential(repo.credential_profile_id)
            if repo.credential_profile_id is not None
            else None
        )
        return orjson_response(
            serialize_admin_repo(
                repo,
                credential_profile=cred_profile,
                latest_snapshot=None,
                branch_snapshots=[],
                snapshot_count=0,
                active_job=active_job,
                active_jobs=enqueued_jobs,
            ),
            status_code=201,
        )

    # Register /v1/admin/repos/bulk BEFORE /v1/admin/repos/{repo_id} so static path wins cleanly.
    @router.post("/v1/admin/repos/bulk")
    async def admin_bulk_upsert_repos(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_bulk_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            bulk_req = RepoBulkRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        if len(bulk_req.repos) > runtime.max_bulk_repos:
            return error_response(
                f"Bulk upsert supports at most {runtime.max_bulk_repos} repositories per request.",
                status_code=400,
            )

        validated_items: list[RepoUpsertInput] = []
        per_key_trigger: dict[tuple[str, str], bool] = {}
        validation_errors: list[dict[str, Any]] = []
        for idx, raw_item in enumerate(bulk_req.repos):
            if not isinstance(raw_item, Mapping):
                validation_errors.append({"index": idx, "error": "Repository entry must be a JSON object."})
                continue
            slug_hint = raw_item.get("slug")
            try:
                parsed_item = RepoBulkItem.model_validate(raw_item)
                item, item_trigger = _repo_model_to_upsert_input(parsed_item, runtime=runtime)
            except ValidationError as exc:
                validation_errors.append(
                    {
                        "index": idx,
                        "slug": slug_hint if isinstance(slug_hint, str) else None,
                        "error": format_validation_error(exc),
                    }
                )
                continue
            except ValueError as exc:
                validation_errors.append(
                    {
                        "index": idx,
                        "slug": slug_hint if isinstance(slug_hint, str) else None,
                        "error": str(exc),
                    }
                )
                continue
            validated_items.append(item)
            key = (item.forge, item.slug)
            per_key_trigger[key] = per_key_trigger.get(key, False) or item_trigger

        if validation_errors:
            return error_response(
                f"Bulk import validation failed for {len(validation_errors)} item(s).",
                status_code=400,
                extra={"errors": validation_errors},
            )

        jobs_enqueued = 0
        enqueued_by_repo: dict[int, tuple[IndexJobRecord | None, list[IndexJobRecord]]] = {}
        try:
            async with _store_transaction(runtime.store):
                upserted = await runtime.store.bulk_upsert_repos(validated_items)
                created = sum(1 for _, is_new in upserted if is_new)
                updated = len(upserted) - created
                for repo, _is_new in sorted(upserted, key=lambda pair: pair[0].id):
                    should_trigger = bulk_req.trigger_rebuild or per_key_trigger.get((repo.forge, repo.slug), False)
                    active_job: IndexJobRecord | None = None
                    enqueued_jobs: list[IndexJobRecord] = []
                    if should_trigger and repo.enabled and repo.index_enabled:
                        for exact_branch in _initial_rebuild_branches(repo):
                            job = await runtime.store.enqueue_job(
                                repo.id,
                                branch=exact_branch,
                                trigger_source="bulk",
                            )
                            enqueued_jobs.append(job)
                            jobs_enqueued += 1
                            if active_job is None or exact_branch == repo.default_branch:
                                active_job = job
                    enqueued_by_repo[repo.id] = (active_job, enqueued_jobs)
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="repo.bulk_upsert",
                    target_type="repo",
                    target_id="bulk",
                    details={
                        "total": len(upserted),
                        "created": created,
                        "updated": updated,
                        "jobs_enqueued": jobs_enqueued,
                    },
                )
        except KeyError:
            return error_response("One or more repositories were removed concurrently.", status_code=404)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)

        upserted_profile_ids = sorted(
            {repo.credential_profile_id for repo, _ in upserted if repo.credential_profile_id is not None}
        )
        profiles_by_id = (
            await runtime.store.get_forge_credentials_by_ids(upserted_profile_ids) if upserted_profile_ids else {}
        )
        serialized_items: list[dict[str, Any]] = []
        for repo, _is_new in upserted:
            repo_active_job, repo_enqueued_jobs = enqueued_by_repo.get(repo.id, (None, []))
            serialized_items.append(
                serialize_admin_repo(
                    repo,
                    credential_profile=(
                        profiles_by_id.get(repo.credential_profile_id)
                        if repo.credential_profile_id is not None
                        else None
                    ),
                    active_job=repo_active_job,
                    active_jobs=repo_enqueued_jobs if repo_enqueued_jobs else None,
                )
            )

        return orjson_response(
            {
                "created": created,
                "updated": updated,
                "jobs_enqueued": jobs_enqueued,
                "items": serialized_items,
                "errors": [],
            }
        )

    @router.get("/v1/admin/repos/{repo_id}")
    async def admin_get_repo(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)

        enriched = await _enrich_repo(runtime, repo)
        snapshots = await runtime.store.list_snapshots(repo.id, limit=50)
        enriched["snapshots"] = [serialize_snapshot(snap) for snap in snapshots]
        return orjson_response(enriched)

    @router.patch("/v1/admin/repos/{repo_id}")
    async def admin_update_repo(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        existing = await runtime.store.get_repo(parsed_repo_id)
        if existing is None:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err
        payload = payload_or_err

        try:
            update_req = RepoUpdateRequest.model_validate(payload)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        fields_set = update_req.model_fields_set
        try:
            if update_req.forge is not None and update_req.forge != existing.forge:
                raise ValueError("Repository 'forge' cannot be modified after creation.")

            clone_url: str | None = None
            clear_clone_url = False
            if "clone_url" in fields_set:
                if update_req.clone_url is None or not update_req.clone_url.strip():
                    if existing.forge == "bare_git":
                        raise ValueError("'clone_url' cannot be cleared when forge='bare_git'.")
                    clear_clone_url = True
                else:
                    clone_url = validate_clone_url(
                        update_req.clone_url.strip(),
                        forge=existing.forge,
                        allow_local_paths=False,
                        allow_private_host=runtime.allow_private_clone_hosts,
                        allow_loopback=runtime.allow_loopback_clone_hosts,
                    )

            token_env: str | None = None
            clear_token_env = False
            if "token_env" in fields_set:
                if update_req.token_env is None or not update_req.token_env.strip():
                    clear_token_env = True
                else:
                    token_env = validate_secret_env_ref(
                        update_req.token_env,
                        label="token_env",
                        allowed_envs=runtime.allowed_secret_envs,
                    )

            webhook_secret_env: str | None = None
            clear_webhook_secret_env = False
            if "webhook_secret_env" in fields_set:
                if update_req.webhook_secret_env is None or not update_req.webhook_secret_env.strip():
                    clear_webhook_secret_env = True
                else:
                    webhook_secret_env = validate_secret_env_ref(
                        update_req.webhook_secret_env,
                        label="webhook_secret_env",
                        allowed_envs=runtime.allowed_secret_envs,
                    )

            credential_profile_id = update_req.credential_profile_id
            clear_credential_profile_id = (
                "credential_profile_id" in fields_set and update_req.credential_profile_id is None
            )

            tracked_branches_arg: list[str] | None = None
            clear_tracked_branches = False
            if "tracked_branches" in fields_set:
                if not update_req.tracked_branches:
                    clear_tracked_branches = True
                else:
                    effective_default = update_req.default_branch or existing.default_branch
                    tracked_branches_arg = list(
                        validate_tracked_branches(update_req.tracked_branches, default_branch=effective_default)
                    )

            github_app_id = update_req.github_app_id
            clear_github_app_id = "github_app_id" in fields_set and update_req.github_app_id is None
            github_app_installation_id = update_req.github_app_installation_id
            clear_github_app_installation_id = (
                "github_app_installation_id" in fields_set and update_req.github_app_installation_id is None
            )

            github_app_private_key_env: str | None = None
            clear_github_app_private_key_env = False
            if "github_app_private_key_env" in fields_set:
                if update_req.github_app_private_key_env is None or not update_req.github_app_private_key_env.strip():
                    clear_github_app_private_key_env = True
                else:
                    github_app_private_key_env = update_req.github_app_private_key_env

            github_app_private_key_file: str | None = None
            clear_github_app_private_key_file = False
            if "github_app_private_key_file" in fields_set:
                if update_req.github_app_private_key_file is None or not update_req.github_app_private_key_file.strip():
                    clear_github_app_private_key_file = True
                else:
                    github_app_private_key_file = update_req.github_app_private_key_file

            auth_fields_touched = bool(
                fields_set
                & {
                    "forge",
                    "credential_profile_id",
                    "token_env",
                    "github_app_id",
                    "github_app_installation_id",
                    "github_app_private_key_env",
                    "github_app_private_key_file",
                }
            )
            if auth_fields_touched:
                effective_profile_id = (
                    None
                    if clear_credential_profile_id
                    else (
                        credential_profile_id if credential_profile_id is not None else existing.credential_profile_id
                    )
                )
                effective_token_env = (
                    None if clear_token_env else (token_env if token_env is not None else existing.token_env)
                )
                effective_app_id = (
                    None
                    if clear_github_app_id
                    else (github_app_id if github_app_id is not None else existing.github_app_id)
                )
                effective_install_id = (
                    None
                    if clear_github_app_installation_id
                    else (
                        github_app_installation_id
                        if github_app_installation_id is not None
                        else existing.github_app_installation_id
                    )
                )
                effective_key_env = (
                    None
                    if clear_github_app_private_key_env
                    else (
                        github_app_private_key_env
                        if github_app_private_key_env is not None
                        else existing.github_app_private_key_env
                    )
                )
                effective_key_file = (
                    None
                    if clear_github_app_private_key_file
                    else (
                        github_app_private_key_file
                        if github_app_private_key_file is not None
                        else existing.github_app_private_key_file
                    )
                )
                validate_auth_profile_exclusivity(
                    forge=existing.forge,
                    credential_profile_id=effective_profile_id,
                    token_env=effective_token_env,
                    app_id=effective_app_id,
                    installation_id=effective_install_id,
                    private_key_env=effective_key_env,
                    private_key_file=effective_key_file,
                )
                validated_app_cfg = validate_github_app_config(
                    forge=existing.forge,
                    token_env=effective_token_env,
                    app_id=effective_app_id,
                    installation_id=effective_install_id,
                    private_key_env=effective_key_env,
                    private_key_file=effective_key_file,
                    allowed_envs=runtime.allowed_secret_envs,
                    allowed_secret_file_dirs=runtime.allowed_secret_file_dirs,
                )
                if validated_app_cfg is not None:
                    if github_app_private_key_env is not None:
                        github_app_private_key_env = validated_app_cfg.private_key_env
                    if github_app_private_key_file is not None:
                        github_app_private_key_file = validated_app_cfg.private_key_file
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        try:
            async with _store_transaction(runtime.store):
                updated = await runtime.store.update_repo(
                    parsed_repo_id,
                    default_branch=update_req.default_branch,
                    tracked_branches=tracked_branches_arg,
                    clear_tracked_branches=clear_tracked_branches,
                    clone_url=clone_url,
                    clear_clone_url=clear_clone_url,
                    token_env=token_env,
                    clear_token_env=clear_token_env,
                    webhook_secret_env=webhook_secret_env,
                    clear_webhook_secret_env=clear_webhook_secret_env,
                    enabled=update_req.enabled,
                    index_enabled=update_req.index_enabled,
                    portal_enabled=update_req.portal_enabled,
                    clear_portal_enabled="portal_enabled" in fields_set and update_req.portal_enabled is None,
                    history_depth=update_req.history_depth,
                    clear_history_depth="history_depth" in fields_set and update_req.history_depth is None,
                    max_snapshots=update_req.max_snapshots,
                    clear_max_snapshots="max_snapshots" in fields_set and update_req.max_snapshots is None,
                    poll_interval_seconds=update_req.poll_interval_seconds,
                    clear_poll_interval_seconds=(
                        "poll_interval_seconds" in fields_set and update_req.poll_interval_seconds is None
                    ),
                    github_app_id=github_app_id,
                    clear_github_app_id=clear_github_app_id,
                    github_app_installation_id=github_app_installation_id,
                    clear_github_app_installation_id=clear_github_app_installation_id,
                    github_app_private_key_env=github_app_private_key_env,
                    clear_github_app_private_key_env=clear_github_app_private_key_env,
                    github_app_private_key_file=github_app_private_key_file,
                    clear_github_app_private_key_file=clear_github_app_private_key_file,
                    credential_profile_id=credential_profile_id,
                    clear_credential_profile_id=clear_credential_profile_id,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="repo.update",
                    target_type="repo",
                    target_id=str(parsed_repo_id),
                    details={
                        "slug": updated.slug,
                        "fields": sorted(fields_set),
                        "auth_mode": _repo_auth_mode(updated),
                        "credential_profile_id": updated.credential_profile_id,
                    },
                )
        except KeyError:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)
        return orjson_response(await _enrich_repo(runtime, updated))

    @router.delete("/v1/admin/repos/{repo_id}")
    async def admin_delete_repo(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        existing = await runtime.store.get_repo(parsed_repo_id)
        if existing is None:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)

        async with _store_transaction(runtime.store):
            deleted = await runtime.store.delete_repo(parsed_repo_id)
            if not deleted:
                return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)

            await runtime.store.append_audit_event(
                actor=actor,
                action="repo.delete",
                target_type="repo",
                target_id=str(parsed_repo_id),
                details={"forge": existing.forge, "slug": existing.slug},
            )
        return orjson_response({"deleted": True, "repo_id": parsed_repo_id})

    @router.post("/v1/admin/repos/{repo_id}/rebuild")
    async def admin_rebuild_repo(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes, allow_empty=True)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            rebuild_req = RebuildRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        priority = 50 if rebuild_req.priority is None else rebuild_req.priority
        try:
            async with _store_transaction(runtime.store):
                job = await runtime.store.enqueue_job(
                    parsed_repo_id,
                    requested_sha=rebuild_req.sha,
                    branch=rebuild_req.branch,
                    trigger_source="admin",
                    priority=priority,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="repo.rebuild",
                    target_type="repo",
                    target_id=str(parsed_repo_id),
                    details={
                        "slug": repo.slug,
                        "job_id": job.id,
                        "requested_sha": rebuild_req.sha,
                        "branch": job.branch,
                        "priority": priority,
                    },
                )
        except KeyError:
            return error_response(f"Repository {parsed_repo_id} not found.", status_code=404)
        return orjson_response({"job": serialize_job(job, repo_slug=repo.slug)}, status_code=202)

    @router.get("/v1/admin/jobs")
    async def admin_list_jobs(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=50, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        raw_status = (request.query_params.get("status") or "").strip().lower()
        status_filter: JobStatus | None = None
        if raw_status:
            if raw_status not in VALID_JOB_STATUSES:
                return error_response(
                    f"Invalid 'status' filter; expected one of {sorted(VALID_JOB_STATUSES)}.",
                    status_code=400,
                )
            status_filter = cast(JobStatus, raw_status)

        raw_repo_id = (request.query_params.get("repo_id") or "").strip()
        repo_id_filter: int | None = None
        if raw_repo_id:
            parsed_rid = parse_positive_int(raw_repo_id, label="repo_id")
            if isinstance(parsed_rid, Response):
                return parsed_rid
            repo_id_filter = parsed_rid

        total, page_jobs = await asyncio.gather(
            runtime.store.count_jobs(repo_id=repo_id_filter, status=status_filter),
            runtime.store.list_jobs(
                repo_id=repo_id_filter,
                status=status_filter,
                limit=limit,
                offset=offset,
            ),
        )

        slug_by_id: dict[int, str] = {}
        if page_jobs:
            page_repo_ids = sorted({job.repo_id for job in page_jobs})
            slug_by_id = await runtime.store.get_repo_slugs_by_ids(page_repo_ids)

        items = [serialize_job(job, repo_slug=slug_by_id.get(job.repo_id)) for job in page_jobs]
        return orjson_response({"items": items, "total": total, "limit": limit, "offset": offset})

    @router.get("/v1/admin/jobs/{job_id}")
    async def admin_get_job(request: Request, job_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        job_id_or_err = parse_positive_int(job_id, label="job_id")
        if isinstance(job_id_or_err, Response):
            return job_id_or_err
        parsed_job_id = job_id_or_err

        job = await runtime.store.get_job(parsed_job_id)
        if job is None:
            return error_response(f"Index job {parsed_job_id} not found.", status_code=404)

        repo = await runtime.store.get_repo(job.repo_id)
        return orjson_response(serialize_job(job, repo_slug=repo.slug if repo is not None else None))

    @router.post("/v1/admin/jobs/{job_id}/retry")
    async def admin_retry_job(request: Request, job_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        job_id_or_err = parse_positive_int(job_id, label="job_id")
        if isinstance(job_id_or_err, Response):
            return job_id_or_err
        parsed_job_id = job_id_or_err

        try:
            async with _store_transaction(runtime.store):
                retried = await runtime.store.retry_job(parsed_job_id)
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="job.retry",
                    target_type="index_job",
                    target_id=str(parsed_job_id),
                    details={"new_job_id": retried.id, "repo_id": retried.repo_id},
                )
        except KeyError:
            return error_response(f"Index job {parsed_job_id} not found.", status_code=404)
        except JobStateConflictError as exc:
            return error_response(str(exc), status_code=409)

        repo = await runtime.store.get_repo(retried.repo_id)
        return orjson_response(
            {"job": serialize_job(retried, repo_slug=repo.slug if repo is not None else None)},
            status_code=202,
        )

    @router.post("/v1/admin/jobs/{job_id}/cancel")
    async def admin_cancel_job(request: Request, job_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        job_id_or_err = parse_positive_int(job_id, label="job_id")
        if isinstance(job_id_or_err, Response):
            return job_id_or_err
        parsed_job_id = job_id_or_err

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes, allow_empty=True)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            cancel_req = CancelJobRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        reason = (
            cancel_req.reason.strip()[:500]
            if cancel_req.reason is not None and cancel_req.reason.strip()
            else "Cancelled by admin"
        )

        try:
            async with _store_transaction(runtime.store):
                cancelled = await runtime.store.cancel_job(parsed_job_id, reason=reason)
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="job.cancel",
                    target_type="index_job",
                    target_id=str(parsed_job_id),
                    details={"repo_id": cancelled.repo_id, "reason": reason},
                )
        except KeyError:
            return error_response(f"Index job {parsed_job_id} not found.", status_code=404)
        except JobStateConflictError as exc:
            return error_response(str(exc), status_code=409)

        repo = await runtime.store.get_repo(cancelled.repo_id)
        return orjson_response({"job": serialize_job(cancelled, repo_slug=repo.slug if repo is not None else None)})

    @router.get("/v1/admin/tokens")
    async def admin_list_tokens(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=200, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        include_revoked_raw = (request.query_params.get("include_revoked") or "true").strip().lower()
        if include_revoked_raw not in ("true", "false"):
            return error_response("Invalid 'include_revoked'; expected 'true' or 'false'.", status_code=400)
        include_revoked = include_revoked_raw == "true"

        total, page_tokens = await asyncio.gather(
            runtime.store.count_api_tokens(include_revoked=include_revoked),
            runtime.store.list_api_tokens(
                include_revoked=include_revoked,
                limit=limit,
                offset=offset,
            ),
        )
        return orjson_response(
            {
                "items": [serialize_token(tok) for tok in page_tokens],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    @router.post("/v1/admin/tokens")
    async def admin_create_token(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            token_req = TokenCreateRequest.model_validate(payload_or_err)
            expires_at = token_req.parse_expires_at()
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        role = cast(TokenRole, token_req.role)
        scope_mode = cast(TokenScopeMode, token_req.scope_mode)
        plaintext_token, token_prefix, token_hash = generate_api_token(role)
        try:
            async with _store_transaction(runtime.store):
                record = await runtime.store.create_api_token(
                    name=token_req.name,
                    token_prefix=token_prefix,
                    token_hash=token_hash,
                    role=role,
                    scope_mode=scope_mode,
                    repo_ids=token_req.repo_ids or [],
                    rate_limit_rpm=token_req.rate_limit_rpm,
                    expires_at=expires_at,
                    created_by=actor,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="token.create",
                    target_type="api_token",
                    target_id=str(record.id),
                    details={
                        "name": record.name,
                        "token_prefix": record.token_prefix,
                        "role": record.role,
                        "scope_mode": record.scope_mode,
                        "repo_ids": list(record.repo_ids),
                        "rate_limit_rpm": record.rate_limit_rpm,
                        "expires_at": format_iso(record.expires_at),
                    },
                )
        except (KeyError, ValueError) as exc:
            return error_response(str(exc), status_code=400)
        return orjson_response(
            {
                "token": serialize_token(record),
                "plaintext_token": plaintext_token,
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @router.delete("/v1/admin/tokens/{token_id}")
    async def admin_revoke_token(request: Request, token_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        token_id_or_err = parse_positive_int(token_id, label="token_id")
        if isinstance(token_id_or_err, Response):
            return token_id_or_err
        parsed_token_id = token_id_or_err

        async with _store_transaction(runtime.store):
            revoked = await runtime.store.revoke_api_token(parsed_token_id)
            if revoked is None:
                return error_response(f"API token {parsed_token_id} not found.", status_code=404)

            await runtime.store.append_audit_event(
                actor=actor,
                action="token.revoke",
                target_type="api_token",
                target_id=str(parsed_token_id),
                details={"name": revoked.name, "token_prefix": revoked.token_prefix},
            )
        return orjson_response({"revoked": True, "token_id": parsed_token_id, "token": serialize_token(revoked)})

    @router.get("/v1/admin/settings")
    async def admin_get_settings(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        settings = await get_effective_settings(runtime.store)
        return orjson_response(serialize_settings(settings))

    @router.put("/v1/admin/settings")
    async def admin_update_settings(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err
        payload = payload_or_err

        try:
            settings_req = SettingsUpdateRequest.model_validate(payload)
            validate_server_settings_bounds(
                default_history_depth=settings_req.default_history_depth,
                default_max_snapshots=settings_req.default_max_snapshots,
                default_poll_interval_seconds=settings_req.default_poll_interval_seconds,
                default_rate_limit_rpm=settings_req.default_rate_limit_rpm,
                presigned_ttl_seconds=settings_req.presigned_ttl_seconds,
            )
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        clear_public_api_url = "public_api_url" in settings_req.model_fields_set and settings_req.public_api_url is None
        async with _store_transaction(runtime.store):
            updated = await runtime.store.update_server_settings(
                enable_embeddings=settings_req.enable_embeddings,
                default_history_depth=settings_req.default_history_depth,
                default_max_snapshots=settings_req.default_max_snapshots,
                default_poll_interval_seconds=settings_req.default_poll_interval_seconds,
                public_api_url=settings_req.public_api_url,
                clear_public_api_url=clear_public_api_url,
                default_rate_limit_rpm=settings_req.default_rate_limit_rpm,
                presigned_redirect_enabled=settings_req.presigned_redirect_enabled,
                presigned_ttl_seconds=settings_req.presigned_ttl_seconds,
                portal_enabled=settings_req.portal_enabled,
            )
            await runtime.store.append_audit_event(
                actor=actor,
                action="settings.update",
                target_type="server_settings",
                target_id="1",
                details={"fields": sorted(settings_req.model_fields_set)},
            )
        return orjson_response(serialize_settings(updated))

    @router.get("/v1/admin/audit")
    async def admin_list_audit(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=50, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        actor_filter, actor_err = _parse_optional_query_text(request, "actor", lowercase=True)
        if actor_err is not None:
            return actor_err
        action_filter, action_err = _parse_optional_query_text(request, "action")
        if action_err is not None:
            return action_err
        target_type_filter, target_err = _parse_optional_query_text(request, "target_type")
        if target_err is not None:
            return target_err

        total, page_events = await asyncio.gather(
            runtime.store.count_audit_events(
                actor=actor_filter,
                target_type=target_type_filter,
                action=action_filter,
            ),
            runtime.store.list_audit_events(
                actor=actor_filter,
                target_type=target_type_filter,
                action=action_filter,
                limit=limit,
                offset=offset,
            ),
        )
        return orjson_response(
            {
                "items": [serialize_audit_event(ev) for ev in page_events],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    @router.get("/v1/admin/credentials")
    async def admin_list_credentials(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=50, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        forge_raw = (request.query_params.get("forge") or "").strip().lower()
        forge_filter: DiscoveryForgeKind | None = None
        if forge_raw:
            if forge_raw not in VALID_CREDENTIAL_FORGES:
                return error_response(
                    f"Invalid 'forge' filter; expected one of {sorted(VALID_CREDENTIAL_FORGES)}.",
                    status_code=400,
                )
            forge_filter = cast(DiscoveryForgeKind, forge_raw)

        auth_kind_raw = (request.query_params.get("auth_kind") or "").strip().lower()
        auth_kind_filter: CredentialAuthKind | None = None
        if auth_kind_raw:
            if auth_kind_raw not in VALID_CREDENTIAL_AUTH_KINDS:
                return error_response(
                    f"Invalid 'auth_kind' filter; expected one of {sorted(VALID_CREDENTIAL_AUTH_KINDS)}.",
                    status_code=400,
                )
            auth_kind_filter = cast(CredentialAuthKind, auth_kind_raw)

        total, page_creds = await asyncio.gather(
            runtime.store.count_forge_credentials(forge=forge_filter, auth_kind=auth_kind_filter),
            runtime.store.list_forge_credentials(
                forge=forge_filter,
                auth_kind=auth_kind_filter,
                limit=limit,
                offset=offset,
            ),
        )
        usage_counts = (
            await runtime.store.get_forge_credential_usage_counts([c.id for c in page_creds]) if page_creds else {}
        )
        items = [
            serialize_forge_credential(
                cred,
                repos_count=usage_counts.get(cred.id, (0, 0))[0],
                discovery_sources_count=usage_counts.get(cred.id, (0, 0))[1],
            )
            for cred in page_creds
        ]
        return orjson_response({"items": items, "total": total, "limit": limit, "offset": offset})

    @router.post("/v1/admin/credentials")
    async def admin_create_credential(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            create_req = ForgeCredentialCreateRequest.model_validate(payload_or_err)
            norm_api_base, norm_token_env, app_cfg = validate_forge_credential_profile(
                forge=create_req.forge,
                auth_kind=create_req.auth_kind,
                api_base_url=create_req.api_base_url,
                token_env=create_req.token_env,
                app_id=create_req.github_app_id,
                installation_id=create_req.github_app_installation_id,
                private_key_env=create_req.github_app_private_key_env,
                private_key_file=create_req.github_app_private_key_file,
                allowed_envs=runtime.allowed_secret_envs,
                allowed_secret_file_dirs=runtime.allowed_secret_file_dirs,
                allow_private_host=runtime.allow_private_clone_hosts,
                allow_loopback=runtime.allow_loopback_clone_hosts,
            )
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        try:
            async with _store_transaction(runtime.store):
                cred = await runtime.store.create_forge_credential(
                    name=create_req.name,
                    forge=cast(DiscoveryForgeKind, create_req.forge),
                    auth_kind=cast(CredentialAuthKind, create_req.auth_kind),
                    api_base_url=norm_api_base,
                    token_env=norm_token_env,
                    github_app_id=app_cfg.app_id if app_cfg is not None else None,
                    github_app_installation_id=app_cfg.installation_id if app_cfg is not None else None,
                    github_app_private_key_env=app_cfg.private_key_env if app_cfg is not None else None,
                    github_app_private_key_file=app_cfg.private_key_file if app_cfg is not None else None,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="credential.create",
                    target_type="forge_credential",
                    target_id=str(cred.id),
                    details={
                        "name": cred.name,
                        "forge": cred.forge,
                        "auth_kind": cred.auth_kind,
                    },
                )
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)
        return orjson_response(
            serialize_forge_credential(cred, repos_count=0, discovery_sources_count=0),
            status_code=201,
        )

    @router.get("/v1/admin/credentials/{credential_id}")
    async def admin_get_credential(request: Request, credential_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        cred_id_or_err = parse_positive_int(credential_id, label="credential_id")
        if isinstance(cred_id_or_err, Response):
            return cred_id_or_err

        cred = await runtime.store.get_forge_credential(cred_id_or_err)
        if cred is None:
            return error_response(f"Credential profile {cred_id_or_err} not found.", status_code=404)
        usage_counts = await runtime.store.get_forge_credential_usage_counts([cred.id])
        repos_count, sources_count = usage_counts.get(cred.id, (0, 0))
        return orjson_response(
            serialize_forge_credential(
                cred,
                repos_count=repos_count,
                discovery_sources_count=sources_count,
            )
        )

    @router.patch("/v1/admin/credentials/{credential_id}")
    async def admin_update_credential(request: Request, credential_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        cred_id_or_err = parse_positive_int(credential_id, label="credential_id")
        if isinstance(cred_id_or_err, Response):
            return cred_id_or_err
        parsed_cred_id = cred_id_or_err

        existing = await runtime.store.get_forge_credential(parsed_cred_id)
        if existing is None:
            return error_response(f"Credential profile {parsed_cred_id} not found.", status_code=404)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            update_req = ForgeCredentialUpdateRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        fields_set = update_req.model_fields_set
        if update_req.forge is not None and update_req.forge != existing.forge:
            return error_response("Credential profile 'forge' cannot be modified after creation.", status_code=400)

        api_base_url: str | None = None
        clear_api_base_url = False
        if "api_base_url" in fields_set:
            if update_req.api_base_url is None or not update_req.api_base_url.strip():
                clear_api_base_url = True
            else:
                api_base_url = update_req.api_base_url

        token_env: str | None = None
        clear_token_env = False
        if "token_env" in fields_set:
            if update_req.token_env is None or not update_req.token_env.strip():
                clear_token_env = True
            else:
                token_env = update_req.token_env

        github_app_id = update_req.github_app_id
        clear_github_app_id = "github_app_id" in fields_set and update_req.github_app_id is None
        github_app_installation_id = update_req.github_app_installation_id
        clear_github_app_installation_id = (
            "github_app_installation_id" in fields_set and update_req.github_app_installation_id is None
        )

        github_app_private_key_env: str | None = None
        clear_github_app_private_key_env = False
        if "github_app_private_key_env" in fields_set:
            if update_req.github_app_private_key_env is None or not update_req.github_app_private_key_env.strip():
                clear_github_app_private_key_env = True
            else:
                github_app_private_key_env = update_req.github_app_private_key_env

        github_app_private_key_file: str | None = None
        clear_github_app_private_key_file = False
        if "github_app_private_key_file" in fields_set:
            if update_req.github_app_private_key_file is None or not update_req.github_app_private_key_file.strip():
                clear_github_app_private_key_file = True
            else:
                github_app_private_key_file = update_req.github_app_private_key_file

        try:
            async with _store_transaction(runtime.store):
                updated = await runtime.store.update_forge_credential(
                    parsed_cred_id,
                    name=update_req.name,
                    auth_kind=(
                        cast(CredentialAuthKind, update_req.auth_kind) if update_req.auth_kind is not None else None
                    ),
                    api_base_url=api_base_url,
                    clear_api_base_url=clear_api_base_url,
                    token_env=token_env,
                    clear_token_env=clear_token_env,
                    github_app_id=github_app_id,
                    clear_github_app_id=clear_github_app_id,
                    github_app_installation_id=github_app_installation_id,
                    clear_github_app_installation_id=clear_github_app_installation_id,
                    github_app_private_key_env=github_app_private_key_env,
                    clear_github_app_private_key_env=clear_github_app_private_key_env,
                    github_app_private_key_file=github_app_private_key_file,
                    clear_github_app_private_key_file=clear_github_app_private_key_file,
                    allowed_envs=runtime.allowed_secret_envs,
                    allowed_secret_file_dirs=runtime.allowed_secret_file_dirs,
                    allow_private_host=runtime.allow_private_clone_hosts,
                    allow_loopback=runtime.allow_loopback_clone_hosts,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="credential.update",
                    target_type="forge_credential",
                    target_id=str(updated.id),
                    details={
                        "name": updated.name,
                        "forge": updated.forge,
                        "auth_kind": updated.auth_kind,
                        "fields": sorted(fields_set),
                    },
                )
        except KeyError:
            return error_response(f"Credential profile {parsed_cred_id} not found.", status_code=404)
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)

        usage_counts = await runtime.store.get_forge_credential_usage_counts([updated.id])
        repos_count, sources_count = usage_counts.get(updated.id, (0, 0))
        return orjson_response(
            serialize_forge_credential(
                updated,
                repos_count=repos_count,
                discovery_sources_count=sources_count,
            )
        )

    @router.delete("/v1/admin/credentials/{credential_id}")
    async def admin_delete_credential(request: Request, credential_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        cred_id_or_err = parse_positive_int(credential_id, label="credential_id")
        if isinstance(cred_id_or_err, Response):
            return cred_id_or_err
        parsed_cred_id = cred_id_or_err

        existing = await runtime.store.get_forge_credential(parsed_cred_id)
        if existing is None:
            return error_response(f"Credential profile {parsed_cred_id} not found.", status_code=404)

        try:
            async with _store_transaction(runtime.store):
                deleted = await runtime.store.delete_forge_credential(parsed_cred_id)
                if not deleted:
                    return error_response(f"Credential profile {parsed_cred_id} not found.", status_code=404)

                await runtime.store.append_audit_event(
                    actor=actor,
                    action="credential.delete",
                    target_type="forge_credential",
                    target_id=str(parsed_cred_id),
                    details={"name": existing.name, "forge": existing.forge, "auth_kind": existing.auth_kind},
                )
        except CredentialInUseError as exc:
            return error_response(str(exc), status_code=409)
        return orjson_response({"deleted": True, "credential_id": parsed_cred_id})

    @router.get("/v1/admin/discovery-sources")
    async def admin_list_discovery_sources(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        paging = parse_pagination_params(request, default_limit=50, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        forge_raw = (request.query_params.get("forge") or "").strip().lower()
        forge_filter: DiscoveryForgeKind | None = None
        if forge_raw:
            if forge_raw not in VALID_DISCOVERY_FORGES:
                return error_response(
                    f"Invalid 'forge' filter; expected one of {sorted(VALID_DISCOVERY_FORGES)}.",
                    status_code=400,
                )
            forge_filter = cast(DiscoveryForgeKind, forge_raw)

        enabled_raw = (request.query_params.get("enabled") or "").strip().lower()
        enabled_filter: bool | None = None
        if enabled_raw:
            if enabled_raw == "true":
                enabled_filter = True
            elif enabled_raw == "false":
                enabled_filter = False
            else:
                return error_response("Invalid 'enabled' filter; expected 'true' or 'false'.", status_code=400)

        total, page_sources = await asyncio.gather(
            runtime.store.count_discovery_sources(forge=forge_filter, enabled_only=enabled_filter),
            runtime.store.list_discovery_sources(
                forge=forge_filter,
                enabled_only=enabled_filter,
                limit=limit,
                offset=offset,
            ),
        )
        profile_ids = sorted({s.credential_profile_id for s in page_sources if s.credential_profile_id is not None})
        profiles_by_id = await runtime.store.get_forge_credentials_by_ids(profile_ids) if profile_ids else {}
        return orjson_response(
            {
                "items": [
                    serialize_discovery_source(
                        src,
                        credential_profile=(
                            profiles_by_id.get(src.credential_profile_id)
                            if src.credential_profile_id is not None
                            else None
                        ),
                    )
                    for src in page_sources
                ],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    @router.post("/v1/admin/discovery-sources")
    async def admin_create_discovery_source(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            create_req = DiscoverySourceCreateRequest.model_validate(payload_or_err)
            api_base_url: str | None = None
            if create_req.api_base_url is not None and create_req.api_base_url.strip():
                api_base_url = _validate_api_base_url(create_req.api_base_url, runtime=runtime)
            token_env = validate_secret_env_ref(
                create_req.token_env,
                label="token_env",
                allowed_envs=runtime.allowed_secret_envs,
            )
            webhook_token_env = validate_secret_env_ref(
                create_req.webhook_token_env,
                label="webhook_token_env",
                allowed_envs=runtime.allowed_secret_envs,
            )
            webhook_secret_env = validate_secret_env_ref(
                create_req.webhook_secret_env,
                label="webhook_secret_env",
                allowed_envs=runtime.allowed_secret_envs,
            )
            validate_auth_profile_exclusivity(
                forge=create_req.forge,
                credential_profile_id=create_req.credential_profile_id,
                token_env=token_env,
            )
            if create_req.credential_profile_id is not None and api_base_url is not None:
                linked_profile = await runtime.store.get_forge_credential(create_req.credential_profile_id)
                if linked_profile is not None and linked_profile.forge == create_req.forge:
                    validate_api_base_origin_match(
                        forge=create_req.forge,
                        source_api_base_url=api_base_url,
                        profile_api_base_url=linked_profile.api_base_url,
                    )
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        try:
            async with _store_transaction(runtime.store):
                source = await runtime.store.create_discovery_source(
                    forge=cast(DiscoveryForgeKind, create_req.forge),
                    org_or_group=create_req.org_or_group,
                    api_base_url=api_base_url,
                    token_env=token_env,
                    webhook_secret_env=webhook_secret_env,
                    credential_profile_id=create_req.credential_profile_id,
                    webhook_token_env=webhook_token_env,
                    require_eidos_dir=create_req.require_eidos_dir,
                    topic_filter=create_req.topic_filter or [],
                    include_regex=create_req.include_regex,
                    exclude_regex=create_req.exclude_regex,
                    default_index_enabled=create_req.default_index_enabled,
                    auto_provision_webhook=create_req.auto_provision_webhook,
                    sync_interval_seconds=create_req.sync_interval_seconds,
                    enabled=create_req.enabled,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="discovery_source.create",
                    target_type="discovery_source",
                    target_id=str(source.id),
                    details={
                        "forge": source.forge,
                        "org_or_group": source.org_or_group,
                        "auth_mode": _discovery_source_auth_mode(source),
                        "credential_profile_id": source.credential_profile_id,
                        "require_eidos_dir": source.require_eidos_dir,
                        "auto_provision_webhook": source.auto_provision_webhook,
                        "sync_interval_seconds": source.sync_interval_seconds,
                        "enabled": source.enabled,
                    },
                )
        except ValueError as exc:
            status = 409 if "already exists" in str(exc).lower() else 400
            return error_response(str(exc), status_code=status)

        cred_profile = (
            await runtime.store.get_forge_credential(source.credential_profile_id)
            if source.credential_profile_id is not None
            else None
        )
        return orjson_response(
            serialize_discovery_source(source, credential_profile=cred_profile),
            status_code=201,
        )

    @router.get("/v1/admin/discovery-sources/{source_id}")
    async def admin_get_discovery_source(request: Request, source_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err

        source_id_or_err = parse_positive_int(source_id, label="source_id")
        if isinstance(source_id_or_err, Response):
            return source_id_or_err

        source = await runtime.store.get_discovery_source(source_id_or_err)
        if source is None:
            return error_response(f"Discovery source {source_id_or_err} not found.", status_code=404)
        cred_profile = (
            await runtime.store.get_forge_credential(source.credential_profile_id)
            if source.credential_profile_id is not None
            else None
        )
        return orjson_response(serialize_discovery_source(source, credential_profile=cred_profile))

    @router.patch("/v1/admin/discovery-sources/{source_id}")
    async def admin_update_discovery_source(request: Request, source_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        source_id_or_err = parse_positive_int(source_id, label="source_id")
        if isinstance(source_id_or_err, Response):
            return source_id_or_err
        parsed_source_id = source_id_or_err

        existing = await runtime.store.get_discovery_source(parsed_source_id)
        if existing is None:
            return error_response(f"Discovery source {parsed_source_id} not found.", status_code=404)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err
        payload = payload_or_err

        try:
            update_req = DiscoverySourceUpdateRequest.model_validate(payload)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        fields_set = update_req.model_fields_set
        try:
            if update_req.forge is not None and update_req.forge != existing.forge:
                raise ValueError("Discovery source 'forge' cannot be modified after creation.")
            if update_req.org_or_group is not None and (
                update_req.org_or_group.strip().strip("/").lower() != existing.org_or_group
            ):
                raise ValueError("Discovery source 'org_or_group' cannot be modified after creation.")

            api_base_url: str | None = None
            clear_api_base_url = False
            if "api_base_url" in fields_set:
                if update_req.api_base_url is None or not update_req.api_base_url.strip():
                    clear_api_base_url = True
                else:
                    api_base_url = _validate_api_base_url(update_req.api_base_url, runtime=runtime)

            token_env: str | None = None
            clear_token_env = False
            if "token_env" in fields_set:
                if update_req.token_env is None or not update_req.token_env.strip():
                    clear_token_env = True
                else:
                    token_env = validate_secret_env_ref(
                        update_req.token_env,
                        label="token_env",
                        allowed_envs=runtime.allowed_secret_envs,
                    )

            webhook_token_env: str | None = None
            clear_webhook_token_env = False
            if "webhook_token_env" in fields_set:
                if update_req.webhook_token_env is None or not update_req.webhook_token_env.strip():
                    clear_webhook_token_env = True
                else:
                    webhook_token_env = validate_secret_env_ref(
                        update_req.webhook_token_env,
                        label="webhook_token_env",
                        allowed_envs=runtime.allowed_secret_envs,
                    )

            credential_profile_id = update_req.credential_profile_id
            clear_credential_profile_id = (
                "credential_profile_id" in fields_set and update_req.credential_profile_id is None
            )

            webhook_secret_env: str | None = None
            clear_webhook_secret_env = False
            if "webhook_secret_env" in fields_set:
                if update_req.webhook_secret_env is None or not update_req.webhook_secret_env.strip():
                    clear_webhook_secret_env = True
                else:
                    webhook_secret_env = validate_secret_env_ref(
                        update_req.webhook_secret_env,
                        label="webhook_secret_env",
                        allowed_envs=runtime.allowed_secret_envs,
                    )

            if fields_set & {"credential_profile_id", "token_env", "api_base_url"}:
                effective_profile_id = (
                    None
                    if clear_credential_profile_id
                    else (
                        credential_profile_id if credential_profile_id is not None else existing.credential_profile_id
                    )
                )
                effective_token_env = (
                    None if clear_token_env else (token_env if token_env is not None else existing.token_env)
                )
                validate_auth_profile_exclusivity(
                    forge=existing.forge,
                    credential_profile_id=effective_profile_id,
                    token_env=effective_token_env,
                )
                effective_api_base = (
                    None
                    if clear_api_base_url
                    else (api_base_url if api_base_url is not None else existing.api_base_url)
                )
                if effective_profile_id is not None and effective_api_base is not None:
                    linked_profile = await runtime.store.get_forge_credential(effective_profile_id)
                    if linked_profile is not None and linked_profile.forge == existing.forge:
                        validate_api_base_origin_match(
                            forge=existing.forge,
                            source_api_base_url=effective_api_base,
                            profile_api_base_url=linked_profile.api_base_url,
                        )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        clear_include_regex = "include_regex" in fields_set and update_req.include_regex is None
        clear_exclude_regex = "exclude_regex" in fields_set and update_req.exclude_regex is None

        try:
            async with _store_transaction(runtime.store):
                updated = await runtime.store.update_discovery_source(
                    parsed_source_id,
                    api_base_url=api_base_url,
                    clear_api_base_url=clear_api_base_url,
                    token_env=token_env,
                    clear_token_env=clear_token_env,
                    webhook_secret_env=webhook_secret_env,
                    clear_webhook_secret_env=clear_webhook_secret_env,
                    credential_profile_id=credential_profile_id,
                    clear_credential_profile_id=clear_credential_profile_id,
                    webhook_token_env=webhook_token_env,
                    clear_webhook_token_env=clear_webhook_token_env,
                    require_eidos_dir=update_req.require_eidos_dir,
                    topic_filter=(update_req.topic_filter or []) if "topic_filter" in fields_set else None,
                    include_regex=update_req.include_regex,
                    clear_include_regex=clear_include_regex,
                    exclude_regex=update_req.exclude_regex,
                    clear_exclude_regex=clear_exclude_regex,
                    default_index_enabled=update_req.default_index_enabled,
                    auto_provision_webhook=update_req.auto_provision_webhook,
                    sync_interval_seconds=update_req.sync_interval_seconds,
                    enabled=update_req.enabled,
                )
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="discovery_source.update",
                    target_type="discovery_source",
                    target_id=str(parsed_source_id),
                    details={
                        "org_or_group": updated.org_or_group,
                        "fields": sorted(fields_set),
                        "auth_mode": _discovery_source_auth_mode(updated),
                        "credential_profile_id": updated.credential_profile_id,
                    },
                )
        except KeyError:
            return error_response(f"Discovery source {parsed_source_id} not found.", status_code=404)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        cred_profile = (
            await runtime.store.get_forge_credential(updated.credential_profile_id)
            if updated.credential_profile_id is not None
            else None
        )
        return orjson_response(serialize_discovery_source(updated, credential_profile=cred_profile))

    @router.delete("/v1/admin/discovery-sources/{source_id}")
    async def admin_delete_discovery_source(request: Request, source_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        source_id_or_err = parse_positive_int(source_id, label="source_id")
        if isinstance(source_id_or_err, Response):
            return source_id_or_err
        parsed_source_id = source_id_or_err

        existing = await runtime.store.get_discovery_source(parsed_source_id)
        if existing is None:
            return error_response(f"Discovery source {parsed_source_id} not found.", status_code=404)

        async with _store_transaction(runtime.store):
            deleted = await runtime.store.delete_discovery_source(parsed_source_id)
            if not deleted:
                return error_response(f"Discovery source {parsed_source_id} not found.", status_code=404)

            await runtime.store.append_audit_event(
                actor=actor,
                action="discovery_source.delete",
                target_type="discovery_source",
                target_id=str(parsed_source_id),
                details={"forge": existing.forge, "org_or_group": existing.org_or_group},
            )
        return orjson_response({"deleted": True, "discovery_source_id": parsed_source_id})

    @router.post("/v1/admin/discovery-sources/{source_id}/sync")
    async def admin_sync_discovery_source(request: Request, source_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime, require_admin=True)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err
        actor = _actor_for_request(request, principal)

        source_id_or_err = parse_positive_int(source_id, label="source_id")
        if isinstance(source_id_or_err, Response):
            return source_id_or_err
        parsed_source_id = source_id_or_err

        try:
            async with _store_transaction(runtime.store):
                updated = await runtime.store.request_discovery_source_sync(parsed_source_id)
                await runtime.store.append_audit_event(
                    actor=actor,
                    action="discovery_source.sync_requested",
                    target_type="discovery_source",
                    target_id=str(parsed_source_id),
                    details={"forge": updated.forge, "org_or_group": updated.org_or_group},
                )
        except KeyError:
            return error_response(f"Discovery source {parsed_source_id} not found.", status_code=404)

        cred_profile = (
            await runtime.store.get_forge_credential(updated.credential_profile_id)
            if updated.credential_profile_id is not None
            else None
        )
        return orjson_response(
            {
                "status": "queued",
                "discovery_source": serialize_discovery_source(updated, credential_profile=cred_profile),
            },
            status_code=202,
        )

    return router


__all__ = ["build_admin_router"]
