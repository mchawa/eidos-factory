"""GitHub and GitLab push webhook FastAPI router enforcing secret-env policy, signature verification, and coalescing."""

from __future__ import annotations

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
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)
from factory_core.security import match_tracked_branches, resolve_secret_env

DEFAULT_GITHUB_WEBHOOK_SECRET_ENV = "GITHUB_WEBHOOK_SECRET"
DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV = "GITLAB_WEBHOOK_TOKEN"


def build_webhook_router(runtime: ApiIndexRuntime) -> APIRouter:
    """Build FastAPI APIRouter for POST /webhooks/github and POST /webhooks/gitlab."""
    router = APIRouter()

    async def _handle_webhook(request: Request, *, forge: Literal["github", "gitlab"]) -> Response:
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

        try:
            secret = resolve_secret_env(
                secret_env_name,
                host_env=runtime.host_env,
                allowed_envs=runtime.allowed_secret_envs,
            )
        except ValueError:
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return error_response(
                "Webhook secret environment variable is disallowed by server policy.",
                status_code=403,
            )
        except KeyError:
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return error_response("Webhook secret is not configured on this server.", status_code=503)

        try:
            if forge == "github":
                event = verify_and_parse_github_push(headers=request.headers, raw_body=raw_body, secret=secret)
            else:
                event = verify_and_parse_gitlab_push(headers=request.headers, raw_body=raw_body, token=secret)
        except ForgeWebhookAuthError as exc:
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response(str(exc), status_code=401)
        except ForgeConfigurationError as exc:
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return error_response(str(exc), status_code=503)
        except ForgeWebhookError as exc:
            runtime.metrics.webhooks.inc(forge=forge, outcome="error")
            return error_response(str(exc), status_code=400)

        if event is None:
            runtime.metrics.webhooks.inc(forge=forge, outcome="ignored")
            return orjson_response({"status": "ignored", "reason": "non_branch_push_or_deleted"}, status_code=200)

        if used_repo_specific_secret and prelookup_repo is not None and event.repo_slug != prelookup_repo.slug:
            runtime.metrics.webhooks.inc(forge=forge, outcome="unauthorized")
            return error_response("Webhook repository slug mismatch after signature verification.", status_code=401)

        repo = await runtime.store.get_repo_by_forge_slug(forge, event.repo_slug)
        if repo is None:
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

        job = await runtime.store.enqueue_job(
            repo.id,
            requested_sha=event.commit_sha,
            branch=event.branch,
            trigger_source="webhook",
        )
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
