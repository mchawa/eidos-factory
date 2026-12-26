"""Temporal worker daemon wiring control-plane and per-provider activity queues."""

from __future__ import annotations

import asyncio
import contextlib
import re
import signal
from collections.abc import Coroutine, Mapping, Sequence
from datetime import timedelta
from typing import Any, Protocol

from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Worker

from factory_core.config.schema import ProviderConfig, TemporalConfig
from factory_core.contracts.mcp import validate_mcp_url
from factory_core.contracts.workflows import (
    ResolvedAgentSpec,
    ResolvedMcpSpec,
    TriageOutcome,
)
from factory_core.db.repository import (
    STAGE_TO_AGENT_ROLE,
    AllocationStage,
    FactoryStateStore,
    LockRequest,
    TicketMode,
    match_allocation_rule,
)
from factory_core.metrics.ramp import WaveCircuitBreaker
from factory_core.scheduler.locks import LockManager, _normalize_file_path
from factory_core.scheduler.spec_allocator import SpecIdAllocator
from factory_core.scheduler.waves import WaveMergeDriver
from worker.services.wave_driver import run_wave_merge_batch, select_disjoint_wave_tickets
from worker.workflows.archive import DeltaArchiveResult, DeltaArchiveWorkflow
from worker.workflows.single_pr import (
    BuildVerifyOutcome,
    DraftSpecPlan,
    LockAttemptResult,
    PublishOutcome,
    ReviewOutcome,
    SinglePRTicketWorkflow,
    provider_task_queue,
)
from worker.workflows.wave_merge import WaveCandidateSelection, WaveMergeOutcome, WaveMergeWorkflow

_ENTITY_ID_RE = re.compile(
    r"\A(?:SYS|CNT|CMP|DOM|CAP|PER|POL|CTR|DEC|INV|DS|CLT|UIC|SCR|FLOW|ARCH|DLT|EXP)-[A-Z0-9][A-Z0-9_-]*\Z"
)


async def _run_with_heartbeats[T](coro: Coroutine[Any, Any, T], *, interval_seconds: float = 15.0) -> T:
    """Emit periodic Temporal activity heartbeats while running a long-lived stage coroutine."""
    if not activity.in_activity():
        return await coro

    async def _heartbeat_loop() -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            activity.heartbeat()

    activity.heartbeat()
    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        return await coro
    finally:
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task


class StageExecutor(Protocol):
    """Pluggable executor for sandboxed triage, planner, builder, reviewer, publisher, and archive stages."""

    async def triage_ticket(
        self,
        repo_id: int,
        ticket_id: int,
        title: str,
        body: str,
        agent_spec: ResolvedAgentSpec,
    ) -> TriageOutcome: ...

    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> None: ...

    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> DraftSpecPlan: ...

    async def build_and_verify(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str = "",
        body: str = "",
        file_paths: Sequence[str] = (),
        delta_path: str = "",
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> BuildVerifyOutcome: ...

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> ReviewOutcome: ...

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
        title: str = "",
    ) -> PublishOutcome: ...

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None: ...

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult: ...


def _lock_request_from_scope(raw_scope: str) -> LockRequest:
    cleaned = raw_scope.strip()
    if cleaned.startswith("blast:"):
        target = cleaned[6:].strip()
        if not target:
            raise ValueError("Blast-radius lock scope cannot be empty.")
        return LockRequest(scope_kind="entity_blast_radius", scope_key=target, operation="read_guard")
    if _ENTITY_ID_RE.fullmatch(cleaned):
        return LockRequest(scope_kind="entity_direct", scope_key=cleaned, operation="modify")
    return LockRequest(scope_kind="file_path", scope_key=_normalize_file_path(cleaned), operation="modify")


