"""GitHub and GitLab push webhook FastAPI router enforcing pre-auth checks, secret-env policy, dedup, and coalescing."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Request, Response

from api_index.api.app import (
    ApiIndexRuntime,
    error_response,
    orjson_response,
    read_bounded_bytes,
    serialize_job,
)
from api_index.services.webhooks import (
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    ForgeWebhookError,
    extract_unverified_repo_slug,
    extract_webhook_delivery_id,
    validate_webhook_auth_headers,
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)
from factory_core.security import match_tracked_branches, resolve_secret_env

DEFAULT_GITHUB_WEBHOOK_SECRET_ENV = "GITHUB_WEBHOOK_SECRET"
DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV = "GITLAB_WEBHOOK_TOKEN"

_logger = logging.getLogger(__name__)


def build_webhook_router(runtime: ApiIndexRuntime) -> APIRouter:
    """Build FastAPI APIRouter for POST /webhooks/github and POST /webhooks/gitlab."""
    router = APIRouter()

    async def _handle_webhook(request: Request, *, forge: Literal["github", "gitlab"]) -> Response:
        # 1. Fail closed on missing/malformed auth headers BEFORE reading/parsing JSON or querying PostgreSQL.
        try:
            validate_webhook_auth_headers(forge, request.headers)
        except ForgeWebhookAuthError:
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)

        raw_or_err = await read_bounded_bytes(request, max_bytes=runtime.max_webhook_bytes)
        if isinstance(raw_or_err, Response):
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return raw_or_err
        raw_body = raw_or_err

        default_secret_env = (
            DEFAULT_GITHUB_WEBHOOK_SECRET_ENV if forge == "github" else DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV
        )
        unverified_slug = extract_unverified_repo_slug(forge, raw_body)
        prelookup_repo = None
        if unverified_slug:
            prelookup_repo = await runtime.store.get_repo_by_forge_slug(forge, unverified_slug)

        secret_env_name = (
            prelookup_repo.webhook_secret_env
            if (prelookup_repo is not None and prelookup_repo.webhook_secret_env)
            else default_secret_env
        )
        used_repo_specific_secret = bool(prelookup_repo is not None and prelookup_repo.webhook_secret_env)

        # Uniform 401 on pre-auth secret resolution failure (never emit 403/503 existence/config oracles).
        try:
            secret = resolve_secret_env(
                secret_env_name,
                host_env=runtime.host_env,
                allowed_envs=runtime.allowed_secret_envs,
            )
        except ValueError:
            _logger.warning(
                "Webhook pre-auth secret resolution rejected by server policy (forge=%s, env=%s).",
                forge,
                secret_env_name,
            )
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)
        except KeyError:
            _logger.warning(
                "Webhook pre-auth secret environment variable is not configured (forge=%s, env=%s).",
                forge,
                secret_env_name,
            )
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)

        try:
            if forge == "github":
                event = verify_and_parse_github_push(headers=request.headers, raw_body=raw_body, secret=secret)
            else:
                event = verify_and_parse_gitlab_push(headers=request.headers, raw_body=raw_body, token=secret)
        except ForgeWebhookAuthError:
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)
        except ForgeConfigurationError as exc:
            _logger.warning(
                "Webhook secret configuration invalid during verification (forge=%s, env=%s): %s",
                forge,
                secret_env_name,
                exc,
            )
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)
        except ForgeWebhookError as exc:
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return error_response(str(exc), status_code=400)

        # Deduplicate only AFTER signature/token verification so unauthenticated callers cannot poison delivery IDs.
        delivery_id = extract_webhook_delivery_id(forge, request.headers)
        dedup_cache = runtime.get_webhook_dedup_cache()
        if delivery_id is not None and dedup_cache.is_duplicate(forge, delivery_id):
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {"status": "ignored", "reason": "duplicate_delivery", "delivery_id": delivery_id},
                status_code=200,
            )

        if event is None:
            if delivery_id is not None:
                dedup_cache.record(forge, delivery_id)
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response({"status": "ignored", "reason": "non_branch_push_or_deleted"}, status_code=200)

        if used_repo_specific_secret and prelookup_repo is not None and event.repo_slug != prelookup_repo.slug:
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook authentication failed.", status_code=401)

        if prelookup_repo is not None and prelookup_repo.slug == event.repo_slug:
            repo = prelookup_repo
        else:
            repo = await runtime.store.get_repo_by_forge_slug(forge, event.repo_slug)
        if repo is None:
            if delivery_id is not None:
                dedup_cache.record(forge, delivery_id)
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {
                    "status": "ignored",
                    "reason": "repository_not_registered",
                    "slug": event.repo_slug,
                },
                status_code=200,
            )

        if not repo.enabled or not repo.index_enabled:
            if delivery_id is not None:
                dedup_cache.record(forge, delivery_id)
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {
                    "status": "ignored",
                    "reason": "repository_indexing_disabled",
                    "repo_id": repo.id,
                    "slug": repo.slug,
                },
                status_code=200,
            )

        if not match_tracked_branches(event.branch, repo.tracked_branches):
            if delivery_id is not None:
                dedup_cache.record(forge, delivery_id)
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {
                    "status": "ignored",
                    "reason": "untracked_branch",
                    "repo_id": repo.id,
                    "slug": repo.slug,
                    "branch": event.branch,
                    "default_branch": repo.default_branch,
                    "tracked_branches": list(repo.tracked_branches),
                },
                status_code=200,
            )

        latest_snapshot = await runtime.store.get_latest_snapshot(repo.id, branch=event.branch)
        if latest_snapshot is not None and latest_snapshot.commit_sha.lower() == event.commit_sha.lower():
            if delivery_id is not None:
                dedup_cache.record(forge, delivery_id)
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {
                    "status": "ignored",
                    "reason": "already_indexed",
                    "repo_id": repo.id,
                    "slug": repo.slug,
                    "branch": event.branch,
                    "commit_sha": event.commit_sha,
                },
                status_code=200,
            )

        try:
            job = await runtime.store.enqueue_job(
                repo.id,
                requested_sha=event.commit_sha,
                branch=event.branch,
                trigger_source="webhook",
            )
        except KeyError:
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response(
                {
                    "status": "ignored",
                    "reason": "repository_not_registered",
                    "slug": event.repo_slug,
                },
                status_code=200,
            )

        if delivery_id is not None:
            dedup_cache.record(forge, delivery_id)
        runtime.metrics.webhooks.inc(forge=forge, outcome="queued")
        return orjson_response(
            {
                "status": "queued",
                "repo_id": repo.id,
                "slug": repo.slug,
                "commit_sha": event.commit_sha,
                "branch": event.branch,
                "job_id": job.id,
                "job": serialize_job(job, repo_slug=repo.slug),
            },
            status_code=202,
        )

    @router.post("/webhooks/github")
    async def github_webhook(request: Request) -> Response:
        return await _handle_webhook(request, forge="github")

    @router.post("/webhooks/gitlab")
    async def gitlab_webhook(request: Request) -> Response:
        return await _handle_webhook(request, forge="gitlab")

    return router


__all__ = [
    "DEFAULT_GITHUB_WEBHOOK_SECRET_ENV",
    "DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV",
    "build_webhook_router",
]
