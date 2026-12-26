"""Concrete Git wave-merge driver and end-to-end wave selection + bisection execution."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from factory_core.db.repository import FactoryStateStore, LockRequest
from factory_core.forge_broker import ForgeBroker, ForgeBrokerError, MergeMethod, PullRequestRef
from factory_core.metrics.ramp import WaveCircuitBreaker
from factory_core.runner.docker_runner import _SAFE_GIT_CONFIG_FLAGS, _minimal_git_env
from factory_core.scheduler.locks import LockManager, WaveCandidate
from factory_core.scheduler.waves import WaveBisectCoordinator, WaveMergeDriver, WaveMergeError
from worker.services.sandboxes import (
    _SAFE_REF_RE,
    CliEidosVerifier,
    EidosVerifierProtocol,
    _clone_repo_at_ref,
)
from worker.workflows.wave_merge import WaveCandidateSelection, WaveMergeOutcome, WaveMergeState

_DEFAULT_WAVE_BREAKER_MIN_EVENTS = 5
_DEFAULT_WAVE_BREAKER_WINDOW = 20


def _validate_safe_git_ref(ref: str) -> bool:
    """Return True iff ref is a safe Git branch/ref name without leading '-' or '..'."""
    return bool(ref) and bool(_SAFE_REF_RE.fullmatch(ref)) and ".." not in ref


def _strip_remote_prefix(base_ref: str) -> str:
    """Strip leading origin/ or refs/heads/ prefix to derive a remote branch name."""
    cleaned = base_ref.strip()
    for prefix in ("refs/remotes/origin/", "origin/", "refs/heads/"):
        if cleaned.startswith(prefix):
            return cleaned[len(prefix) :]
    return cleaned


class GitWaveMergeDriver:
    """Concrete WaveMergeDriver merging ticket branches in an isolated clone, verifying, and landing."""

    def __init__(
        self,
        *,
        repo_path: str | Path,
        base_ref: str = "origin/main",
        state_store: FactoryStateStore | None = None,
        eidos_verifier: EidosVerifierProtocol | None = None,
        ci_verifier: Callable[[Path], bool] | None = None,
        fast_forward_target: Callable[[Path, str, Sequence[int]], bool] | None = None,
        forge_broker: ForgeBroker | None = None,
        repo_owner: str | None = None,
        repo_name: str | None = None,
        merge_method: MergeMethod = "squash",
        fetch_remote: bool = False,
        git_token_env: str | None = None,
        branch_resolver: Callable[[int], str | None] | None = None,
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        if fast_forward_target is None and forge_broker is None:
            raise ValueError(
                "GitWaveMergeDriver requires either fast_forward_target or forge_broker "
                "to land verified wave commits safely."
            )
        if forge_broker is not None:
            if not (repo_owner or "").strip() or not (repo_name or "").strip():
                raise ValueError("repo_owner and repo_name are required when forge_broker is configured.")
            if state_store is None:
                raise ValueError("state_store is required when forge_broker is configured.")
        self._repo_path = Path(repo_path)
        self._base_ref = base_ref
        self._state_store = state_store
        self._eidos_verifier = eidos_verifier or CliEidosVerifier(strict_drift=True, fail_on_warnings=False)
        self._ci_verifier = ci_verifier
        self._fast_forward_target = fast_forward_target
        self._forge_broker = forge_broker
        self._repo_owner = (repo_owner or "").strip()
        self._repo_name = (repo_name or "").strip()
        self._merge_method: MergeMethod = merge_method
        self._fetch_remote = fetch_remote
        self._git_token_env = git_token_env
        self._branch_resolver = branch_resolver
        self._host_env = host_env

    async def _resolve_branch(self, ticket_id: int) -> str | None:
        if self._branch_resolver is not None:
            branch = self._branch_resolver(ticket_id)
            if branch:
                return branch
        if self._state_store is not None:
            ticket = await self._state_store.fetch_ticket(ticket_id)
            if ticket is not None and ticket.branch_name:
                return ticket.branch_name
        return None

    def _remote_origin_url(self, git_env: dict[str, str]) -> str | None:
        res = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(self._repo_path.resolve()),
                "remote",
                "get-url",
                "origin",
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=15,
            check=False,
        )
        if res.returncode != 0:
            return None
        url = res.stdout.strip()
        return url or None

    def _build_remote_fetch_env(self, base_env: dict[str, str], remote_url: str) -> dict[str, str]:
        env = dict(base_env)
        if not self._git_token_env or not remote_url.startswith("https://"):
            return env
        src_env = os.environ if self._host_env is None else self._host_env
        token = src_env.get(self._git_token_env, "").strip()
        if not token or "\r" in token or "\n" in token or "\x00" in token:
            return env
        username = (
            "oauth2" if (self._forge_broker is not None and self._forge_broker.forge == "gitlab") else "x-access-token"
        )
        encoded = base64.b64encode(f"{username}:{token}".encode()).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraheader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {encoded}"
        return env

    def _merge_and_verify_sync(
        self,
        wave_branch: str,
        ticket_ids: Sequence[int],
        branches: Sequence[str],
    ) -> tuple[bool, dict[int, str]]:
        if not _validate_safe_git_ref(wave_branch):
            return False, {}
        clone_dir = _clone_repo_at_ref(self._repo_path, self._base_ref, prefix="eidos-factory-wave-")
        git_env = _minimal_git_env()
        resolved_shas: dict[int, str] = {}
        try:
            remote_url = self._remote_origin_url(git_env) if self._fetch_remote else None
            fetch_env = self._build_remote_fetch_env(git_env, remote_url) if remote_url else git_env
            remote_fetch_flags = (
                (*_SAFE_GIT_CONFIG_FLAGS, "-c", "protocol.file.allow=never", "-c", "http.followRedirects=false")
                if remote_url and remote_url.startswith(("https://", "http://"))
                else _SAFE_GIT_CONFIG_FLAGS
            )

            # Refresh base branch from upstream remote so baseline and partial sub-batches test on latest main.
            if remote_url:
                base_branch = _strip_remote_prefix(self._base_ref)
                if not _validate_safe_git_ref(base_branch):
                    return False, {}
                refresh = subprocess.run(
                    [
                        "git",
                        *remote_fetch_flags,
                        "-C",
                        str(clone_dir),
                        "fetch",
                        "--no-tags",
                        "--quiet",
                        remote_url,
                        f"refs/heads/{base_branch}",
                    ],
                    env=fetch_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=60,
                    check=False,
                )
                if refresh.returncode != 0:
                    return False, {}
                checkout = subprocess.run(
                    [
                        "git",
                        *_SAFE_GIT_CONFIG_FLAGS,
                        "-C",
                        str(clone_dir),
                        "checkout",
                        "-q",
                        "-B",
                        wave_branch,
                        "FETCH_HEAD",
                    ],
                    env=git_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=60,
                    check=False,
                )
            else:
                checkout = subprocess.run(
                    ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "checkout", "-q", "-B", wave_branch],
                    env=git_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=60,
                    check=False,
                )
            if checkout.returncode != 0:
                return False, {}

            mark_base = subprocess.run(
                [
                    "git",
                    *_SAFE_GIT_CONFIG_FLAGS,
                    "-C",
                    str(clone_dir),
                    "update-ref",
                    "refs/eidos-factory/wave-base",
                    "HEAD",
                ],
                env=git_env,
                capture_output=True,
                text=True,
                shell=False,
                timeout=30,
                check=False,
            )
            if mark_base.returncode != 0:
                return False, {}

            for tid, branch in zip(ticket_ids, branches, strict=True):
                if not _validate_safe_git_ref(branch):
                    return False, {}
                fetched = False
                if remote_url:
                    remote_fetch = subprocess.run(
                        [
                            "git",
                            *remote_fetch_flags,
                            "-C",
                            str(clone_dir),
                            "fetch",
                            "--no-tags",
                            "--quiet",
                            remote_url,
                            f"refs/heads/{branch}",
                        ],
                        env=fetch_env,
                        capture_output=True,
                        text=True,
                        shell=False,
                        timeout=60,
                        check=False,
                    )
                    if remote_fetch.returncode == 0:
                        fetched = True
                if not fetched:
                    rev = subprocess.run(
                        [
                            "git",
                            *_SAFE_GIT_CONFIG_FLAGS,
                            "-C",
                            str(self._repo_path.resolve()),
                            "rev-parse",
                            "--verify",
                            "--end-of-options",
                            f"{branch}^{{commit}}",
                        ],
                        env=git_env,
                        capture_output=True,
                        text=True,
                        shell=False,
                        timeout=30,
                        check=False,
                    )
                    if rev.returncode != 0:
                        rev = subprocess.run(
                            [
                                "git",
                                *_SAFE_GIT_CONFIG_FLAGS,
                                "-C",
                                str(self._repo_path.resolve()),
                                "rev-parse",
                                "--verify",
                                "--end-of-options",
                                f"origin/{branch}^{{commit}}",
                            ],
                            env=git_env,
                            capture_output=True,
                            text=True,
                            shell=False,
                            timeout=30,
                            check=False,
                        )
                    if rev.returncode != 0:
                        return False, {}
                    commit_sha = rev.stdout.strip()
                    fetch = subprocess.run(
                        [
                            "git",
                            *_SAFE_GIT_CONFIG_FLAGS,
                            "-C",
                            str(clone_dir),
                            "fetch",
                            "--quiet",
                            str(self._repo_path.resolve()),
                            commit_sha,
                        ],
                        env=git_env,
                        capture_output=True,
                        text=True,
                        shell=False,
                        timeout=60,
                        check=False,
                    )
                    if fetch.returncode != 0:
                        return False, {}

                head_rev = subprocess.run(
                    [
                        "git",
                        *_SAFE_GIT_CONFIG_FLAGS,
                        "-C",
                        str(clone_dir),
                        "rev-parse",
                        "--verify",
                        "FETCH_HEAD^{commit}",
                    ],
                    env=git_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=30,
                    check=False,
                )
                if head_rev.returncode != 0:
                    return False, {}
                resolved_shas[tid] = head_rev.stdout.strip()

                merge = subprocess.run(
                    [
                        "git",
                        *_SAFE_GIT_CONFIG_FLAGS,
                        "-c",
                        "user.name=eidos-factory",
                        "-c",
                        "user.email=factory@eidos.local",
                        "-C",
                        str(clone_dir),
                        "merge",
                        "--no-ff",
                        "--no-gpg-sign",
                        "--quiet",
                        "-m",
                        f"wave({wave_branch}): merge {branch}",
                        "FETCH_HEAD",
                    ],
                    env=git_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=60,
                    check=False,
                )
                if merge.returncode != 0:
                    subprocess.run(
                        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "merge", "--abort"],
                        env=git_env,
                        capture_output=True,
                        text=True,
                        shell=False,
                        timeout=30,
                        check=False,
                    )
                    return False, {}

            if (clone_dir / "eidos").is_dir():
                ok, _detail = self._eidos_verifier.verify_workspace(
                    repo_path=clone_dir,
                    base_ref="refs/eidos-factory/wave-base",
                    uncommitted=False,
                )
                if not ok:
                    return False, {}

            if self._ci_verifier is not None and not self._ci_verifier(clone_dir):
                return False, {}

            if ticket_ids and self._fast_forward_target is not None:
                return bool(self._fast_forward_target(clone_dir, wave_branch, ticket_ids)), resolved_shas
            return True, resolved_shas
        finally:
            shutil.rmtree(clone_dir.parent, ignore_errors=True)

    async def _land_via_forge_broker(
        self,
        ticket_ids: Sequence[int],
        resolved_shas: dict[int, str],
    ) -> bool:
        assert self._forge_broker is not None
        assert self._state_store is not None
        pr_targets: list[tuple[int, int, PullRequestRef, str]] = []
        for tid in ticket_ids:
            ticket = await self._state_store.fetch_ticket(tid)
            sha = resolved_shas.get(tid, "")
            if ticket is None or ticket.pr_number is None or not ticket.branch_name or not sha:
                return False
            pr_ref = PullRequestRef(
                forge=self._forge_broker.forge,
                owner=self._repo_owner,
                repo=self._repo_name,
                number=ticket.pr_number,
                branch=ticket.branch_name,
                head_sha=sha,
                url=f"https://{self._forge_broker.forge}.local/{self._repo_owner}/{self._repo_name}/pull/{ticket.pr_number}",
                draft=False,
            )
            pr_targets.append((tid, ticket.repo_id, pr_ref, sha))

        landed: list[tuple[int, int]] = []
        for tid, repo_id, pr_ref, sha in pr_targets:
            try:
                await self._forge_broker.merge_pr(
                    pr_ref,
                    expected_sha=sha,
                    method=self._merge_method,
                    delete_branch=True,
                )
                # Persist merged state and release locks immediately so mid-landing or mid-bisection
                # cancellation can never revert an already-landed PR back to awaiting_merge.
                await self._state_store.update_ticket_state(tid, "merged")
                await self._state_store.release_locks(repo_id, tid)
                landed.append((tid, repo_id))
            except ForgeBrokerError as exc:
                if not landed:
                    return False
                raise RuntimeError(
                    f"Partial forge merge failure after landing {[t for t, _ in landed]}; ticket #{tid} failed: {exc}"
                ) from exc
        return True

    async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
        """Merge ticket_ids onto wave_branch in an isolated clone, verify Eidos/CI, and land if green."""
        branches: list[str] = []
        for tid in ticket_ids:
            resolved = await self._resolve_branch(tid)
            if not resolved:
                return False
            branches.append(resolved)
        ok, resolved_shas = await asyncio.to_thread(
            self._merge_and_verify_sync,
            wave_branch,
            tuple(ticket_ids),
            tuple(branches),
        )
        if not ok or not ticket_ids:
            return ok
        if self._fast_forward_target is not None:
            if self._state_store is not None:
                for tid in ticket_ids:
                    ticket = await self._state_store.fetch_ticket(tid)
                    if ticket is not None:
                        await self._state_store.update_ticket_state(tid, "merged")
                        await self._state_store.release_locks(ticket.repo_id, tid)
            return True
        if self._forge_broker is not None:
            return await self._land_via_forge_broker(ticket_ids, resolved_shas)
        raise RuntimeError("GitWaveMergeDriver has neither fast_forward_target nor forge_broker configured.")


async def select_disjoint_wave_tickets(
    store: FactoryStateStore,
    lock_manager: LockManager,
    *,
    repo_id: int,
    max_batch_size: int = 15,
) -> WaveCandidateSelection:
    """Select up to max_batch_size mutually disjoint awaiting_merge tickets using LockManager.select_ready_wave."""
    if not await store.is_dispatch_allowed():
        return WaveCandidateSelection(allowed=False, reason="Wave circuit breaker is open.")
    ready_tickets, _total = await store.list_tickets(
        repo_id=repo_id,
        state="awaiting_merge",
        limit=max(max_batch_size * 4, 200),
        offset=0,
    )
    if not ready_tickets:
        return WaveCandidateSelection(allowed=True, ticket_ids=())

    active_locks = await lock_manager.list_active(repo_id)
    ready_ids = {t.id for t in ready_tickets}
    locks_by_ticket: dict[int, list[LockRequest]] = {}
    external_held = []
    for lock in active_locks:
        if lock.ticket_id in ready_ids:
            locks_by_ticket.setdefault(lock.ticket_id, []).append(
                LockRequest(scope_kind=lock.scope_kind, scope_key=lock.scope_key, operation=lock.operation)
            )
        elif lock.lock_state == "held":
            external_held.append(lock)

    candidates = [
        WaveCandidate(
            ticket_id=ticket.id,
            priority=ticket.priority,
            created_order=idx,
            locks=tuple(locks_by_ticket.get(ticket.id, ())),
        )
        for idx, ticket in enumerate(ready_tickets)
    ]
    selected = lock_manager.select_ready_wave(
        candidates,
        max_batch_size=max_batch_size,
        held_locks=external_held,
    )
    return WaveCandidateSelection(
        allowed=True,
        ticket_ids=tuple(c.ticket_id for c in selected),
    )


async def _revert_merging_tickets(store: FactoryStateStore, ticket_ids: Sequence[int]) -> None:
    """Restore any tickets still in 'merging' back to 'awaiting_merge' on abort or cancellation."""
    for tid in ticket_ids:
        t_rec = await store.fetch_ticket(tid)
        if t_rec is not None and t_rec.state == "merging":
            await store.update_ticket_state(tid, "awaiting_merge")


async def run_wave_merge_batch(
    store: FactoryStateStore,
    driver: WaveMergeDriver,
    *,
    repo_id: int,
    repo_slug: str,
    wave_prefix: str,
    ticket_ids: Sequence[int],
    check_baseline: bool = True,
    max_wave_calls: int | None = None,
    breaker: WaveCircuitBreaker | None = None,
) -> WaveMergeOutcome:
    """Execute a disjoint wave batch via WaveBisectCoordinator and persist ticket, lock, wave, and breaker state."""
    if not ticket_ids:
        return WaveMergeOutcome(
            batch_id=None,
            selected_ticket_ids=(),
            merged_ticket_ids=(),
            culprit_ticket_ids=(),
            wave_calls=0,
            state="empty",
        )
    if not await store.is_dispatch_allowed():
        return WaveMergeOutcome(
            batch_id=None,
            selected_ticket_ids=tuple(ticket_ids),
            merged_ticket_ids=(),
            culprit_ticket_ids=(),
            wave_calls=0,
            state="breaker_open",
            error="Wave circuit breaker is open.",
        )

    # Claim only tickets currently in awaiting_merge belonging to repo_id (skipping foreign/cancelled tickets).
    claimed_list: list[int] = []
    seen_ids: set[int] = set()
    for raw_tid in ticket_ids:
        tid = int(raw_tid)
        if tid in seen_ids:
            continue
        seen_ids.add(tid)
        ticket = await store.fetch_ticket(tid)
        if ticket is not None and ticket.repo_id == repo_id and ticket.state == "awaiting_merge":
            await store.update_ticket_state(tid, "merging")
            claimed_list.append(tid)

    if not claimed_list:
        return WaveMergeOutcome(
            batch_id=None,
            selected_ticket_ids=(),
            merged_ticket_ids=(),
            culprit_ticket_ids=(),
            wave_calls=0,
            state="empty",
        )

    selected = tuple(claimed_list)
    batch_id = await store.record_wave_batch(
        repo_id=repo_id,
        wave_branch=f"{wave_prefix}-1",
        state="testing",
        ticket_ids=selected,
    )

    coordinator = WaveBisectCoordinator(driver)
    error_message = ""
    baseline_failed = False
    try:
        result = await coordinator.merge_wave(
            wave_prefix=wave_prefix,
            ticket_ids=selected,
            max_wave_calls=max_wave_calls,
            check_baseline=check_baseline,
        )
    except WaveMergeError as exc:
        result = exc.partial_result
        error_message = str(exc)
        baseline_failed = "baseline main branch ci is failing" in error_message.lower()
    except BaseException:
        # Clean up in-flight tickets and wave_batches row on cancellation or unexpected driver error,
        # ensuring any already-merged ticket also has its locks released if cancellation hit mid-release.
        for tid in selected:
            t_rec = await store.fetch_ticket(tid)
            if t_rec is not None and t_rec.state == "merged":
                await store.release_locks(repo_id, tid)
        await _revert_merging_tickets(store, selected)
        await store.update_wave_batch(batch_id, state="aborted", ticket_ids=selected, merged=False)
        raise

    # Include any ticket already persisted as merged (either by the driver prior to a partial forge error
    # or externally via forge webhook), and exclude merged tickets from culprit_ticket_ids so an externally
    # merged PR can never be overwritten back to blocked.
    merged_list = list(result.merged_ticket_ids)
    merged_set = set(merged_list)
    for tid in selected:
        if tid not in merged_set:
            t_check = await store.fetch_ticket(tid)
            if t_check is not None and t_check.state == "merged":
                merged_list.append(tid)
                merged_set.add(tid)
    merged_ticket_ids = tuple(merged_list)
    culprit_ticket_ids = tuple(tid for tid in result.culprit_ticket_ids if tid not in merged_set)
    culprit_set = set(culprit_ticket_ids)

    for tid in merged_ticket_ids:
        if await store.fetch_ticket(tid) is not None:
            await store.update_ticket_state(tid, "merged")
        await store.release_locks(repo_id, tid)
        await store.append_audit_event(
            ticket_id=tid,
            actor="worker:wave-merge",
            event_type="wave_ticket_merged",
            payload={"batch_id": batch_id, "repo_slug": repo_slug, "wave_prefix": wave_prefix},
        )

    for tid in culprit_ticket_ids:
        if await store.fetch_ticket(tid) is not None:
            await store.update_ticket_state(tid, "blocked")
            await store.update_ticket_flags(tid, missed_conflict=True)
        await store.release_locks(repo_id, tid)
        await store.append_audit_event(
            ticket_id=tid,
            actor="worker:wave-merge",
            event_type="wave_ticket_culprit",
            payload={"batch_id": batch_id, "repo_slug": repo_slug, "wave_prefix": wave_prefix},
        )

    unprocessed = [tid for tid in selected if tid not in merged_set and tid not in culprit_set]
    await _revert_merging_tickets(store, unprocessed)

    if error_message:
        batch_state = "aborted"
        outcome_state: WaveMergeState = "aborted"
    elif culprit_ticket_ids and merged_ticket_ids:
        # Terminal batch state: merged clean PRs and isolated culprits (blocked + missed_conflict=True)
        # so active_waves does not leak forever while waves UI still renders the bisection tree.
        batch_state = "merged"
        outcome_state = "partial"
    elif culprit_ticket_ids and not merged_ticket_ids:
        batch_state = "aborted"
        outcome_state = "aborted"
    else:
        batch_state = "merged"
        outcome_state = "merged"

    await store.update_wave_batch(
        batch_id,
        state=batch_state,
        ticket_ids=selected,
        merged=(batch_state == "merged"),
    )

    # Sync any caller-supplied in-memory breaker with an operator DB reset (covering both open and
    # cooldown-elapsed half_open states), and never shrink min_events below _DEFAULT_WAVE_BREAKER_MIN_EVENTS.
    pre_breaker = await store.get_circuit_breaker()
    if breaker is not None and not (pre_breaker.state == "closed" and breaker.state != "closed"):
        active_breaker = breaker
    else:
        active_breaker = WaveCircuitBreaker(
            window_size=max(len(selected), _DEFAULT_WAVE_BREAKER_WINDOW),
            min_events=_DEFAULT_WAVE_BREAKER_MIN_EVENTS,
        )

    for _ in merged_ticket_ids:
        active_breaker.record_outcome(True)
    for _ in culprit_ticket_ids:
        active_breaker.record_outcome(False)

    latest_breaker = await store.get_circuit_breaker()
    if latest_breaker.manual_override:
        # Preserve manual operator trip metadata verbatim.
        pass
    elif baseline_failed or active_breaker.state == "open":
        reason = (
            error_message
            if baseline_failed
            else f"Wave bisection failure rate ({active_breaker.failure_rate:.0%}) tripped circuit breaker."
        )
        await store.set_circuit_breaker(
            state="open",
            manual_override=False,
            failure_rate=1.0 if baseline_failed else active_breaker.failure_rate,
            reason=reason[:300],
            updated_by="worker:wave-merge",
        )
    elif latest_breaker.state == "open":
        # Never auto-close an already-open breaker from a worker wave; require explicit operator reset.
        pass
    else:
        await store.set_circuit_breaker(
            state="closed",
            manual_override=False,
            failure_rate=active_breaker.failure_rate,
            reason=latest_breaker.reason,
            updated_by="worker:wave-merge",
        )

    await store.append_audit_event(
        ticket_id=None,
        actor="worker:wave-merge",
        event_type="wave_merge_aborted" if error_message else "wave_merge_completed",
        payload={
            "batch_id": batch_id,
            "repo_id": repo_id,
            "repo_slug": repo_slug,
            "selected_ticket_ids": list(selected),
            "merged_ticket_ids": list(merged_ticket_ids),
            "culprit_ticket_ids": list(culprit_ticket_ids),
            "wave_calls": result.wave_calls,
            "state": outcome_state,
            "error": error_message,
        },
    )

    return WaveMergeOutcome(
        batch_id=batch_id,
        selected_ticket_ids=selected,
        merged_ticket_ids=merged_ticket_ids,
        culprit_ticket_ids=culprit_ticket_ids,
        wave_calls=result.wave_calls,
        state=outcome_state,
        error=error_message,
    )
