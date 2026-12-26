"""Request validation, authentication, response serializers, and lock contention graph builder."""

from __future__ import annotations

import hmac
import math
import os
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

import orjson
from starlette.requests import Request
from starlette.responses import Response

from factory_core.config.schema import FactoryConfig
from factory_core.db.repository import (
    AuditEventRecord,
    DeltaLockRecord,
    RepoRecord,
    TicketRecord,
    WaveBatchRecord,
    WorkerRunRecord,
    locks_conflict,
)

_MAX_BIGINT = (1 << 63) - 1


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
            return _orjson_response({"error": "Request payload exceeds maximum size."}, status_code=413)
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
    if not raw:
        return "console-operator"
    cleaned = "".join(ch for ch in raw if 32 <= ord(ch) <= 126).strip()[:120]
    return cleaned or "console-operator"


def _is_positive_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def _parse_ticket_id_path(request: Request) -> int:
    raw = request.path_params.get("ticket_id")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw > _MAX_BIGINT:
        raise ValueError("Invalid ticket_id.")
    return raw


def _parse_int_query(value: str | None, *, default: int, minimum: int, maximum: int, name: str) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Query parameter '{name}' must be an integer.") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"Query parameter '{name}' must be between {minimum} and {maximum}.")
    return parsed


def _parse_float_query(value: str | None, *, default: float, minimum: float, maximum: float, name: str) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value.strip())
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


def _normalize_remote_index_config(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, Mapping) else {}
    raw_public_url = src.get("public_url")
    public_url = (
        str(raw_public_url).strip().rstrip("/") if isinstance(raw_public_url, str) and raw_public_url.strip() else None
    )
    hd = src.get("history_depth", 500)
    ms = src.get("max_snapshots", 5)
    pi = src.get("poll_interval_seconds", 0)
    return {
        "enable_embeddings": bool(src.get("enable_embeddings", False)),
        "history_depth": int(hd) if isinstance(hd, int) and not isinstance(hd, bool) and 1 <= hd <= 100_000 else 500,
        "max_snapshots": int(ms) if isinstance(ms, int) and not isinstance(ms, bool) and 1 <= ms <= 100 else 5,
        "poll_interval_seconds": int(pi)
        if isinstance(pi, int) and not isinstance(pi, bool) and 0 <= pi <= 86_400
        else 0,
        "public_url": public_url,
    }


def _serialize_repo(repo: RepoRecord) -> dict[str, Any]:
    return {
        "id": repo.id,
        "slug": repo.slug,
        "forge": repo.forge,
        "default_branch": repo.default_branch,
        "indexed_main_sha": repo.indexed_main_sha,
        "enabled": repo.enabled,
        "clone_url": repo.clone_url,
        "token_env": repo.token_env,
        "webhook_secret_env": repo.webhook_secret_env,
        "api_base_url": repo.api_base_url,
        "index_enabled": repo.index_enabled,
        "index_history_depth": repo.index_history_depth,
        "index_max_snapshots": repo.index_max_snapshots,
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
    """Serialize live DB-backed factory configuration strictly with env-var names and zero secret values."""
    holdout_cfg = config.x_eidos.holdout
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
            "holdout": (
                {
                    "suite_dir": holdout_cfg.suite_dir,
                    "command": list(holdout_cfg.command),
                    "timeout_seconds": holdout_cfg.timeout_seconds,
                    "image": holdout_cfg.image or config.x_eidos.runners.prebaked_image,
                }
                if holdout_cfg is not None
                else None
            ),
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
