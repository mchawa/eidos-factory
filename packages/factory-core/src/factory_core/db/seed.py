"""Embedded starter prompt templates and idempotent PostgreSQL first-boot seeding."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from factory_core.config.schema import (
    DEFAULT_ALLOWED_EGRESS_HOSTS,
    DEFAULT_PROTECTED_PATHS,
    EidosFactoryExtension,
    FactoryConfig,
    HoldoutSuiteConfig,
    MergePolicyConfig,
    NetworkPolicy,
    ProviderConfig,
    RepositoryRef,
    RunnerLimitsConfig,
    SpecApprovalConfig,
    TemporalConfig,
    WorkerDefaults,
)

if TYPE_CHECKING:
    from factory_core.db.types import (
        AgentRole,
        AllocationStage,
        FactorySettingsRecord,
        FactoryStateStore,
        HarnessName,
        ProviderConfigRecord,
        RepoRecord,
    )

DEFAULT_WORKER_IMAGE = "ghcr.io/mchawa/eidos-factory/worker:0.1"

DEFAULT_SPEC_APPROVAL: dict[str, Any] = {
    "label": "spec:approved",
    "command": "/approve-spec",
    "status_context": "eidos/spec-approved",
    "hash_sections": ["mutations", "expect"],
    "allowed_approvers": [],
}

DEFAULT_MERGE_POLICY: dict[str, Any] = {
    "mode": "human",
    "wave_batch_size": 15,
    "require_independent_review": True,
}

# Migrated verbatim from workers/{triage,researcher,planner,builder,reviewer}/worker.md.
DEFAULT_STARTER_PROMPTS: dict[str, str] = {
    "triage": (
        "# Triage Worker\n\n"
        "Classify each incoming ticket into `direct`, `planned`, or `exploration` mode using read-only Eidos queries:\n\n"
        '1. Run `eidos context -t "<ticket title & summary>" --tier deep --json`.\n'
        "2. Run `eidos index blast-radius <target> --depth 2 --json` for identified components or paths.\n"
        "3. Return structured JSON identifying `mode`, predicted owning `CNT-*` / `CMP-*` / `CTR-*` entities, and any rationale.\n\n"
        "Do not modify source files, specifications, or issue states directly."
    ),
    "researcher": (
        "# Researcher Worker\n\n"
        "Execute an isolated Exploration spike (`EXP-*`) following `INV-SPIKE-ISOLATION`:\n\n"
        "1. Use the orchestrator-allocated `EXP-*` ID on its dedicated branch.\n"
        "2. Never mutate production specifications, contracts, or application code on the target branch.\n"
        "3. Record hypothesis, methodology, evidence, and final `decision.outcome` (`adopted`, `discarded`, or `pivoted`) with recommended follow-up deltas when `adopted`."
    ),
    "planner": (
        "# Planner Worker\n\n"
        "Draft the Stage-1 SpecDelta (`DLT-*`) for a Planned Mode ticket on its isolated branch before any application code is written:\n\n"
        "1. Use the orchestrator-allocated ID passed in the task context (never invent or auto-increment a sequence number).\n"
        '2. Run `eidos delta create <ALLOCATED_ID> --title "<title>" --kind <feature|enabler|bug>`.\n'
        "3. Populate `intent`, non-empty `mutations` with declarative `expect` post-conditions, `vcs.base_commit` pinned to the base commit SHA (`HEAD`), and `status: in_review`.\n"
        "4. Run `eidos validate eidos --json` until clean, then emit only the SpecDelta patch.\n\n"
        "Do not write application code during Stage 1."
    ),
    "builder": (
        "# Builder Worker\n\n"
        "Implement an approved Planned Mode `DLT-*` (or a Direct Mode ticket) inside an isolated sandbox with no Git write credentials:\n\n"
        "1. Slice owning specs and invariants with `eidos context -f <paths> --json`.\n"
        "2. Implement code, tests (binding every `INV-*` ID), and co-evolved living specifications without altering approved `mutations` or `expect` blocks or editing protected paths.\n"
        "3. Iterate with `eidos index affected-tests --uncommitted` and run relevant tests.\n"
        "4. For Planned Mode, run `eidos delta verify <ID> --json`, `eidos delta audit <ID> --strict --json` (on removals/deprecations), and `eidos delta apply <ID>`.\n"
        "5. Run `eidos drift --uncommitted --strict --fail-on-warnings --json` (sandboxes remove the `origin` remote) and leave clean working-tree edits for patch extraction."
    ),
    "reviewer": (
        "# Independent Reviewer Worker\n\n"
        "Perform a fresh-context, read-only adversarial review of the verified diff against the approved `DLT-*` (if Planned Mode) and the repository Operating Envelope & Non-Goals (`eidos/system.md`):\n\n"
        "1. Check completeness (no `TODO`s, stubs, or partial paths).\n"
        "2. Flag reachable `[BLOCKER]` or `[WARNING]` bugs across preconditions, sibling callers, edge cases, and error handling.\n"
        "3. Confirm contracts, `## Public Surface`, living specs, and non-vacuous `INV-*` test bindings match the diff.\n"
        '4. Never push commits or modify files. Return strictly a single JSON object matching `{"approved": bool, "reason": str}` (set `"approved": false` if any `[BLOCKER]` or material `[WARNING]` exists).'
    ),
}

DEFAULT_STARTER_AGENTS: tuple[dict[str, Any], ...] = (
    {
        "slug": "default-triage",
        "display_name": "Default Triage",
        "role": "triage",
        "stage": "triage",
        "harness_name": "goose",
        "max_concurrent_runs": 10,
        "allowed_builtins": ["read_file", "search_files", "eidos_context"],
        "allowed_tool_kinds": ["read", "search", "think"],
    },
    {
        "slug": "default-researcher",
        "display_name": "Default Researcher",
        "role": "researcher",
        "stage": "research",
        "harness_name": "goose",
        "max_concurrent_runs": 10,
        "allowed_builtins": ["read_file", "search_files", "eidos_context"],
        "allowed_tool_kinds": ["read", "search", "think"],
    },
    {
        "slug": "default-planner",
        "display_name": "Default Planner",
        "role": "planner",
        "stage": "plan",
        "harness_name": "goose",
        "max_concurrent_runs": 10,
        "allowed_builtins": ["read_file", "search_files", "edit_file", "shell", "eidos_context"],
        "allowed_tool_kinds": ["read", "search", "edit", "execute", "think"],
    },
    {
        "slug": "default-builder",
        "display_name": "Default Builder",
        "role": "builder",
        "stage": "build",
        "harness_name": "goose",
        "max_concurrent_runs": 10,
        "allowed_builtins": ["read_file", "search_files", "edit_file", "delete_file", "shell", "eidos_context"],
        "allowed_tool_kinds": ["read", "search", "edit", "delete", "move", "execute", "think"],
    },
    {
        "slug": "default-reviewer",
        "display_name": "Default Reviewer",
        "role": "reviewer",
        "stage": "review",
        "harness_name": "goose",
        "max_concurrent_runs": 10,
        "allowed_builtins": ["read_file", "search_files", "eidos_context"],
        "allowed_tool_kinds": ["read", "search", "think"],
    },
)

DEFAULT_HARNESSES: tuple[dict[str, Any], ...] = (
    {
        "name": "goose",
        "image": DEFAULT_WORKER_IMAGE,
        "default_timeout_seconds": 1800,
        "max_turns_per_stage": 40,
        "enabled": True,
    },
    {
        "name": "opencode",
        "image": DEFAULT_WORKER_IMAGE,
        "default_timeout_seconds": 1800,
        "max_turns_per_stage": 40,
        "enabled": True,
    },
)


def default_factory_settings_dict(
    *,
    temporal_address: str = "localhost:7233",
    temporal_namespace: str = "default",
    temporal_task_queue: str = "eidos-factory",
    deployment_mode: str = "full",
) -> dict[str, Any]:
    """Return canonical first-boot factory_settings values."""
    return {
        "factory_name": "eidos-factory",
        "setup_completed": False,
        "deployment_mode": deployment_mode,
        "remote_index_config": {
            "enable_embeddings": False,
            "history_depth": 500,
            "max_snapshots": 5,
            "poll_interval_seconds": 0,
            "public_url": None,
        },
        "base_ref": "origin/main",
        "strict_drift": True,
        "fail_on_warnings": True,
        "spec_approval": dict(DEFAULT_SPEC_APPROVAL),
        "protected_paths": list(DEFAULT_PROTECTED_PATHS),
        "merge_policy": dict(DEFAULT_MERGE_POLICY),
        "temporal_address": temporal_address,
        "temporal_namespace": temporal_namespace,
        "temporal_task_queue": temporal_task_queue,
        "holdout": None,
        "allowed_egress_hosts": list(DEFAULT_ALLOWED_EGRESS_HOSTS),
    }


def build_factory_config_snapshot(
    *,
    settings: FactorySettingsRecord | None = None,
    repos: list[RepoRecord] | None = None,
    providers: list[ProviderConfigRecord] | None = None,
    harness_image: str = DEFAULT_WORKER_IMAGE,
    default_timeout_seconds: int = 1800,
    max_turns_per_stage: int = 40,
    default_harness: HarnessName = "goose",
) -> FactoryConfig:
    """Build a strict in-memory FactoryConfig snapshot from PostgreSQL state or canonical defaults."""
    spec_approval_raw = (settings.spec_approval if settings is not None else None) or DEFAULT_SPEC_APPROVAL
    merge_policy_raw = (settings.merge_policy if settings is not None else None) or DEFAULT_MERGE_POLICY
    holdout_raw = settings.holdout if settings is not None else None

    repo_refs: list[RepositoryRef] = []
    for repo in repos or []:
        if not repo.enabled:
            continue
        owner, _, name = repo.slug.partition("/")
        if not owner or not name:
            continue
        repo_refs.append(
            RepositoryRef(
                owner=owner,
                name=name,
                forge=repo.forge,
                tokenEnv=repo.token_env,
                webhookSecretEnv=repo.webhook_secret_env,
                apiBaseUrl=repo.api_base_url,
            )
        )
    if not repo_refs:
        repo_refs = [RepositoryRef(owner="unconfigured", name="pending-setup", forge="github")]

    provider_map: dict[str, ProviderConfig] = {}
    for p in providers or []:
        if not p.enabled:
            continue
        provider_map[p.name] = ProviderConfig(
            apiKeyEnv=p.api_key_env,
            maxConcurrentRuns=p.max_concurrent_runs,
            backoffMaxRetries=p.backoff_max_retries,
        )

    holdout_cfg = HoldoutSuiteConfig.model_validate(holdout_raw) if isinstance(holdout_raw, dict) else None

    return FactoryConfig(
        schemaVersion="0.1",
        name=settings.factory_name if settings is not None else "eidos-factory",
        repositories=repo_refs,
        workerDefaults=WorkerDefaults(harness=default_harness, runner="db-managed"),
        secrets=sorted({p.api_key_env for p in provider_map.values()}),
        networkPolicy=NetworkPolicy(
            allowEgressHosts=(
                list(settings.allowed_egress_hosts) if settings is not None else list(DEFAULT_ALLOWED_EGRESS_HOSTS)
            )
        ),
        **{
            "x-eidos": EidosFactoryExtension(
                baseRef=settings.base_ref if settings is not None else "origin/main",
                strictDrift=settings.strict_drift if settings is not None else True,
                failOnWarnings=settings.fail_on_warnings if settings is not None else True,
                specApproval=SpecApprovalConfig.model_validate(spec_approval_raw),
                protectedPaths=(
                    list(settings.protected_paths) if settings is not None else list(DEFAULT_PROTECTED_PATHS)
                ),
                mergePolicy=MergePolicyConfig.model_validate(merge_policy_raw),
                providers=provider_map,
                runners=RunnerLimitsConfig(
                    defaultTimeoutSeconds=default_timeout_seconds,
                    maxTurnsPerStage=max_turns_per_stage,
                    prebakedImage=harness_image,
                ),
                temporal=TemporalConfig(
                    address=settings.temporal_address if settings is not None else "localhost:7233",
                    namespace=settings.temporal_namespace if settings is not None else "default",
                    taskQueue=settings.temporal_task_queue if settings is not None else "eidos-factory",
                ),
                holdout=holdout_cfg,
            )
        },
    )


async def seed_factory_defaults(
    store: FactoryStateStore,
    *,
    temporal_address: str = "localhost:7233",
    temporal_namespace: str = "default",
    temporal_task_queue: str = "eidos-factory",
    deployment_mode: str = "full",
) -> None:
    """Idempotently seed factory_settings, goose/opencode harnesses, starter agents, and default allocations."""
    await store.ensure_default_settings(
        **default_factory_settings_dict(
            temporal_address=temporal_address,
            temporal_namespace=temporal_namespace,
            temporal_task_queue=temporal_task_queue,
            deployment_mode=deployment_mode,
        )
    )
    for harness in DEFAULT_HARNESSES:
        await store.ensure_default_harness(
            name=harness["name"],
            image=str(harness["image"]),
            default_timeout_seconds=int(harness["default_timeout_seconds"]),
            max_turns_per_stage=int(harness["max_turns_per_stage"]),
            enabled=bool(harness["enabled"]),
        )
    existing_agents = {agent.slug: agent for agent in await store.list_agent_profiles(include_disabled=True)}
    existing_rules = await store.list_allocation_rules(include_disabled=True)
    existing_stages = {
        rule.stage
        for rule in existing_rules
        if rule.repo_id is None and rule.mode is None and rule.domain_tag is None and rule.label_tag is None
    }
    for starter in DEFAULT_STARTER_AGENTS:
        slug = str(starter["slug"])
        role: AgentRole = starter["role"]
        stage: AllocationStage = starter["stage"]
        agent = existing_agents.get(slug)
        if agent is None:
            agent = await store.create_agent_profile(
                slug=slug,
                display_name=str(starter["display_name"]),
                role=role,
                harness_name=starter["harness_name"],
                provider_name=None,
                model=None,
                max_concurrent_runs=int(starter["max_concurrent_runs"]),
                prompt_body=DEFAULT_STARTER_PROMPTS[role],
                allowed_builtins=tuple(starter["allowed_builtins"]),
                allowed_tool_kinds=tuple(starter["allowed_tool_kinds"]),
                mcps=(),
                enabled=True,
                actor="system:seed",
                change_summary="Seeded starter agent profile",
            )
            existing_agents[slug] = agent
        if stage not in existing_stages:
            await store.create_allocation_rule(
                repo_id=None,
                mode=None,
                stage=stage,
                domain_tag=None,
                label_tag=None,
                priority=1000,
                agent_profile_id=agent.id,
                enabled=True,
                actor="system:seed",
            )
            existing_stages.add(stage)
