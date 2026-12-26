"""Concrete zero-LLM-SDK StageExecutor with SHA-pinned spec re-hashing and full-payload artifact integrity."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import shutil
import uuid
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import orjson

from factory_core.adapters.base import McpServerSpec
from factory_core.config.schema import FactoryConfig, parse_concurrency_ceiling
from factory_core.contracts.index import IndexBlastRadiusProtocol, IndexServiceError, validate_index_service_url
from factory_core.contracts.workflows import ResolvedAgentSpec, TriageOutcome
from factory_core.db.repository import FactoryStateStore
from factory_core.forge_broker import (
    DEFAULT_GITHUB_API_URL,
    DEFAULT_GITLAB_API_URL,
    GitHubForgeBroker,
    GitLabForgeBroker,
)
from factory_core.forge_broker.base import (
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBroker,
    PullRequestRef,
)
from factory_core.gatekeeper.contract_hash import DEFAULT_HASH_SECTIONS
from factory_core.gatekeeper.holdout import DockerHoldoutConfig, HoldoutSuiteResult, run_holdout_suite
from factory_core.gatekeeper.protected_paths import (
    extract_patch_paths,
    extract_patch_symlink_paths,
    find_protected_path_violations,
)
from factory_core.gatekeeper.spec_approval import (
    SpecApprovalCheckResult,
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_delta_mutations,
    parse_spec_delta_frontmatter,
)
from worker.services.artifacts import (
    _HEX64_RE,
    FilesystemPatchArtifactStore,
    PatchArtifactStore,
    PatchArtifactStoreProtocol,
    PostgresPatchArtifactStore,
    StagedPatchArtifact,
    _check_unique_file_changes,
    _delta_path_matches_spec_id,
    _normalize_spec_id,
    compute_artifact_digest,
)
from worker.services.sandboxes import (
    CliEidosVerifier,
    EidosVerifierProtocol,
    KubernetesStageSandboxRunner,
    LocalDockerSandboxRunner,
    SandboxRunnerProtocol,
    StageRunOutput,
    _apply_patch_to_temp_clone,
    _clone_repo_at_ref,
    _create_seeded_temp_repo,
    _extract_file_changes_from_clone,
    _git_local_commit,
    _minimal_env,
    _write_file_changes_to_clone,
    clone_remote_repo_isolated,
)
from worker.workflows.archive import DeltaArchiveResult
from worker.workflows.single_pr import (
    BuildVerifyOutcome,
    DraftSpecPlan,
    PublishOutcome,
    ReviewOutcome,
)

_HEX_SHA_RE = re.compile(r"\A(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_MAX_PROMPT_DELTA_CHARS = 8_000
_MAX_PROMPT_DIFF_CHARS = 12_000
_VALID_STAGE1_DELTA_STATUSES: frozenset[str] = frozenset({"proposed", "in_review"})


def _extract_assistant_text_from_goose(parsed: object) -> str | None:
    """Extract final assistant text from a Goose CLI JSON envelope or message event if present."""
    if not isinstance(parsed, dict):
        return None
    for key in ("result", "output", "response"):
        if isinstance(parsed.get(key), str):
            return parsed[key]
    if parsed.get("role") == "assistant":
        content = parsed.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = [
                item["text"]
                for item in content
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
            ]
            if texts:
                return "\n".join(texts)
    message = parsed.get("message")
    if isinstance(message, dict):
        nested = _extract_assistant_text_from_goose(message)
        if nested is not None:
            return nested
    messages = parsed.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            nested = _extract_assistant_text_from_goose(msg)
            if nested is not None:
                return nested
    return None


def _verdict_from_mapping(parsed: object) -> ReviewOutcome | None:
    if isinstance(parsed, dict) and isinstance(parsed.get("approved"), bool):
        reason = parsed.get("reason", "")
        return ReviewOutcome(approved=parsed["approved"], reason=str(reason)[:300] if reason is not None else "")
    return None


def _verdict_from_text_or_fence(raw_text: str) -> ReviewOutcome | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = orjson.loads(stripped)
        direct = _verdict_from_mapping(parsed)
        if direct is not None:
            return direct
    except orjson.JSONDecodeError:
        pass
    fenced_blocks = _FENCED_JSON_RE.findall(stripped)
    if len(fenced_blocks) == 1:
        try:
            fenced = orjson.loads(fenced_blocks[0].strip())
        except orjson.JSONDecodeError:
            return None
        return _verdict_from_mapping(fenced)
    return None


def _parse_review_verdict(stdout: str) -> ReviewOutcome:
    """Parse strict JSON review verdict (bare, fenced, JSONL stream, or Goose CLI envelope), failing closed."""
    text = stdout.strip()
    if not text:
        return ReviewOutcome(approved=False, reason="Reviewer produced empty output.")

    try:
        parsed = orjson.loads(text)
    except orjson.JSONDecodeError:
        # Try single fenced JSON block first (only when exactly one block exists).
        fenced_verdict = _verdict_from_text_or_fence(text)
        if fenced_verdict is not None:
            return fenced_verdict
        # Fall back to JSONL stream (e.g., Goose CLI streaming JSON output), scanning from the final event backward.
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) > 1:
            parsed_lines: list[object] = []
            for line in lines:
                try:
                    parsed_lines.append(orjson.loads(line))
                except orjson.JSONDecodeError:
                    parsed_lines = []
                    break
            for item in reversed(parsed_lines):
                direct = _verdict_from_mapping(item)
                if direct is not None:
                    return direct
                assistant_text = _extract_assistant_text_from_goose(item)
                if assistant_text is not None:
                    nested_verdict = _verdict_from_text_or_fence(assistant_text)
                    if nested_verdict is not None:
                        return nested_verdict
        return ReviewOutcome(approved=False, reason="Reviewer output was not valid JSON.")

    direct = _verdict_from_mapping(parsed)
    if direct is not None:
        return direct
    nested_text = _extract_assistant_text_from_goose(parsed)
    if nested_text is not None:
        nested_verdict = _verdict_from_text_or_fence(nested_text)
        if nested_verdict is not None:
            return nested_verdict
        return ReviewOutcome(approved=False, reason="Reviewer assistant message was not valid JSON.")
    return ReviewOutcome(approved=False, reason="Reviewer JSON must contain boolean 'approved'.")


def _extract_unique_delta_change(file_changes: Sequence[FileChange], spec_id: str) -> FileChange | None:
    _check_unique_file_changes(file_changes)
    matches = [change for change in file_changes if _delta_path_matches_spec_id(change.path, spec_id)]
    if not matches:
        return None
    if len(matches) > 1:
        raise ValueError(f"Multiple SpecDelta files matched '{spec_id}': {[m.path for m in matches]}")
    delta_change = matches[0]
    if delta_change.action == "delete":
        raise ValueError(f"SpecDelta '{delta_change.path}' must not be deleted.")
    return delta_change


async def verify_and_fetch_pinned_spec_approval(
    broker: ForgeBroker,
    *,
    pr_ref: PullRequestRef,
    delta_path: str,
    expected_contract_hash: str,
    sections: Sequence[str] = DEFAULT_HASH_SECTIONS,
) -> tuple[SpecApprovalCheckResult, str]:
    """Fetch delta_path strictly at pr_ref.head_sha, verify its contract hash, and return (result, delta_md)."""
    pinned_sha = pr_ref.head_sha.strip()
    if not _HEX_SHA_RE.fullmatch(pinned_sha):
        return (
            SpecApprovalCheckResult(
                approved=False,
                expected_hash=expected_contract_hash.strip().lower(),
                actual_hash=None,
                reason="Draft PR head_sha must be a pinned full commit SHA (40 or 64 hex chars).",
            ),
            "",
        )
    delta_md = await broker.get_file_contents(pinned_sha, delta_path)
    return evaluate_spec_approval(delta_md, expected_contract_hash, sections=sections), delta_md


async def verify_pinned_spec_approval(
    broker: ForgeBroker,
    *,
    pr_ref: PullRequestRef,
    delta_path: str,
    expected_contract_hash: str,
    sections: Sequence[str] = DEFAULT_HASH_SECTIONS,
) -> SpecApprovalCheckResult:
    """Fetch delta_path strictly at pr_ref.head_sha and verify canonical Option 1 contract hash.

    Rejects empty or mutable branch refs; push-time freshness is enforced by
    ForgeBroker.push_and_mark_ready checking live_sha == expected_head_sha.
    """
    result, _ = await verify_and_fetch_pinned_spec_approval(
        broker,
        pr_ref=pr_ref,
        delta_path=delta_path,
        expected_contract_hash=expected_contract_hash,
        sections=sections,
    )
    return result


@dataclass(frozen=True, slots=True)
class HoldoutConfig:
    """Optional external holdout suite executed in an isolated container outside the builder sandbox."""

    command: tuple[str, ...]
    suite_dir: Path
    timeout_seconds: int = 300
    docker_config: DockerHoldoutConfig | None = None
    allow_unsafe_host_exec: bool = False


class HttpIndexBlastRadiusClient:
    """Async HTTP client implementing IndexBlastRadiusProtocol against index-service /v1/blast-radius."""

    def __init__(
        self,
        base_url: str,
        *,
        api_token_env: str = "FACTORY_API_TOKEN",
        host_env: Mapping[str, str] | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        cleaned = validate_index_service_url(base_url)
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0.0:
            raise ValueError("timeout_seconds must be a finite positive number.")
        self._base_url = cleaned
        self._api_token_env = api_token_env
        self._host_env = host_env
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    async def aget_blast_radius(self, target: str, *, depth: int = 2) -> dict[str, Any]:
        """Query POST /v1/blast-radius with Bearer auth and bounded timeout."""
        source = os.environ if self._host_env is None else self._host_env
        token = source.get(self._api_token_env, "").strip()
        if not token:
            raise IndexServiceError(f"Index service token env '{self._api_token_env}' unavailable.", status_code=503)
        try:
            async with httpx.AsyncClient(
                base_url=f"{self._base_url}/",
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    "v1/blast-radius",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    content=orjson.dumps({"target": target, "depth": depth, "min_confidence": "derived"}),
                )
        except httpx.HTTPError as exc:
            raise IndexServiceError(
                f"Index service unreachable: {exc}",
                status_code=502,
                public_message="Index service unreachable.",
            ) from exc
        if resp.status_code != 200:
            raise IndexServiceError(
                f"Index service returned HTTP {resp.status_code}",
                status_code=resp.status_code if 400 <= resp.status_code < 600 else 502,
                public_message="Index blast-radius query failed.",
            )
        try:
            parsed = orjson.loads(resp.content)
        except orjson.JSONDecodeError as exc:
            raise IndexServiceError(
                "Index service returned invalid JSON.",
                status_code=502,
                public_message="Index service returned invalid JSON.",
            ) from exc
        if not isinstance(parsed, dict):
            raise IndexServiceError(
                "Index service returned non-object JSON.",
                status_code=502,
                public_message="Index service returned invalid JSON.",
            )
        return parsed


def _extract_blast_radius_ids(payload: object) -> list[str]:
    if not isinstance(payload, dict):
        return []
    raw_items: object = None
    for key in ("neighbors", "dependents", "affected", "nodes"):
        candidate = payload.get(key)
        if isinstance(candidate, list):
            raw_items = candidate
            break
    if not isinstance(raw_items, list):
        return []
    out: list[str] = []
    for item in raw_items:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            if item.get("depth") == 0:
                continue
            raw_id = item.get("id") or item.get("entity_id")
            if isinstance(raw_id, str) and raw_id.strip():
                out.append(raw_id.strip())
    return out


class FactoryStageExecutor:
    """Concrete StageExecutor coordinating sandboxes, Gatekeeper checks, holdout tests, DB state, and ForgeBroker."""

    def __init__(
        self,
        *,
        config: FactoryConfig,
        repo_path: str | Path | None = None,
        broker: ForgeBroker | None = None,
        sandbox_runner: SandboxRunnerProtocol,
        artifact_store: PatchArtifactStoreProtocol,
        eidos_verifier: EidosVerifierProtocol | None = None,
        holdout: HoldoutConfig | None = None,
        reviewer_provider: str | None = None,
        reviewer_model: str | None = None,
        state_store: FactoryStateStore | None = None,
        expected_repo_id: int | None = None,
        index_service: IndexBlastRadiusProtocol | None = None,
        worker_id: str | None = None,
        lease_ttl_seconds: int = 120,
        lease_wait_seconds: float = 30.0,
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._repo_path: Path | None = Path(repo_path) if repo_path is not None else None
        self._broker = broker
        self._sandbox_runner = sandbox_runner
        self._artifact_store = artifact_store
        self._eidos_verifier = eidos_verifier or CliEidosVerifier(
            strict_drift=config.x_eidos.strict_drift,
            fail_on_warnings=config.x_eidos.fail_on_warnings,
        )
        self._holdout = holdout
        if reviewer_provider is not None and reviewer_provider not in config.x_eidos.providers:
            raise ValueError(f"Configured reviewer_provider '{reviewer_provider}' is not in x-eidos.providers.")
        self._reviewer_provider = reviewer_provider
        self._reviewer_model = reviewer_model.strip() if reviewer_model is not None else None
        self._state_store = state_store
        self._expected_repo_id = expected_repo_id
        self._index_service = index_service
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self._lease_ttl_seconds = max(10, int(lease_ttl_seconds))
        self._lease_wait_seconds = max(0.0, float(lease_wait_seconds))
        self._host_env = host_env
        self._repo_owner = config.repositories[0].owner if config.repositories else "unconfigured"
        self._repo_name = config.repositories[0].name if config.repositories else "unconfigured"
        self._hash_sections = tuple(config.x_eidos.spec_approval.hash_sections)
        self._protected_paths = tuple(config.x_eidos.protected_paths)
        self._status_context = config.x_eidos.spec_approval.status_context
        self._base_ref = config.x_eidos.base_ref
        self._repo_base_branches: dict[int, str] = {}

    @property
    def host_env(self) -> Mapping[str, str] | None:
        """Expose configured host environment mapping for control-plane dynamic repo operations."""
        return self._host_env

    def _target_base_branch(self, repo_id: int) -> str:
        raw = self._repo_base_branches.get(repo_id) or self._base_ref
        return raw.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/").removeprefix("origin/")

    @asynccontextmanager
    async def _repo_context(self, repo_id: int) -> AsyncGenerator[tuple[Path, ForgeBroker, str, str, str]]:
        """Yield (repo_path, broker, owner, name, base_ref), cloning dynamically in multi-repo mode."""
        if self._repo_path is not None and self._broker is not None:
            yield (self._repo_path, self._broker, self._repo_owner, self._repo_name, self._base_ref)
            return
        if self._state_store is None:
            raise RuntimeError("Dynamic multi-repo execution requires state_store.")
        rec = await self._state_store.get_repo(repo_id)
        if rec is None or not rec.enabled:
            raise ValueError(f"Repository {repo_id} not found or disabled.")
        owner, _, name = rec.slug.partition("/")
        if not owner or not name:
            raise ValueError(f"Repository {repo_id} has invalid slug '{rec.slug}'.")
        if not rec.clone_url:
            raise ValueError(f"Repository '{rec.slug}' has no clone_url configured for multi-repo worker mode.")
        settings = await self._state_store.get_factory_settings()
        allowed_approvers = (
            tuple(str(a).strip() for a in (settings.spec_approval.get("allowed_approvers") or ()) if str(a).strip())
            if settings is not None
            else ()
        )
        base_ref = rec.default_branch or self._base_ref
        resolved_token_env = rec.token_env or ("GITHUB_TOKEN" if rec.forge == "github" else "GITLAB_TOKEN")
        clone_dir = await asyncio.to_thread(
            clone_remote_repo_isolated,
            rec.clone_url,
            base_ref,
            token_env=resolved_token_env,
            host_env=self._host_env,
            allow_private_host=False,
            allow_loopback=False,
        )
        broker: ForgeBroker | None = None
        try:
            if rec.forge == "github":
                broker = GitHubForgeBroker(
                    owner=owner,
                    repo=name,
                    token_env=resolved_token_env,
                    webhook_secret_env=rec.webhook_secret_env or "GITHUB_WEBHOOK_SECRET",
                    api_base_url=rec.api_base_url or DEFAULT_GITHUB_API_URL,
                    allowed_approvers=allowed_approvers,
                    host_env=self._host_env,
                )
            elif rec.forge == "gitlab":
                broker = GitLabForgeBroker(
                    owner=owner,
                    repo=name,
                    token_env=resolved_token_env,
                    webhook_secret_env=rec.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN",
                    api_base_url=rec.api_base_url or DEFAULT_GITLAB_API_URL,
                    allowed_approvers=allowed_approvers,
                    host_env=self._host_env,
                )
            else:
                raise ValueError(f"Unsupported forge '{rec.forge}' for multi-repo worker mode.")
            self._repo_base_branches[repo_id] = base_ref
            yield (clone_dir, broker, owner, name, "HEAD")
        finally:
            if broker is not None:
                aclose_fn = getattr(broker, "aclose", None)
                if callable(aclose_fn):
                    await aclose_fn()
            await asyncio.to_thread(shutil.rmtree, clone_dir.parent, True)

    def _build_mcp_specs_and_snapshot(
        self, agent_spec: ResolvedAgentSpec | None
    ) -> tuple[tuple[McpServerSpec, ...], dict[str, Any] | None]:
        if agent_spec is None or not agent_spec.mcps:
            return ((), None)
        provider_key_upper = agent_spec.provider_api_key_env.strip().upper()
        forbidden_provider_keys = {provider_key_upper}
        if provider_key_upper == "GEMINI_API_KEY":
            forbidden_provider_keys.add("GOOGLE_API_KEY")
        elif provider_key_upper == "GOOGLE_API_KEY":
            forbidden_provider_keys.add("GEMINI_API_KEY")
        for m in agent_spec.mcps:
            if m.auth_token_env and m.auth_token_env.strip().upper() in forbidden_provider_keys:
                raise ValueError(f"MCP server '{m.slug}' cannot reference provider API key env '{m.auth_token_env}'.")
        specs = tuple(
            McpServerSpec(
                slug=m.slug,
                transport=m.transport,
                url=m.url,
                allow_private_host=m.allow_private_host,
                auth_header_name=m.auth_header_name,
                auth_token_env=m.auth_token_env,
                allowed_tools=m.allowed_tools,
            )
            for m in agent_spec.mcps
        )
        snapshot = {
            "servers": [
                {
                    "slug": m.slug,
                    "transport": m.transport,
                    "url": m.url,
                    "allowed_tools": list(m.allowed_tools),
                }
                for m in agent_spec.mcps
            ]
        }
        return (specs, snapshot)

    async def _run_stage_with_lease(
        self,
        *,
        ticket_id: int,
        role: str,
        prompt: str,
        repo_path: Path,
        base_ref: str,
        provider: str,
        model: str,
        api_key_env: str,
        read_only: bool,
        timeout_seconds: int,
        max_turns: int,
        agent_spec: ResolvedAgentSpec | None,
        repo_id: int | None = None,
    ) -> tuple[StageRunOutput, str, dict[str, Any] | None]:
        harness_name = (
            agent_spec.harness_name if agent_spec is not None else (self._config.worker_defaults.harness or "goose")
        )
        eff_timeout = agent_spec.default_timeout_seconds if agent_spec is not None else timeout_seconds
        eff_max_turns = agent_spec.max_turns_per_stage if agent_spec is not None else max_turns
        mcp_specs, mcp_snapshot = self._build_mcp_specs_and_snapshot(agent_spec)
        allowed_builtins = agent_spec.allowed_builtins if agent_spec is not None else ()
        allowed_tool_kinds = agent_spec.allowed_tool_kinds if agent_spec is not None else ()

        async def _invoke() -> StageRunOutput:
            return await self._sandbox_runner.run_stage(
                role=role,
                prompt=prompt,
                repo_path=repo_path,
                base_ref=base_ref,
                provider=provider,
                model=model,
                api_key_env=api_key_env,
                read_only=read_only,
                timeout_seconds=eff_timeout,
                max_turns=eff_max_turns,
                harness_name=harness_name,
                allowed_builtins=allowed_builtins,
                allowed_tool_kinds=allowed_tool_kinds,
                mcp_servers=mcp_specs,
                repo_id=repo_id,
            )

        if self._state_store is None or agent_spec is None:
            return (await _invoke(), harness_name, mcp_snapshot)

        lease_id = f"lease-{ticket_id}-{role}-{uuid.uuid4().hex[:12]}"
        env_src = os.environ if self._host_env is None else self._host_env
        ceiling = parse_concurrency_ceiling(env_src.get("FACTORY_MAX_CONCURRENCY_CEILING"))
        deadline = asyncio.get_running_loop().time() + self._lease_wait_seconds
        acquired = False
        while True:
            acquired = await self._state_store.acquire_runtime_lease(
                lease_id,
                provider_name=provider,
                provider_max_concurrent=agent_spec.provider_max_concurrent_runs,
                worker_id=self._worker_id,
                agent_profile_id=agent_spec.agent_profile_id,
                agent_max_concurrent=agent_spec.max_concurrent_runs,
                ceiling=ceiling,
                ticket_id=ticket_id,
                ttl_seconds=self._lease_ttl_seconds,
            )
            if acquired:
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError(
                    f"Runtime concurrency lease unavailable for provider='{provider}' agent='{agent_spec.agent_slug}'."
                )
            await asyncio.sleep(0.5)

        lost_lease = asyncio.Event()
        stage_task = asyncio.create_task(_invoke())

        state_store = self._state_store
        assert state_store is not None

        async def _heartbeat() -> None:
            interval = max(1.0, self._lease_ttl_seconds / 3.0)
            last_ok = asyncio.get_running_loop().time()
            while not stage_task.done():
                await asyncio.sleep(interval)
                if stage_task.done():
                    return
                try:
                    alive = await state_store.heartbeat_runtime_lease(
                        lease_id,
                        worker_id=self._worker_id,
                        ttl_seconds=self._lease_ttl_seconds,
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning("Runtime lease heartbeat failed for %s: %s", lease_id, exc)
                    if asyncio.get_running_loop().time() - last_ok >= self._lease_ttl_seconds * 0.6:
                        lost_lease.set()
                        stage_task.cancel()
                        return
                    continue
                if not alive:
                    lost_lease.set()
                    stage_task.cancel()
                    return
                last_ok = asyncio.get_running_loop().time()

        hb_task = asyncio.create_task(_heartbeat())
        try:
            try:
                out = await stage_task
            except asyncio.CancelledError:
                if lost_lease.is_set():
                    raise RuntimeError("Runtime lease lost; aborted running sandbox stage.") from None
                raise
            return (out, harness_name, mcp_snapshot)
        finally:
            hb_task.cancel()
            with suppress(asyncio.CancelledError):
                await hb_task
            with suppress(Exception):
                await self._state_store.release_runtime_lease(lease_id, worker_id=self._worker_id)

    def _compose_agent_prompt(self, role: str, body: str, agent_spec: ResolvedAgentSpec | None = None) -> str:
        if agent_spec is not None and agent_spec.prompt_body.strip():
            return f"{agent_spec.prompt_body.strip()[:8192]}\n\n{body}"
        return self._compose_stage_prompt(role, body)

    async def triage_ticket(
        self,
        repo_id: int,
        ticket_id: int,
        title: str,
        body: str,
        agent_spec: ResolvedAgentSpec,
    ) -> TriageOutcome:
        self._assert_repo_id(repo_id)
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "triaging")
        prompt = f"Triage ticket #{ticket_id} (repo_id={repo_id}): {title}\n\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}"
        async with self._repo_context(repo_id) as (active_repo, _broker, _owner, _name, active_base_ref):
            output, harness_name, mcp_snapshot = await self._run_stage_with_lease(
                ticket_id=ticket_id,
                role="triage",
                prompt=self._compose_agent_prompt("triage", prompt, agent_spec),
                repo_path=active_repo,
                base_ref=active_base_ref,
                provider=agent_spec.provider_name,
                model=agent_spec.model,
                api_key_env=agent_spec.provider_api_key_env,
                read_only=True,
                timeout_seconds=agent_spec.default_timeout_seconds,
                max_turns=agent_spec.max_turns_per_stage,
                agent_spec=agent_spec,
                repo_id=repo_id,
            )
        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="triage",
                provider=agent_spec.provider_name,
                model=agent_spec.model,
                harness=harness_name,
                exit_code=output.exit_code,
                agent_profile_id=agent_spec.agent_profile_id,
                agent_version=agent_spec.agent_version,
                mcp_snapshot=mcp_snapshot,
            )
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:triage",
                event_type="triage_completed",
                payload={"exit_code": output.exit_code, "timed_out": output.timed_out},
            )
        if output.timed_out or output.exit_code != 0:
            raise RuntimeError(f"Triage failed for ticket #{ticket_id} (exit={output.exit_code}).")
        return TriageOutcome(ok=True, summary=output.stdout.strip()[:500])

    def _assert_repo_id(self, repo_id: int) -> None:
        if self._expected_repo_id is not None and repo_id != self._expected_repo_id:
            raise ValueError(
                f"Worker is bound to repo_id={self._expected_repo_id}; refusing task for repo_id={repo_id}."
            )

    def _resolve_provider(self, provider: str) -> tuple[str, str]:
        cleaned = provider.strip()
        providers = self._config.x_eidos.providers
        if cleaned not in providers:
            raise ValueError(f"Provider '{provider}' is not configured under x-eidos.providers.")
        return cleaned, providers[cleaned].api_key_env

    def _provider_api_key_env(self, provider: str | None = None) -> tuple[str, str]:
        providers = self._config.x_eidos.providers
        if provider is not None:
            return self._resolve_provider(provider)
        if providers:
            first_name = sorted(providers)[0]
            return first_name, providers[first_name].api_key_env
        raise ValueError("No model provider configured under x-eidos.providers.")

    def _resolve_reviewer_model(self) -> str:
        candidate = (self._reviewer_model or self._config.worker_defaults.model or "").strip()
        if not candidate:
            raise ValueError("Reviewer model must be explicitly configured (reviewer_model or workerDefaults.model).")
        return candidate

    def _check_protected(self, patch_text: str, changes: Sequence[FileChange]) -> list[str]:
        paths = list(extract_patch_paths(patch_text))
        for change in changes:
            if change.path not in paths:
                paths.append(change.path)
        return find_protected_path_violations(paths, self._protected_paths)

    def _load_worker_role_prompt(self, role: str) -> str:
        """Load embedded default prompt constant from factory_core.db.seed (zero runtime workers/ reads)."""
        from factory_core.db.seed import DEFAULT_STARTER_PROMPTS

        if not re.fullmatch(r"\A[a-z][a-z0-9_-]{0,31}\Z", role):
            return ""
        return DEFAULT_STARTER_PROMPTS.get(role, "")[:8192]

    def _compose_stage_prompt(self, role: str, body: str) -> str:
        template = self._load_worker_role_prompt(role)
        if not template:
            return body
        return f"{template}\n\n{body}"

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
        self._assert_repo_id(repo_id)
        if agent_spec is not None:
            resolved_provider = agent_spec.provider_name
            api_key_env = agent_spec.provider_api_key_env
            eff_model = agent_spec.model
        else:
            resolved_provider, api_key_env = self._resolve_provider(provider)
            eff_model = model
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "triaging")
        prompt_parts = [
            f"Run isolated exploration spike {spec_id} for ticket #{ticket_id} (repo_id={repo_id}): {title}",
        ]
        if body.strip():
            prompt_parts.append(f"\nTicket details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        async with self._repo_context(repo_id) as (active_repo, _broker, _owner, _name, active_base_ref):
            output, harness_name, mcp_snapshot = await self._run_stage_with_lease(
                ticket_id=ticket_id,
                role="researcher",
                prompt=self._compose_agent_prompt("researcher", "\n".join(prompt_parts), agent_spec),
                repo_path=active_repo,
                base_ref=active_base_ref,
                provider=resolved_provider,
                model=eff_model,
                api_key_env=api_key_env,
                read_only=False,
                timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                max_turns=self._config.x_eidos.runners.max_turns_per_stage,
                agent_spec=agent_spec,
                repo_id=repo_id,
            )
        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="explore",
                provider=resolved_provider,
                model=eff_model,
                harness=harness_name,
                exit_code=output.exit_code,
                agent_profile_id=agent_spec.agent_profile_id if agent_spec is not None else None,
                agent_version=agent_spec.agent_version if agent_spec is not None else None,
                mcp_snapshot=mcp_snapshot,
            )
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:researcher",
                event_type="exploration_completed",
                payload={"spec_id": spec_id, "exit_code": output.exit_code, "timed_out": output.timed_out},
            )
        if output.timed_out or output.exit_code != 0:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            raise RuntimeError(f"Exploration spike {spec_id} failed (exit={output.exit_code}).")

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
        self._assert_repo_id(repo_id)
        if agent_spec is not None:
            resolved_provider = agent_spec.provider_name
            api_key_env = agent_spec.provider_api_key_env
            eff_model = agent_spec.model
        else:
            resolved_provider, api_key_env = self._resolve_provider(provider)
            eff_model = model
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "planning")
        prompt_parts = [
            f"Create Draft SpecDelta {spec_id} (status: in_review) for ticket #{ticket_id}: {title}",
        ]
        if body.strip():
            prompt_parts.append(f"\nTicket details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        async with self._repo_context(repo_id) as (active_repo, active_broker, _owner, _name, active_base_ref):
            output, harness_name, mcp_snapshot = await self._run_stage_with_lease(
                ticket_id=ticket_id,
                role="planner",
                prompt=self._compose_agent_prompt("planner", "\n".join(prompt_parts), agent_spec),
                repo_path=active_repo,
                base_ref=active_base_ref,
                provider=resolved_provider,
                model=eff_model,
                api_key_env=api_key_env,
                read_only=False,
                timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                max_turns=self._config.x_eidos.runners.max_turns_per_stage,
                agent_spec=agent_spec,
                repo_id=repo_id,
            )
            if self._state_store is not None:
                await self._state_store.record_worker_run(
                    ticket_id=ticket_id,
                    stage="plan",
                    provider=resolved_provider,
                    model=eff_model,
                    harness=harness_name,
                    exit_code=output.exit_code,
                    agent_profile_id=agent_spec.agent_profile_id if agent_spec is not None else None,
                    agent_version=agent_spec.agent_version if agent_spec is not None else None,
                    mcp_snapshot=mcp_snapshot,
                )
            if output.timed_out or output.exit_code != 0:
                if self._state_store is not None:
                    await self._state_store.update_ticket_state(ticket_id, "failed")
                raise RuntimeError(f"Planner failed for {spec_id} (exit={output.exit_code}).")
            violations = self._check_protected(output.patch_text, output.file_changes)
            if violations:
                raise RuntimeError(f"Planner patch touched protected paths: {violations}")
            delta_change = _extract_unique_delta_change(output.file_changes, spec_id)
            if delta_change is None:
                raise RuntimeError(f"Planner output is missing Draft SpecDelta file for '{spec_id}'.")
            if len(output.file_changes) != 1:
                raise RuntimeError(
                    "Stage 1 Draft Spec PR must contain only the single SpecDelta file (no code changes)."
                )
            contract_hash = compute_delta_contract_hash(delta_change.content, sections=self._hash_sections)
            frontmatter = parse_spec_delta_frontmatter(delta_change.content)
            fm_id = str(frontmatter.get("id", "")).strip().upper()
            if fm_id != spec_id.strip().upper():
                raise RuntimeError(f"Stage 1 SpecDelta frontmatter id '{fm_id}' does not match allocated '{spec_id}'.")
            fm_status = str(frontmatter.get("status", "")).strip().lower()
            if fm_status not in _VALID_STAGE1_DELTA_STATUSES:
                raise RuntimeError(
                    f"Stage 1 SpecDelta status '{fm_status}' must be one of {sorted(_VALID_STAGE1_DELTA_STATUSES)}."
                )
            direct_targets: list[str] = []
            for item in extract_delta_mutations(frontmatter):
                target = item.get("target")
                if not isinstance(target, str) or not target.strip():
                    raise RuntimeError("SpecDelta mutation entry has missing or non-string 'target'.")
                cleaned_target = target.strip()
                if cleaned_target not in direct_targets:
                    direct_targets.append(cleaned_target)

            lock_scopes_list = list(direct_targets)
            if self._index_service is not None:
                direct_set = set(direct_targets)
                seen_blast: set[str] = set()
                for target in direct_targets:
                    try:
                        blast_payload = await self._index_service.aget_blast_radius(target, depth=1)
                    except Exception as exc:
                        logging.getLogger(__name__).warning("Blast-radius lookup failed for '%s': %s", target, exc)
                        continue
                    for dep_id in _extract_blast_radius_ids(blast_payload):
                        if dep_id not in direct_set and dep_id not in seen_blast:
                            seen_blast.add(dep_id)
                            lock_scopes_list.append(f"blast:{dep_id}")

            branch = f"factory/ticket-{ticket_id}"
            pr_ref = await active_broker.open_draft_pr(
                DraftSpecPRRequest(
                    branch=branch,
                    base_branch=self._target_base_branch(repo_id),
                    title=f"[Spec] {spec_id}: {title}",
                    body=f"Draft SpecDelta `{spec_id}` for ticket #{ticket_id} (repo_id={repo_id}).",
                    commit_message=f"spec: propose {spec_id} for ticket #{ticket_id}",
                    files=[delta_change],
                    draft=True,
                )
            )
        if self._state_store is not None:
            await self._state_store.record_draft_pr(
                ticket_id,
                pr_number=pr_ref.number,
                branch_name=pr_ref.branch,
                draft_head_sha=pr_ref.head_sha,
                dlt_id=spec_id,
                approved_contract_hash=contract_hash,
                state="awaiting_spec_approval",
            )
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:planner",
                event_type="draft_spec_pr_opened",
                payload={
                    "spec_id": spec_id,
                    "pr_number": pr_ref.number,
                    "head_sha": pr_ref.head_sha,
                    "delta_path": delta_change.path,
                    "contract_hash": contract_hash,
                },
            )
        return DraftSpecPlan(
            pr_number=pr_ref.number,
            branch=pr_ref.branch,
            head_sha=pr_ref.head_sha,
            contract_hash=contract_hash,
            lock_scopes=tuple(lock_scopes_list),
            delta_path=delta_change.path,
        )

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
        self._assert_repo_id(repo_id)
        async with self._repo_context(repo_id) as (
            active_repo,
            active_broker,
            active_owner,
            active_name,
            active_base_ref,
        ):
            return await self._build_and_verify_with_repo(
                repo_id=repo_id,
                ticket_id=ticket_id,
                spec_id=spec_id,
                pr_number=pr_number,
                branch=branch,
                base_head_sha=base_head_sha,
                expected_contract_hash=expected_contract_hash,
                provider=provider,
                model=model,
                title=title,
                body=body,
                file_paths=file_paths,
                delta_path=delta_path,
                agent_spec=agent_spec,
                active_repo=active_repo,
                active_broker=active_broker,
                active_owner=active_owner,
                active_name=active_name,
                active_base_ref=active_base_ref,
            )

    async def _build_and_verify_with_repo(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str,
        body: str,
        file_paths: Sequence[str],
        delta_path: str,
        agent_spec: ResolvedAgentSpec | None,
        active_repo: Path,
        active_broker: ForgeBroker,
        active_owner: str,
        active_name: str,
        active_base_ref: str,
    ) -> BuildVerifyOutcome:

        async def _fail(error: str) -> BuildVerifyOutcome:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            return BuildVerifyOutcome(ok=False, error=error)

        has_spec = spec_id is not None
        has_pr = pr_number is not None
        has_hash = bool(expected_contract_hash.strip())
        if any((has_spec, has_pr, has_hash)) and not all((has_spec, has_pr, has_hash)):
            return await _fail(
                "Partial Planned/Direct arguments rejected: provide all of spec_id, pr_number, and expected_contract_hash, or none."
            )
        is_planned = all((has_spec, has_pr, has_hash))
        resolved_delta_path: str | None = None
        if is_planned and spec_id is not None:
            cleaned_delta_path = delta_path.strip()
            if cleaned_delta_path:
                if not _delta_path_matches_spec_id(cleaned_delta_path, spec_id):
                    return await _fail(f"Provided delta_path '{cleaned_delta_path}' does not match '{spec_id}'.")
                resolved_delta_path = cleaned_delta_path
            else:
                resolved_delta_path = f"eidos/deltas/{_normalize_spec_id(spec_id)}.md"

        approved_delta_md = ""
        # Planned mode: verify pinned Draft PR head commit before spending builder compute.
        if is_planned and resolved_delta_path is not None and pr_number is not None:
            pr_ref = PullRequestRef(
                forge=active_broker.forge,
                owner=active_owner,
                repo=active_name,
                number=pr_number,
                branch=branch,
                head_sha=base_head_sha,
                url=f"pr://{pr_number}",
                draft=True,
            )
            pre_check, approved_delta_md = await verify_and_fetch_pinned_spec_approval(
                active_broker,
                pr_ref=pr_ref,
                delta_path=resolved_delta_path,
                expected_contract_hash=expected_contract_hash,
                sections=self._hash_sections,
            )
            if not pre_check.approved:
                return await _fail(pre_check.reason)

        if agent_spec is not None:
            resolved_provider = agent_spec.provider_name
            api_key_env = agent_spec.provider_api_key_env
            eff_model = agent_spec.model
        else:
            resolved_provider, api_key_env = self._resolve_provider(provider)
            eff_model = model
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "building")

        prompt_lines: list[str] = []
        if is_planned:
            prompt_lines.append(
                f"Implement approved SpecDelta {spec_id} ({resolved_delta_path}) for ticket #{ticket_id} (repo_id={repo_id})."
            )
        else:
            prompt_lines.append(f"Implement Direct Mode fix for ticket #{ticket_id} (repo_id={repo_id}).")
        if title.strip():
            prompt_lines.append(f"Title: {title.strip()}")
        if body.strip():
            prompt_lines.append(f"Details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        if file_paths:
            prompt_lines.append(f"Target files: {', '.join(file_paths)}")
        if approved_delta_md.strip():
            prompt_lines.append(f"Approved SpecDelta:\n{approved_delta_md[:_MAX_PROMPT_DELTA_CHARS]}")

        seeded_builder_repo: Path | None = None
        stage_repo = active_repo
        stage_base_ref = active_base_ref
        if is_planned and resolved_delta_path is not None and approved_delta_md and (active_repo / ".git").exists():
            try:
                seeded_builder_repo = await asyncio.to_thread(
                    _create_seeded_temp_repo,
                    active_repo,
                    active_base_ref,
                    seed_files=(FileChange(path=resolved_delta_path, content=approved_delta_md, action="create"),),
                    prefix="eidos-factory-builder-",
                )
                stage_repo = seeded_builder_repo
                stage_base_ref = "HEAD"
            except (RuntimeError, ValueError) as exc:
                return await _fail(f"Failed to seed Stage 2 workspace: {exc}")

        try:
            try:
                output, harness_name, mcp_snapshot = await self._run_stage_with_lease(
                    ticket_id=ticket_id,
                    role="builder",
                    prompt=self._compose_agent_prompt("builder", "\n\n".join(prompt_lines), agent_spec),
                    repo_path=stage_repo,
                    base_ref=stage_base_ref,
                    provider=resolved_provider,
                    model=eff_model,
                    api_key_env=api_key_env,
                    read_only=False,
                    timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                    max_turns=self._config.x_eidos.runners.max_turns_per_stage,
                    agent_spec=agent_spec,
                    repo_id=repo_id,
                )
            except (RuntimeError, ValueError) as exc:
                return await _fail(f"Builder execution/extraction failed: {exc}")

            if self._state_store is not None:
                await self._state_store.record_worker_run(
                    ticket_id=ticket_id,
                    stage="build",
                    provider=resolved_provider,
                    model=eff_model,
                    harness=harness_name,
                    exit_code=output.exit_code,
                    agent_profile_id=agent_spec.agent_profile_id if agent_spec is not None else None,
                    agent_version=agent_spec.agent_version if agent_spec is not None else None,
                    mcp_snapshot=mcp_snapshot,
                )
            if output.timed_out or output.exit_code != 0:
                return await _fail(f"Builder failed (exit={output.exit_code}).")
            if not output.patch_text.strip() and not output.file_changes:
                return await _fail("Builder produced empty patch and zero file changes.")

            try:
                _check_unique_file_changes(output.file_changes)
            except ValueError as exc:
                return await _fail(str(exc))

            violations = self._check_protected(output.patch_text, output.file_changes)
            symlink_paths = extract_patch_symlink_paths(output.patch_text)
            if violations or symlink_paths:
                all_bad = list(dict.fromkeys([*violations, *symlink_paths]))
                return await _fail(f"Protected path or symlink violations: {', '.join(all_bad)}")

            # Planned mode: reject duplicates/deletions and re-hash emitted SpecDelta.
            if is_planned and spec_id is not None:
                try:
                    emitted_delta = _extract_unique_delta_change(output.file_changes, spec_id)
                except ValueError as exc:
                    return await _fail(str(exc))
                if emitted_delta is not None:
                    if resolved_delta_path is not None and emitted_delta.path != resolved_delta_path:
                        return await _fail(
                            f"Emitted SpecDelta '{emitted_delta.path}' does not match '{resolved_delta_path}'."
                        )
                    try:
                        post_check = evaluate_spec_approval(
                            emitted_delta.content,
                            expected_contract_hash,
                            sections=self._hash_sections,
                        )
                    except SpecApprovalError as exc:
                        return await _fail(f"Invalid SpecDelta in builder output: {exc}")
                    if not post_check.approved:
                        return await _fail(post_check.reason)
                elif seeded_builder_repo is None:
                    return await _fail(f"Missing SpecDelta '{resolved_delta_path}' in builder output.")
                else:
                    touched_patch_paths = extract_patch_paths(output.patch_text)
                    if any(_delta_path_matches_spec_id(p, spec_id) for p in touched_patch_paths):
                        return await _fail(
                            f"Patch modified SpecDelta '{resolved_delta_path}' without emitting verifiable content."
                        )

            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "verifying")

            # Verify against an isolated patched clone when repo_path is a git repository.
            temp_clone: Path | None = None
            verify_root = stage_repo
            effective_changes = output.file_changes
            if (stage_repo / ".git").exists() and (output.patch_text.strip() or output.file_changes):
                try:
                    if output.patch_text.strip():
                        temp_clone = await asyncio.to_thread(
                            _apply_patch_to_temp_clone, stage_repo, stage_base_ref, output.patch_text
                        )
                    else:
                        temp_clone = await asyncio.to_thread(_clone_repo_at_ref, stage_repo, stage_base_ref)
                        await asyncio.to_thread(_write_file_changes_to_clone, temp_clone, output.file_changes)
                    verify_root = temp_clone
                    if not effective_changes:
                        effective_changes = await asyncio.to_thread(_extract_file_changes_from_clone, temp_clone)
                except (RuntimeError, ValueError) as exc:
                    if temp_clone is not None:
                        await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)
                    return await _fail(f"Failed to prepare verification workspace: {exc}")

            if not effective_changes:
                if temp_clone is not None:
                    await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)
                return await _fail("Builder produced zero file changes.")

            try:
                ok, detail = await asyncio.to_thread(
                    lambda: self._eidos_verifier.verify_workspace(
                        repo_path=verify_root,
                        base_ref=stage_base_ref,
                        delta_id=spec_id if is_planned else None,
                        uncommitted=temp_clone is not None,
                    )
                )
                if not ok:
                    return await _fail(detail)

                if self._holdout is not None:
                    holdout_cfg = self._holdout
                    holdout_res: HoldoutSuiteResult = await asyncio.to_thread(
                        lambda: run_holdout_suite(
                            holdout_cfg.command,
                            suite_dir=holdout_cfg.suite_dir,
                            workspace_dir=verify_root,
                            timeout_seconds=holdout_cfg.timeout_seconds,
                            docker_config=holdout_cfg.docker_config,
                            allow_unsafe_host_exec=holdout_cfg.allow_unsafe_host_exec,
                        )
                    )
                    if not holdout_res.passed:
                        return await _fail(f"Holdout verification failed: {holdout_res.summary}")
            finally:
                if temp_clone is not None:
                    await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)

            artifact_digest = compute_artifact_digest(
                patch_text=output.patch_text,
                file_changes=effective_changes,
                repo_id=repo_id,
                ticket_id=ticket_id,
                pr_number=pr_number,
                branch=branch,
                base_head_sha=base_head_sha,
                spec_id=spec_id,
                delta_path=resolved_delta_path,
                spec_verified=is_planned,
            )
            await self._artifact_store.asave(
                StagedPatchArtifact(
                    patch_sha256=artifact_digest,
                    patch_text=output.patch_text,
                    file_changes=effective_changes,
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    pr_number=pr_number,
                    branch=branch,
                    base_head_sha=base_head_sha,
                    spec_id=spec_id,
                    delta_path=resolved_delta_path,
                    spec_verified=is_planned,
                )
            )
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "reviewing")
                await self._state_store.append_audit_event(
                    ticket_id=ticket_id,
                    actor="worker:builder",
                    event_type="build_verified",
                    payload={"patch_sha256": artifact_digest, "file_count": len(effective_changes)},
                )
            return BuildVerifyOutcome(ok=True, patch_sha256=artifact_digest)
        finally:
            if seeded_builder_repo is not None:
                await asyncio.to_thread(shutil.rmtree, seeded_builder_repo.parent, True)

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
        self._assert_repo_id(repo_id)
        artifact = await self._artifact_store.aload(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.spec_id != spec_id
            or artifact.pr_number != pr_number
        ):
            raise RuntimeError("Staged patch artifact metadata does not match review target.")
        if agent_spec is not None:
            resolved_provider = agent_spec.provider_name
            api_key_env = agent_spec.provider_api_key_env
            model = agent_spec.model
        else:
            resolved_provider, api_key_env = self._provider_api_key_env(provider or self._reviewer_provider)
            model = self._resolve_reviewer_model()

        async with self._repo_context(repo_id) as (active_repo, active_broker, _owner, _name, active_base_ref):
            review_repo: Path | None = None
            stage_repo = active_repo
            stage_base_ref = active_base_ref
            if (active_repo / ".git").exists() and (artifact.file_changes or artifact.patch_text.strip()):
                seed_files: list[FileChange] = []
                if (
                    artifact.spec_verified
                    and artifact.delta_path
                    and artifact.base_head_sha
                    and _HEX_SHA_RE.fullmatch(artifact.base_head_sha.strip())
                ):
                    delta_md = await active_broker.get_file_contents(
                        artifact.base_head_sha.strip(), artifact.delta_path
                    )
                    seed_files.append(FileChange(path=artifact.delta_path, content=delta_md, action="create"))
                review_repo = await asyncio.to_thread(
                    _create_seeded_temp_repo,
                    active_repo,
                    active_base_ref,
                    seed_files=tuple(seed_files),
                    apply_changes=artifact.file_changes,
                    patch_text="" if artifact.file_changes else artifact.patch_text,
                    prefix="eidos-factory-review-",
                )
                stage_repo = review_repo
                stage_base_ref = "HEAD"

            changed_paths = ", ".join(change.path for change in artifact.file_changes) or "(none)"
            diff_excerpt = artifact.patch_text.strip()[:_MAX_PROMPT_DIFF_CHARS]
            prompt = (
                f"Review patch {artifact.patch_sha256} for ticket #{ticket_id} "
                f"(repo_id={repo_id}, spec_id={spec_id}, pr={pr_number}).\n"
                f"Changed files: {changed_paths}\n"
                f"Patch summary:\n{diff_excerpt}\n"
                'Return strictly JSON: {"approved": bool, "reason": str}.'
            )
            try:
                output, harness_name, mcp_snapshot = await self._run_stage_with_lease(
                    ticket_id=ticket_id,
                    role="reviewer",
                    prompt=self._compose_agent_prompt("reviewer", prompt, agent_spec),
                    repo_path=stage_repo,
                    base_ref=stage_base_ref,
                    provider=resolved_provider,
                    model=model,
                    api_key_env=api_key_env,
                    read_only=True,
                    timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                    max_turns=self._config.x_eidos.runners.max_turns_per_stage,
                    agent_spec=agent_spec,
                    repo_id=repo_id,
                )
            finally:
                if review_repo is not None:
                    await asyncio.to_thread(shutil.rmtree, review_repo.parent, True)

        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="review",
                provider=resolved_provider,
                model=model,
                harness=harness_name,
                exit_code=output.exit_code,
                patch_sha256=artifact.patch_sha256,
                agent_profile_id=agent_spec.agent_profile_id if agent_spec is not None else None,
                agent_version=agent_spec.agent_version if agent_spec is not None else None,
                mcp_snapshot=mcp_snapshot,
            )
        if output.timed_out or output.exit_code != 0:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            return ReviewOutcome(approved=False, reason=f"Reviewer failed (exit={output.exit_code}).")
        verdict = _parse_review_verdict(output.stdout)
        await self._artifact_store.asave_review(
            artifact.patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=spec_id,
            pr_number=pr_number,
            approved=verdict.approved,
            reason=verdict.reason,
        )
        if self._state_store is not None:
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:reviewer",
                event_type="review_completed",
                payload={"patch_sha256": artifact.patch_sha256, "approved": verdict.approved, "reason": verdict.reason},
            )
            if not verdict.approved:
                await self._state_store.update_ticket_state(ticket_id, "failed")
        return verdict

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
        self._assert_repo_id(repo_id)
        artifact = await self._artifact_store.aload(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.pr_number != pr_number
            or artifact.branch != branch
            or artifact.base_head_sha != base_head_sha
        ):
            raise RuntimeError("Staged patch artifact does not match publish target metadata.")
        if not await self._artifact_store.aload_review(
            patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=artifact.spec_id,
            pr_number=pr_number,
        ):
            raise RuntimeError("Refusing to publish patch without passing independent review verdict.")

        pr_title = title.strip() or f"feat: implement ticket #{ticket_id}"
        async with self._repo_context(repo_id) as (
            _active_repo,
            active_broker,
            active_owner,
            active_name,
            _active_base_ref,
        ):
            if pr_number is None:
                pr_ref = await active_broker.open_draft_pr(
                    DraftSpecPRRequest(
                        branch=branch,
                        base_branch=self._target_base_branch(repo_id),
                        title=title.strip() or f"fix: ticket #{ticket_id}",
                        body=f"Direct Mode verified patch `{artifact.patch_sha256[:12]}` (repo_id={repo_id}).",
                        commit_message=f"feat: implement ticket #{ticket_id}",
                        files=list(artifact.file_changes),
                        draft=False,
                    )
                )
                if self._state_store is not None:
                    await self._state_store.record_draft_pr(
                        ticket_id,
                        pr_number=pr_ref.number,
                        branch_name=pr_ref.branch,
                        draft_head_sha=pr_ref.head_sha,
                        state="awaiting_merge",
                    )
                    await self._state_store.append_audit_event(
                        ticket_id=ticket_id,
                        actor="worker:publisher",
                        event_type="pr_published",
                        payload={"pr_number": pr_ref.number, "head_sha": pr_ref.head_sha, "mode": "direct"},
                    )
                return PublishOutcome(pr_number=pr_ref.number, head_sha=pr_ref.head_sha)

            if not artifact.spec_verified:
                raise RuntimeError("Refusing to push to existing Draft PR without verified Option 1 SpecDelta hash.")

            pr_ref = PullRequestRef(
                forge=active_broker.forge,
                owner=active_owner,
                repo=active_name,
                number=pr_number,
                branch=branch,
                head_sha=base_head_sha,
                url=f"pr://{pr_number}",
                draft=True,
            )
            pushed = await active_broker.push_and_mark_ready(
                CodePushRequest(
                    pr=pr_ref,
                    expected_head_sha=base_head_sha,
                    title=pr_title,
                    commit_message=f"feat: implement ticket #{ticket_id} ({artifact.patch_sha256[:12]})",
                    files=list(artifact.file_changes),
                    mark_ready=True,
                )
            )
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "awaiting_merge")
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:publisher",
                event_type="pr_published",
                payload={"pr_number": pushed.number, "head_sha": pushed.head_sha, "mode": "planned"},
            )
        return PublishOutcome(pr_number=pushed.number, head_sha=pushed.head_sha)

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        self._assert_repo_id(repo_id)
        async with self._repo_context(repo_id) as (_active_repo, active_broker, _owner, _name, _active_base_ref):
            if is_planned:
                await active_broker.set_commit_status(
                    CommitStatusReport(
                        sha=head_sha,
                        context=self._status_context,
                        state="success",
                        description="Approved SpecDelta hash verified",
                    )
                )
            await active_broker.set_commit_status(
                CommitStatusReport(
                    sha=head_sha,
                    context="eidos/review",
                    state="success",
                    description="Independent review passed",
                )
            )
        if self._state_store is not None:
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:publisher",
                event_type="commit_statuses_published",
                payload={"pr_number": pr_number, "head_sha": head_sha, "is_planned": is_planned},
            )

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        self._assert_repo_id(repo_id)
        async with self._repo_context(repo_id) as (active_repo, active_broker, _owner, _name, active_base_ref):
            if not (active_repo / ".git").exists():
                return await asyncio.to_thread(
                    lambda: self._eidos_verifier.archive_deltas(repo_path=active_repo, keep_recent=keep_recent)
                )
            clone_dir = await asyncio.to_thread(
                _clone_repo_at_ref, active_repo, active_base_ref, prefix="eidos-factory-archive-"
            )
            try:
                archive_res = await asyncio.to_thread(
                    lambda: self._eidos_verifier.archive_deltas(repo_path=clone_dir, keep_recent=keep_recent)
                )
                if archive_res.archived_count == 0:
                    return archive_res
                changes = await asyncio.to_thread(_extract_file_changes_from_clone, clone_dir)
                if not changes:
                    return archive_res
                branch = f"factory/archive-deltas-{uuid.uuid4().hex[:8]}"
                pr_ref = await active_broker.open_draft_pr(
                    DraftSpecPRRequest(
                        branch=branch,
                        base_branch=self._target_base_branch(repo_id),
                        title=f"chore(eidos): archive {archive_res.archived_count} terminal SpecDeltas",
                        body=(
                            f"Automated `eidos delta archive --keep-recent {keep_recent}` maintenance for `{repo_slug}` "
                            f"({archive_res.archived_count} deltas archived)."
                        ),
                        commit_message=f"chore(eidos): archive {archive_res.archived_count} terminal SpecDeltas",
                        files=list(changes),
                        draft=False,
                    )
                )
                return DeltaArchiveResult(archived_count=archive_res.archived_count, pr_number=pr_ref.number)
            finally:
                await asyncio.to_thread(shutil.rmtree, clone_dir.parent, True)


__all__ = [
    "_HEX64_RE",
    "CliEidosVerifier",
    "EidosVerifierProtocol",
    "FactoryStageExecutor",
    "FilesystemPatchArtifactStore",
    "HoldoutConfig",
    "HttpIndexBlastRadiusClient",
    "IndexBlastRadiusProtocol",
    "KubernetesStageSandboxRunner",
    "LocalDockerSandboxRunner",
    "PatchArtifactStore",
    "PatchArtifactStoreProtocol",
    "PostgresPatchArtifactStore",
    "SandboxRunnerProtocol",
    "StageRunOutput",
    "StagedPatchArtifact",
    "_apply_patch_to_temp_clone",
    "_clone_repo_at_ref",
    "_create_seeded_temp_repo",
    "_extract_file_changes_from_clone",
    "_git_local_commit",
    "_minimal_env",
    "_parse_review_verdict",
    "_write_file_changes_to_clone",
    "compute_artifact_digest",
    "verify_and_fetch_pinned_spec_approval",
    "verify_pinned_spec_approval",
]