class FactoryActivities:
    """Temporal activities registered across control-plane and per-provider worker queues."""

    def __init__(
        self,
        *,
        spec_allocator: SpecIdAllocator,
        lock_manager: LockManager,
        stage_executor: StageExecutor,
        heartbeat_interval_seconds: float = 15.0,
        state_store: FactoryStateStore | None = None,
        wave_merge_driver: WaveMergeDriver | None = None,
        wave_circuit_breaker: WaveCircuitBreaker | None = None,
        expected_repo_id: int | None = None,
        providers: Mapping[str, ProviderConfig] | None = None,
    ) -> None:
        self._spec_allocator = spec_allocator
        self._lock_manager = lock_manager
        self._stage_executor = stage_executor
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._state_store = state_store
        self._wave_merge_driver = wave_merge_driver
        self._wave_circuit_breaker = wave_circuit_breaker
        self._expected_repo_id = expected_repo_id
        self._providers: dict[str, ProviderConfig] = dict(providers or {})

    @activity.defn(name="resolve_stage_agent")
    async def resolve_stage_agent(
        self,
        repo_id: int,
        mode: str,
        stage: str,
        domain_tag: str | None = None,
        labels: Sequence[str] = (),
        agent_overrides: Sequence[Sequence[Any]] = (),
        fallback_provider: str = "",
        fallback_model: str = "",
        prefer_fallback_provider: bool = False,
    ) -> ResolvedAgentSpec | None:
        if stage not in STAGE_TO_AGENT_ROLE:
            raise ValueError(f"Unsupported allocation stage '{stage}'.")
        typed_stage: AllocationStage = stage  # type: ignore[assignment]
        expected_role = STAGE_TO_AGENT_ROLE[typed_stage]
        typed_mode: TicketMode = mode if mode in ("direct", "planned", "exploration") else "planned"  # type: ignore[assignment]

        async def _fallback() -> ResolvedAgentSpec | None:
            if typed_stage == "triage":
                return None
            prov_name = fallback_provider.strip()
            api_key_env: str | None = None
            max_conc: int = 20
            if self._state_store is not None and prov_name:
                prov_rec = await self._state_store.get_provider(prov_name)
                if prov_rec is not None:
                    if not prov_rec.enabled:
                        raise ValueError(f"Provider '{prov_name}' is disabled.")
                    api_key_env = prov_rec.api_key_env
                    max_conc = prov_rec.max_concurrent_runs
            if api_key_env is None:
                pcfg = self._providers.get(prov_name)
                if pcfg is not None:
                    api_key_env = pcfg.api_key_env
                    max_conc = pcfg.max_concurrent_runs
            if not api_key_env:
                raise ValueError(f"Fallback provider '{prov_name}' is not configured.")
            return ResolvedAgentSpec(
                stage=typed_stage,
                agent_profile_id=None,
                agent_slug=f"fallback-{expected_role}",
                agent_version=None,
                role=expected_role,
                harness_name="goose",
                provider_name=prov_name,
                provider_api_key_env=api_key_env,
                provider_max_concurrent_runs=max_conc,
                model=fallback_model.strip(),
                max_concurrent_runs=max_conc,
                prompt_body="",
            )

        if self._state_store is None:
            return await _fallback()

        overrides_map = {str(pair[0]): int(pair[1]) for pair in agent_overrides if len(pair) == 2}
        chosen_agent = None
        matched_rule = None
        if typed_stage in overrides_map:
            override_id = overrides_map[typed_stage]
            candidate = await self._state_store.get_agent_profile(override_id)
            if candidate is None or not candidate.enabled:
                raise ValueError(
                    f"Overridden agent profile {override_id} for stage '{typed_stage}' is missing or disabled."
                )
            if candidate.role != expected_role:
                raise ValueError(
                    f"Overridden agent profile '{candidate.slug}' has role '{candidate.role}', expected '{expected_role}'."
                )
            chosen_agent = candidate
        else:
            rules = await self._state_store.list_allocation_rules(stage=typed_stage, include_disabled=False)
            matched_rule = match_allocation_rule(
                rules,
                stage=typed_stage,
                repo_id=repo_id,
                mode=typed_mode,
                domain_tag=domain_tag,
                labels=labels,
            )
            if matched_rule is not None:
                candidate = await self._state_store.get_agent_profile(matched_rule.agent_profile_id)
                if candidate is None or not candidate.enabled:
                    raise ValueError(
                        f"Allocated agent profile {matched_rule.agent_profile_id} for stage '{typed_stage}' is missing or disabled."
                    )
                if candidate.role != expected_role:
                    raise ValueError(
                        f"Allocated agent '{candidate.slug}' has role '{candidate.role}', expected '{expected_role}'."
                    )
                chosen_agent = candidate

        if chosen_agent is None:
            return await _fallback()

        # Respect explicit ticket-level reviewer_provider over the catch-all starter default-reviewer rule.
        is_catchall_default_reviewer = (
            prefer_fallback_provider
            and typed_stage == "review"
            and matched_rule is not None
            and matched_rule.repo_id is None
            and matched_rule.domain_tag is None
            and matched_rule.label_tag is None
            and chosen_agent.slug == "default-reviewer"
            and bool(fallback_provider.strip())
        )
        eff_provider = (
            fallback_provider.strip()
            if is_catchall_default_reviewer
            else (chosen_agent.provider_name or fallback_provider).strip()
        )
        eff_model = (
            fallback_model.strip()
            if is_catchall_default_reviewer and fallback_model.strip()
            else (chosen_agent.model or fallback_model).strip()
        )
        if typed_stage == "triage" and (not chosen_agent.provider_name or not chosen_agent.model):
            return None
        if not eff_provider or not eff_model:
            raise ValueError(f"Agent profile '{chosen_agent.slug}' requires a configured provider and model.")

        prov_rec = await self._state_store.get_provider(eff_provider)
        if prov_rec is not None:
            if not prov_rec.enabled:
                raise ValueError(f"Provider '{eff_provider}' is disabled.")
            api_key_env = prov_rec.api_key_env
            prov_cap = prov_rec.max_concurrent_runs
            backoff_retries = prov_rec.backoff_max_retries
        elif eff_provider in self._providers:
            pcfg = self._providers[eff_provider]
            api_key_env = pcfg.api_key_env
            prov_cap = pcfg.max_concurrent_runs
            backoff_retries = pcfg.backoff_max_retries
        else:
            raise ValueError(f"Provider '{eff_provider}' is not configured.")

        harness_rec = await self._state_store.get_harness(chosen_agent.harness_name)
        if harness_rec is not None and not harness_rec.enabled:
            raise ValueError(f"Harness '{chosen_agent.harness_name}' is disabled.")

        mcps_by_id = {m.id: m for m in await self._state_store.list_mcp_servers(include_disabled=False)}
        resolved_mcps: list[ResolvedMcpSpec] = []
        for binding in chosen_agent.mcps:
            srv = mcps_by_id.get(binding.mcp_server_id)
            if srv is None:
                continue
            safe_url = validate_mcp_url(
                srv.url,
                transport=srv.transport,
                allow_private_host=srv.allow_private_host,
                allow_loopback=False,
            )
            declared = set(srv.declared_tools)
            effective_tools = tuple(t for t in binding.allowed_tools if t in declared)
            resolved_mcps.append(
                ResolvedMcpSpec(
                    slug=srv.slug,
                    transport=srv.transport,
                    url=safe_url,
                    allow_private_host=srv.allow_private_host,
                    auth_header_name=srv.auth_header_name,
                    auth_token_env=srv.auth_token_env,
                    allowed_tools=effective_tools,
                )
            )

        return ResolvedAgentSpec(
            stage=typed_stage,
            agent_profile_id=chosen_agent.id,
            agent_slug=chosen_agent.slug,
            agent_version=chosen_agent.version,
            role=chosen_agent.role,
            harness_name=chosen_agent.harness_name,
            provider_name=eff_provider,
            provider_api_key_env=api_key_env,
            provider_max_concurrent_runs=prov_cap,
            model=eff_model,
            max_concurrent_runs=chosen_agent.max_concurrent_runs,
            prompt_body=chosen_agent.prompt_body,
            allowed_builtins=chosen_agent.allowed_builtins,
            allowed_tool_kinds=chosen_agent.allowed_tool_kinds,
            mcps=tuple(resolved_mcps),
            harness_image=harness_rec.image if harness_rec is not None else "",
            default_timeout_seconds=harness_rec.default_timeout_seconds if harness_rec is not None else 1800,
            max_turns_per_stage=harness_rec.max_turns_per_stage if harness_rec is not None else 40,
            backoff_max_retries=backoff_retries,
        )

    @activity.defn(name="triage_ticket")
    async def triage_ticket(
        self,
        repo_id: int,
        ticket_id: int,
        title: str,
        body: str,
        agent_spec: ResolvedAgentSpec,
    ) -> TriageOutcome:
        return await _run_with_heartbeats(
            self._stage_executor.triage_ticket(repo_id, ticket_id, title, body, agent_spec),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    def _assert_wave_repo_id(self, repo_id: int) -> None:
        if self._expected_repo_id is not None and repo_id != self._expected_repo_id:
            raise ValueError(
                f"Worker wave activity bound to repo_id={self._expected_repo_id}, refusing foreign repo_id={repo_id}."
            )

    @activity.defn(name="allocate_spec_id")
    async def allocate_spec_id(self, repo_id: int, prefix: str, year: int | None = None) -> str:
        if prefix not in ("DLT", "EXP"):
            raise ValueError(f"Unsupported spec prefix: '{prefix}'")
        typed_prefix = "DLT" if prefix == "DLT" else "EXP"
        return await self._spec_allocator.allocate(repo_id, typed_prefix, year=year)

    @activity.defn(name="acquire_locks")
    async def acquire_locks(self, repo_id: int, ticket_id: int, lock_scopes: Sequence[str]) -> LockAttemptResult:
        requests = [_lock_request_from_scope(scope) for scope in lock_scopes]
        result = await self._lock_manager.acquire(repo_id, ticket_id, requests)
        return LockAttemptResult(
            acquired=result.acquired,
            conflicting_ticket_ids=result.conflicting_ticket_ids,
        )

    @activity.defn(name="release_locks")
    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        return await self._lock_manager.release(repo_id, ticket_id)

    @activity.defn(name="run_exploration_spike")
    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> None:
        await _run_with_heartbeats(
            self._stage_executor.run_exploration_spike(
                repo_id, ticket_id, spec_id, title, body, provider, model, agent_spec
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="open_draft_spec_pr")
    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> DraftSpecPlan:
        return await _run_with_heartbeats(
            self._stage_executor.open_draft_spec_pr(
                repo_id, ticket_id, spec_id, title, body, provider, model, agent_spec
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="build_and_verify")
    async def build_and_verify(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str = "",
        body: str = "",
        file_paths: Sequence[str] = (),
        delta_path: str = "",
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> BuildVerifyOutcome:
        return await _run_with_heartbeats(
            self._stage_executor.build_and_verify(
                repo_id,
                ticket_id,
                spec_id,
                pr_number,
                branch,
                base_head_sha,
                expected_contract_hash,
                provider,
                model,
                title,
                body,
                file_paths,
                delta_path,
                agent_spec,
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="review_changes")
    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
        agent_spec: ResolvedAgentSpec | None = None,
    ) -> ReviewOutcome:
        return await _run_with_heartbeats(
            self._stage_executor.review_changes(
                repo_id, ticket_id, spec_id, pr_number, patch_sha256, provider, agent_spec
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="publish_and_mark_ready")
    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
        title: str = "",
    ) -> PublishOutcome:
        return await self._stage_executor.publish_and_mark_ready(
            repo_id, ticket_id, pr_number, branch, base_head_sha, patch_sha256, title
        )

    @activity.defn(name="publish_commit_statuses")
    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        await self._stage_executor.publish_commit_statuses(repo_id, ticket_id, pr_number, head_sha, is_planned)

    @activity.defn(name="run_delta_archive")
    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        return await self._stage_executor.run_delta_archive(repo_id, repo_slug, keep_recent)

    @activity.defn(name="select_wave_candidates")
    async def select_wave_candidates(self, repo_id: int, max_batch_size: int = 15) -> WaveCandidateSelection:
        if self._state_store is None:
            raise RuntimeError("select_wave_candidates requires state_store on FactoryActivities.")
        self._assert_wave_repo_id(repo_id)
        return await select_disjoint_wave_tickets(
            self._state_store,
            self._lock_manager,
            repo_id=repo_id,
            max_batch_size=max_batch_size,
        )

    @activity.defn(name="execute_wave_merge")
    async def execute_wave_merge(
        self,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str,
        ticket_ids: Sequence[int],
        check_baseline: bool = True,
        max_wave_calls: int | None = None,
    ) -> WaveMergeOutcome:
        if self._state_store is None:
            raise RuntimeError("execute_wave_merge requires state_store on FactoryActivities.")
        self._assert_wave_repo_id(repo_id)
        if self._wave_circuit_breaker is not None and self._wave_circuit_breaker.state != "closed":
            db_breaker = await self._state_store.get_circuit_breaker()
            if db_breaker.state == "closed":
                self._wave_circuit_breaker = WaveCircuitBreaker()
        if self._wave_merge_driver is not None:
            return await _run_with_heartbeats(
                run_wave_merge_batch(
                    self._state_store,
                    self._wave_merge_driver,
                    repo_id=repo_id,
                    repo_slug=repo_slug,
                    wave_prefix=wave_prefix,
                    ticket_ids=ticket_ids,
                    check_baseline=check_baseline,
                    max_wave_calls=max_wave_calls,
                    breaker=self._wave_circuit_breaker,
                ),
                interval_seconds=self._heartbeat_interval_seconds,
            )
        # Dynamic multi-repo fallback: clone repo_id temporarily and instantiate its ForgeBroker.
        import shutil

        from factory_core.forge_broker import (
            DEFAULT_GITHUB_API_URL,
            DEFAULT_GITLAB_API_URL,
            GitHubForgeBroker,
            GitLabForgeBroker,
        )
        from worker.services.sandboxes import clone_remote_repo_isolated
        from worker.services.wave_driver import GitWaveMergeDriver

        rec = await self._state_store.get_repo(repo_id)
        if rec is None or not rec.enabled or not rec.clone_url:
            raise RuntimeError(
                f"execute_wave_merge requires either a static wave_merge_driver or an enabled repo {repo_id} with clone_url."
            )
        if rec.forge not in ("github", "gitlab"):
            raise ValueError(f"Unsupported forge '{rec.forge}' for dynamic multi-repo wave merge.")
        owner, _, name = rec.slug.partition("/")
        settings = await self._state_store.get_factory_settings()
        allowed_approvers = (
            tuple(str(a).strip() for a in (settings.spec_approval.get("allowed_approvers") or ()) if str(a).strip())
            if settings is not None
            else ()
        )
        base_ref = (
            (rec.default_branch or "main")
            .removeprefix("refs/remotes/origin/")
            .removeprefix("refs/heads/")
            .removeprefix("origin/")
        )
        token_env = rec.token_env or ("GITHUB_TOKEN" if rec.forge == "github" else "GITLAB_TOKEN")
        exec_host_env = getattr(self._stage_executor, "host_env", None)
        clone_dir = await asyncio.to_thread(
            clone_remote_repo_isolated,
            rec.clone_url,
            base_ref,
            token_env=token_env,
            host_env=exec_host_env,
            allow_private_host=False,
            allow_loopback=False,
            keep_origin=True,
        )
        broker: Any = None
        try:
            broker = (
                GitHubForgeBroker(
                    owner=owner,
                    repo=name,
                    token_env=token_env,
                    webhook_secret_env=rec.webhook_secret_env or "GITHUB_WEBHOOK_SECRET",
                    api_base_url=rec.api_base_url or DEFAULT_GITHUB_API_URL,
                    allowed_approvers=allowed_approvers,
                    host_env=exec_host_env,
                )
                if rec.forge == "github"
                else GitLabForgeBroker(
                    owner=owner,
                    repo=name,
                    token_env=token_env,
                    webhook_secret_env=rec.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN",
                    api_base_url=rec.api_base_url or DEFAULT_GITLAB_API_URL,
                    allowed_approvers=allowed_approvers,
                    host_env=exec_host_env,
                )
            )
            driver = GitWaveMergeDriver(
                repo_path=clone_dir,
                base_ref=f"origin/{base_ref}" if base_ref != "HEAD" else "HEAD",
                state_store=self._state_store,
                forge_broker=broker,
                repo_owner=owner,
                repo_name=name,
                fetch_remote=True,
                git_token_env=token_env,
                host_env=exec_host_env,
            )
            return await _run_with_heartbeats(
                run_wave_merge_batch(
                    self._state_store,
                    driver,
                    repo_id=repo_id,
                    repo_slug=repo_slug,
                    wave_prefix=wave_prefix,
                    ticket_ids=ticket_ids,
                    check_baseline=check_baseline,
                    max_wave_calls=max_wave_calls,
                    breaker=self._wave_circuit_breaker,
                ),
                interval_seconds=self._heartbeat_interval_seconds,
            )
        finally:
            if broker is not None:
                with contextlib.suppress(Exception):
                    await broker.aclose()
            await asyncio.to_thread(shutil.rmtree, clone_dir.parent, True)


def build_workers(
    client: Client,
    *,
    base_queue: str,
    providers: Mapping[str, ProviderConfig],
    activities: FactoryActivities,
    max_control_activities: int = 32,
    graceful_shutdown_timeout: timedelta = timedelta(seconds=30),
) -> list[Worker]:
    """Build control-plane and per-provider Temporal workers enforcing max_concurrent_runs."""
    if max_control_activities < 1:
        raise ValueError("max_control_activities must be >= 1.")
    workers: list[Worker] = [
        Worker(
            client,
            task_queue=base_queue,
            workflows=[SinglePRTicketWorkflow, DeltaArchiveWorkflow, WaveMergeWorkflow],
            activities=[
                activities.resolve_stage_agent,
                activities.allocate_spec_id,
                activities.acquire_locks,
                activities.release_locks,
                activities.publish_and_mark_ready,
                activities.publish_commit_statuses,
                activities.run_delta_archive,
                activities.select_wave_candidates,
                activities.execute_wave_merge,
            ],
            max_concurrent_activities=max_control_activities,
            graceful_shutdown_timeout=graceful_shutdown_timeout,
        )
    ]
    seen_queues: dict[str, str] = {}
    for provider_name, provider_cfg in sorted(providers.items()):
        queue = provider_task_queue(provider_name, base_queue=base_queue)
        if queue in seen_queues:
            raise ValueError(f"Provider names '{seen_queues[queue]}' and '{provider_name}' collide on queue '{queue}'.")
        seen_queues[queue] = provider_name
        workers.append(
            Worker(
                client,
                task_queue=queue,
                activities=[
                    activities.triage_ticket,
                    activities.run_exploration_spike,
                    activities.open_draft_spec_pr,
                    activities.build_and_verify,
                    activities.review_changes,
                ],
                max_concurrent_activities=provider_cfg.max_concurrent_runs,
                graceful_shutdown_timeout=graceful_shutdown_timeout,
            )
        )
    return workers


async def run_workers(
    temporal_cfg: TemporalConfig,
    *,
    providers: Mapping[str, ProviderConfig],
    activities: FactoryActivities,
    max_control_activities: int = 32,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Connect to Temporal and run all workers with graceful SIGTERM/SIGINT drain."""
    client = await Client.connect(temporal_cfg.address, namespace=temporal_cfg.namespace)
    workers = build_workers(
        client,
        base_queue=temporal_cfg.task_queue,
        providers=providers,
        activities=activities,
        max_control_activities=max_control_activities,
    )
    shutdown_event = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals: list[signal.Signals] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
            installed_signals.append(sig)
        except (NotImplementedError, RuntimeError):
            pass

    async def _watch_shutdown() -> None:
        await shutdown_event.wait()
        await asyncio.gather(*(worker.shutdown() for worker in workers), return_exceptions=True)

    watcher = asyncio.create_task(_watch_shutdown())
    try:
        async with asyncio.TaskGroup() as tg:
            for worker in workers:
                tg.create_task(worker.run())
    finally:
        for sig in installed_signals:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)
        if not watcher.done():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
