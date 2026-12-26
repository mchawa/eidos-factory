"""Tests for FactoryStageExecutor, PatchArtifactStore, CliEidosVerifier, LocalDockerSandboxRunner, and pinned-SHA re-hashing."""

from __future__ import annotations

import ast
import asyncio
import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_core.config import FactoryConfig
from factory_core.db import (
    InMemoryFactoryStateStore,
    ProviderConfigRecord,
    RepoRecord,
    build_factory_config_snapshot,
)
from factory_core.forge_broker import (
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    PullRequestRef,
)
from factory_core.gatekeeper import compute_delta_contract_hash
from factory_core.runner import DockerRunConfig
from worker import (
    CliEidosVerifier,
    FactoryStageExecutor,
    FilesystemPatchArtifactStore,
    HoldoutConfig,
    LocalDockerSandboxRunner,
    PatchArtifactStore,
    PostgresPatchArtifactStore,
    StagedPatchArtifact,
    StageRunOutput,
    compute_artifact_digest,
    verify_and_fetch_pinned_spec_approval,
    verify_pinned_spec_approval,
)
from worker.services.executor import _parse_review_verdict


def _default_test_config() -> FactoryConfig:
    return build_factory_config_snapshot(
        repos=[RepoRecord(id=1, slug="mchawa/eidos-factory", forge="github")],
        providers=[
            ProviderConfigRecord(name="anthropic", api_key_env="ANTHROPIC_API_KEY", max_concurrent_runs=40),
            ProviderConfigRecord(name="openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=60),
            ProviderConfigRecord(name="google", api_key_env="GEMINI_API_KEY", max_concurrent_runs=60),
        ],
    )


REPO_ROOT = Path(__file__).resolve().parents[3]
PINNED_SHA = "a1b2c3d4" * 5  # 40-char commit SHA
NEW_SHA = "deadbeef" * 5
VALID_DELTA = (
    "---\n"
    "type: delta/mutation\n"
    "id: DLT-2026-010\n"
    "status: in_review\n"
    "mutations:\n"
    "  - operation: modify\n"
    "    target: CMP-DEMO\n"
    "    expect:\n"
    "      body:\n"
    "        contains:\n"
    "          - 'demo'\n"
    "---\n"
    "# SpecDelta: Demo\n"
)
TAMPERED_DELTA = VALID_DELTA.replace("CMP-DEMO", "CMP-EVIL")
DELTA_PATH = "eidos/deltas/dlt-2026-010-demo.md"


class _FakeBroker:
    def __init__(self, remote_files: dict[tuple[str, str], str]) -> None:
        self._remote_files = remote_files
        self.statuses: list[CommitStatusReport] = []
        self.pushed_requests: list[Any] = []
        self.opened_prs: list[DraftSpecPRRequest] = []

    @property
    def forge(self) -> Any:
        return "github"

    async def get_file_contents(self, ref: str, path: str) -> str:
        return self._remote_files[(ref, path)]

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        self.opened_prs.append(request)
        return PullRequestRef(
            forge="github",
            owner="mchawa",
            repo="eidos-factory",
            number=12,
            branch=request.branch,
            head_sha=PINNED_SHA,
            url="https://github.com/mchawa/eidos-factory/pull/12",
            draft=request.draft,
        )

    async def push_and_mark_ready(self, request: Any) -> PullRequestRef:
        self.pushed_requests.append(request)
        return PullRequestRef(
            forge="github",
            owner="mchawa",
            repo="eidos-factory",
            number=request.pr.number,
            branch=request.pr.branch,
            head_sha=NEW_SHA,
            url=request.pr.url,
            draft=False,
        )

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        self.statuses.append(report)

    def verify_and_parse_approval(self, **kwargs: Any) -> Any:
        return None

    def verify_and_parse_pr_closed(self, **kwargs: Any) -> Any:
        return None

    def verify_and_parse_push(self, **kwargs: Any) -> Any:
        return None

    async def merge_pr(self, pr: Any, **kwargs: Any) -> str:
        return "mergedsha"


class _FakeSandboxRunner:
    def __init__(self, outputs: dict[str, StageRunOutput], *, on_call: Any = None) -> None:
        self._outputs = outputs
        self._on_call = on_call
        self.calls: list[tuple[str, bool, str]] = []
        self.call_details: list[dict[str, Any]] = []

    async def run_stage(self, *, role: str, read_only: bool, provider: str, **kwargs: Any) -> StageRunOutput:
        self.calls.append((role, read_only, provider))
        detail = {"role": role, "read_only": read_only, "provider": provider, **kwargs}
        self.call_details.append(detail)
        if self._on_call is not None:
            self._on_call(detail)
        return self._outputs[role]


class _FakeVerifier:
    def __init__(self, *, ok: bool = True, archived: int = 3, mutate_archive: bool = False) -> None:
        self.ok = ok
        self.archived = archived
        self.mutate_archive = mutate_archive
        self.seen_paths: list[Path] = []
        self.seen_uncommitted: list[bool] = []

    def verify_workspace(
        self,
        *,
        repo_path: Path,
        base_ref: str,
        delta_id: str | None = None,
        uncommitted: bool = False,
    ) -> tuple[bool, str]:
        self.seen_paths.append(repo_path)
        self.seen_uncommitted.append(uncommitted)
        return (self.ok, "ok" if self.ok else "drift failed")

    def archive_deltas(self, *, repo_path: Path, keep_recent: int) -> Any:
        from worker import DeltaArchiveResult

        if self.mutate_archive:
            arch = repo_path / "eidos" / "deltas" / "archive"
            arch.mkdir(parents=True, exist_ok=True)
            (arch / "dlt-2026-001.md").write_text("---\nid: DLT-2026-001\n---\n", encoding="utf-8")
        return DeltaArchiveResult(archived_count=self.archived)


class _FakeIndexService:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.queries: list[tuple[str, int]] = []

    async def aget_blast_radius(self, target: str, *, depth: int = 2) -> dict[str, Any]:
        self.queries.append((target, depth))
        return self._payload


def _init_git_repo(repo_dir: Path, initial_files: dict[str, str] | None = None) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo_dir)], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    for rel, content in (initial_files or {"base.py": "base = 1\n"}).items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "init"], check=True)


def _assert_no_llm_sdks(rel_paths: tuple[str, ...]) -> None:
    forbidden = {"openai", "anthropic", "google", "litellm", "langchain", "llama_index"}
    for rel in rel_paths:
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, rel
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, rel


def test_stage_executor_lifecycle_and_tamper_rejection(tmp_path: Path) -> None:
    """Verify INV-EXECUTOR-LIVE-SPEC-HASH: pinned-SHA re-hash, duplicate/delete guards, replay protection, and full-payload digest."""
    _assert_no_llm_sdks(
        (
            "apps/worker/src/worker/services/executor.py",
            "packages/factory-core/src/factory_core/gatekeeper/holdout.py",
            "packages/factory-core/src/factory_core/metrics/ramp.py",
        )
    )

    ddl = (
        REPO_ROOT / "packages/factory-core/src/factory_core/db/migrations/002_approval_index_and_metrics.sql"
    ).read_text(encoding="utf-8")
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_tickets_awaiting_approval_pr" in ddl
    assert "WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL" in ddl
    for col in ("gate_passed_at", "merged_at", "missed_conflict", "reverted"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in ddl

    cfg = _default_test_config()
    contract_hash = compute_delta_contract_hash(VALID_DELTA)
    patch_text = "diff --git a/src/demo.py b/src/demo.py\n+++ b/src/demo.py\n+x = 1\n"

    holdout_dir = tmp_path / "holdout"
    holdout_dir.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    broker = _FakeBroker({(PINNED_SHA, DELTA_PATH): VALID_DELTA})
    store = PatchArtifactStore(tmp_path / "artifacts")
    verifier = _FakeVerifier()
    builder_changes = (
        FileChange(path=DELTA_PATH, content=VALID_DELTA.replace("in_review", "applied")),
        FileChange(path="src/demo.py", content="x = 1\n"),
    )
    sandbox = _FakeSandboxRunner(
        {
            "researcher": StageRunOutput(exit_code=0, timed_out=False, patch_text=""),
            "planner": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text="",
                file_changes=(FileChange(path=DELTA_PATH, content=VALID_DELTA),),
            ),
            "builder": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text=patch_text,
                file_changes=builder_changes,
            ),
            # Goose CLI JSON envelope wrapping the verdict JSON
            "reviewer": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text="",
                stdout=json.dumps(
                    {
                        "messages": [
                            {
                                "role": "assistant",
                                "content": [{"type": "text", "text": '{"approved": true, "reason": "clean"}'}],
                            }
                        ]
                    }
                ),
            ),
        }
    )

    executor = FactoryStageExecutor(
        config=cfg,
        repo_path=workspace,
        broker=broker,
        sandbox_runner=sandbox,
        artifact_store=store,
        eidos_verifier=verifier,
        holdout=HoldoutConfig(
            command=(sys.executable, "-c", "pass"),
            suite_dir=holdout_dir,
            allow_unsafe_host_exec=True,
        ),
        reviewer_provider="openai",
        reviewer_model="gpt-5",
        expected_repo_id=1,
    )

    async def _run() -> None:
        # Mutable branch ref and short SHA are rejected by verify_pinned_spec_approval
        for bad_sha in ("main", "a1b2c3d4"):
            bad_ref = PullRequestRef(
                forge="github",
                owner="mchawa",
                repo="eidos-factory",
                number=12,
                branch="main",
                head_sha=bad_sha,
                url="u",
            )
            res_bad = await verify_pinned_spec_approval(
                broker, pr_ref=bad_ref, delta_path=DELTA_PATH, expected_contract_hash=contract_hash
            )
            assert res_bad.approved is False
            res_pair, delta_md = await verify_and_fetch_pinned_spec_approval(
                broker, pr_ref=bad_ref, delta_path=DELTA_PATH, expected_contract_hash=contract_hash
            )
            assert res_pair.approved is False and delta_md == ""

        # Worker bound to expected_repo_id rejects foreign repo_id
        with pytest.raises(ValueError, match="bound to repo_id=1"):
            await executor.run_exploration_spike(99, 1, "EXP-2026-001", "T", "", "anthropic", "claude-sonnet-4-6")

        # Stage 1 code smuggling rejected
        smuggle_runner = _FakeSandboxRunner(
            {
                "planner": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text="",
                    file_changes=(
                        FileChange(path=DELTA_PATH, content=VALID_DELTA),
                        FileChange(path="src/evil.py", content="boom\n"),
                    ),
                )
            }
        )
        smuggle_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=workspace,
            broker=broker,
            sandbox_runner=smuggle_runner,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        with pytest.raises(RuntimeError, match="single SpecDelta file"):
            await smuggle_exec.open_draft_spec_pr(
                1, 99, "DLT-2026-010", "Smuggle", "", "anthropic", "claude-sonnet-4-6"
            )

        # Planned lifecycle succeeds end-to-end with slugged delta path and Goose envelope verdict
        await executor.run_exploration_spike(
            1, 1, "EXP-2026-001", "Explore spike", "Check options", "anthropic", "claude-sonnet-4-6"
        )
        plan = await executor.open_draft_spec_pr(
            1, 10, "DLT-2026-010", "Demo", "Full ticket body", "anthropic", "claude-sonnet-4-6"
        )
        assert (
            plan.pr_number == 12
            and plan.contract_hash == contract_hash
            and plan.lock_scopes == ("CMP-DEMO",)
            and plan.delta_path == DELTA_PATH
        )

        build_ok = await executor.build_and_verify(
            1,
            10,
            "DLT-2026-010",
            12,
            plan.branch,
            plan.head_sha,
            contract_hash,
            "anthropic",
            "claude-sonnet-4-6",
            title="Demo",
            body="Full ticket body",
            delta_path=plan.delta_path,
        )
        assert build_ok.ok is True
        artifact_sha = build_ok.patch_sha256

        # Publishing before review fails closed
        with pytest.raises(RuntimeError, match="without passing independent review"):
            await executor.publish_and_mark_ready(1, 10, 12, plan.branch, plan.head_sha, artifact_sha)

        # Cross-ticket/repo/PR review fails closed
        with pytest.raises(RuntimeError, match="metadata does not match"):
            await executor.review_changes(1, 999, "DLT-2026-010", 12, artifact_sha)

        rev = await executor.review_changes(1, 10, "DLT-2026-010", 12, artifact_sha)
        assert rev.approved is True
        assert ("reviewer", True, "openai") in sandbox.calls

        # Cross-branch and cross-ticket publish replay fail closed
        for args in (
            (1, 10, 12, "factory/other", plan.head_sha, artifact_sha),
            (1, 999, 12, plan.branch, plan.head_sha, artifact_sha),
        ):
            with pytest.raises(RuntimeError, match="metadata"):
                await executor.publish_and_mark_ready(*args)

        pub = await executor.publish_and_mark_ready(1, 10, 12, plan.branch, plan.head_sha, artifact_sha, title="Demo")
        assert pub.pr_number == 12 and pub.head_sha == NEW_SHA
        assert broker.statuses == []
        await executor.publish_commit_statuses(1, 10, pub.pr_number, pub.head_sha, True)
        assert {s.context for s in broker.statuses} == {"eidos/spec-approved", "eidos/review"}

        # Partial Planned/Direct arguments fail closed
        partial = await executor.build_and_verify(
            1, 10, "DLT-2026-010", 12, plan.branch, plan.head_sha, "", "openai", "gpt-5"
        )
        assert partial.ok is False and "Partial" in partial.error

        # Mismatched delta_path fails closed
        bad_dp = await executor.build_and_verify(
            1,
            10,
            "DLT-2026-010",
            12,
            plan.branch,
            plan.head_sha,
            contract_hash,
            "anthropic",
            "claude-sonnet-4-6",
            delta_path="eidos/deltas/dlt-2026-999-evil.md",
        )
        assert bad_dp.ok is False and "does not match" in bad_dp.error

        # Direct mode skips Option 1 spec hash check, opens a ready (non-draft) PR, and emits review status
        direct_build = await executor.build_and_verify(
            1, 11, None, None, "factory/ticket-11", "", "", "openai", "gpt-5", title="Direct fix"
        )
        assert direct_build.ok is True
        await executor.review_changes(1, 11, None, None, direct_build.patch_sha256)
        direct_pub = await executor.publish_and_mark_ready(
            1, 11, None, "factory/ticket-11", "", direct_build.patch_sha256, title="Direct fix"
        )
        assert direct_pub.pr_number == 12
        assert broker.opened_prs[-1].draft is False

        # Cannot push an unverified Direct Mode artifact onto an existing PR number
        with pytest.raises(RuntimeError, match="metadata"):
            await executor.publish_and_mark_ready(1, 11, 12, "factory/ticket-11", "", direct_build.patch_sha256)

        # Duplicate delta_path and action="delete" bypasses rejected
        dup_runner = _FakeSandboxRunner(
            {
                "builder": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text=patch_text,
                    file_changes=(
                        FileChange(path=DELTA_PATH, content=VALID_DELTA),
                        FileChange(path=DELTA_PATH, content=TAMPERED_DELTA),
                    ),
                )
            }
        )
        dup_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=workspace,
            broker=broker,
            sandbox_runner=dup_runner,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        assert (
            await dup_exec.build_and_verify(
                1,
                10,
                "DLT-2026-010",
                12,
                plan.branch,
                PINNED_SHA,
                contract_hash,
                "anthropic",
                "claude-sonnet-4-6",
                delta_path=DELTA_PATH,
            )
        ).ok is False

        del_runner = _FakeSandboxRunner(
            {
                "builder": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text=patch_text,
                    file_changes=(FileChange(path=DELTA_PATH, content=VALID_DELTA, action="delete"),),
                )
            }
        )
        del_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=workspace,
            broker=broker,
            sandbox_runner=del_runner,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        del_res = await del_exec.build_and_verify(
            1,
            10,
            "DLT-2026-010",
            12,
            plan.branch,
            PINNED_SHA,
            contract_hash,
            "anthropic",
            "claude-sonnet-4-6",
            delta_path=DELTA_PATH,
        )
        assert del_res.ok is False and "deleted" in del_res.error.lower()

        # Remote Draft PR tamper rejected before builder runs
        tampered_broker = _FakeBroker({(PINNED_SHA, DELTA_PATH): TAMPERED_DELTA})
        tampered_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=workspace,
            broker=tampered_broker,
            sandbox_runner=sandbox,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        calls_before = len(sandbox.calls)
        pre_fail = await tampered_exec.build_and_verify(
            1,
            10,
            "DLT-2026-010",
            12,
            plan.branch,
            PINNED_SHA,
            contract_hash,
            "anthropic",
            "claude-sonnet-4-6",
            delta_path=DELTA_PATH,
        )
        assert pre_fail.ok is False and "mismatch" in pre_fail.error.lower()
        assert len(sandbox.calls) == calls_before

        # Unknown provider and missing explicit reviewer model fail closed
        with pytest.raises(ValueError, match="not configured"):
            executor._resolve_provider("ollama")
        with pytest.raises(ValueError, match="reviewer_provider"):
            FactoryStageExecutor(
                config=cfg,
                repo_path=workspace,
                broker=broker,
                sandbox_runner=sandbox,
                artifact_store=store,
                reviewer_provider="missing",
            )
        no_model_cfg = cfg.model_copy(
            update={"worker_defaults": cfg.worker_defaults.model_copy(update={"model": None})}
        )
        no_model_exec = FactoryStageExecutor(
            config=no_model_cfg,
            repo_path=workspace,
            broker=broker,
            sandbox_runner=sandbox,
            artifact_store=store,
            reviewer_provider="openai",
        )
        with pytest.raises(ValueError, match="Reviewer model must be explicitly configured"):
            no_model_exec._resolve_reviewer_model()

        # Protected-path patch rejected
        prot_builder = _FakeSandboxRunner(
            {
                "builder": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text="diff --git a/eidos/policies/x.md b/eidos/policies/x.md\n+++ b/eidos/policies/x.md\n",
                )
            }
        )
        prot_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=workspace,
            broker=broker,
            sandbox_runner=prot_builder,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        prot_res = await prot_exec.build_and_verify(1, 14, None, None, "factory/t14", "", "", "openai", "gpt-5")
        assert prot_res.ok is False and "Protected path" in prot_res.error

        # Delta archive delegates to verifier on non-git workspace
        assert (await executor.run_delta_archive(1, "mchawa/eidos-factory", 15)).archived_count == 3

        # Swapping file_changes in artifact JSON fails canonical digest check
        art_file = tmp_path / "artifacts" / f"{artifact_sha}.json"
        tampered_data = json.loads(art_file.read_text(encoding="utf-8"))
        tampered_data["file_changes"] = [{"path": "src/backdoor.py", "content": "evil", "action": "create"}]
        art_file.write_text(json.dumps(tampered_data), encoding="utf-8")
        with pytest.raises(ValueError, match="integrity check failed"):
            store.load(artifact_sha)

        # Empty patch_text with distinct metadata does NOT collide
        d1 = compute_artifact_digest(
            patch_text="",
            file_changes=(),
            repo_id=1,
            ticket_id=1,
            pr_number=None,
            branch="b1",
            base_head_sha="",
            spec_id=None,
            delta_path=None,
            spec_verified=False,
        )
        d2 = compute_artifact_digest(
            patch_text="",
            file_changes=(),
            repo_id=1,
            ticket_id=2,
            pr_number=None,
            branch="b2",
            base_head_sha="",
            spec_id=None,
            delta_path=None,
            spec_verified=False,
        )
        assert d1 != d2
        store.save(
            StagedPatchArtifact(
                patch_sha256=d1,
                patch_text="",
                file_changes=(),
                repo_id=1,
                ticket_id=1,
                pr_number=None,
                branch="b1",
                base_head_sha="",
            )
        )
        with pytest.raises(ValueError, match="64-character"):
            store.load("../secret")

        # LocalDockerSandboxRunner extracts FileChange entries from a real temp git repo + patch
        git_repo = tmp_path / "real_repo"
        _init_git_repo(git_repo, {"hello.py": "x = 1\n"})
        patch_file = tmp_path / "fake.patch"
        patch_file.write_text(
            "diff --git a/hello.py b/hello.py\n--- a/hello.py\n+++ b/hello.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
            encoding="utf-8",
        )
        log_file = tmp_path / "fake.log"
        log_file.write_text("ok", encoding="utf-8")

        class _FakeLocalRunner:
            def run(self, request: Any, *, cancel_event: Any = None) -> Any:
                from types import SimpleNamespace

                return SimpleNamespace(
                    exit_code=0,
                    timed_out=False,
                    patch_path=str(patch_file),
                    stdout_path=str(log_file),
                    stderr_path=str(log_file),
                )

        fake_runner: Any = _FakeLocalRunner()
        real_runner = LocalDockerSandboxRunner(
            docker_config=DockerRunConfig(base_ref="HEAD"),
            runner=fake_runner,
        )
        run_out = await real_runner.run_stage(
            role="builder",
            prompt="bump x",
            repo_path=git_repo,
            base_ref="HEAD",
            provider="openai",
            model="gpt-5",
            api_key_env="OPENAI_API_KEY",
            read_only=False,
            timeout_seconds=60,
            max_turns=5,
        )
        assert len(run_out.file_changes) == 1
        assert run_out.file_changes[0].path == "hello.py" and "x = 2" in run_out.file_changes[0].content

    asyncio.run(_run())

    # CliEidosVerifier executes with shell=False, blocks '/' in delta_id, strips secrets, and parses archive JSON
    fake_cli = tmp_path / "fake_eidos"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "assert 'GITHUB_TOKEN' not in os.environ\n"
        "if sys.argv[1:3] == ['delta', 'archive']:\n"
        "    print(json.dumps({'deltas': {'archived_count': 4}, 'explorations': {'archived_count': 1}}))\n"
        "else:\n"
        "    print(json.dumps({'ok': True}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IEXEC)
    cli_verifier = CliEidosVerifier(eidos_binary=str(fake_cli))
    ok, _ = cli_verifier.verify_workspace(repo_path=workspace, base_ref="origin/main", delta_id="DLT-2026-010")
    assert ok is True
    assert cli_verifier.archive_deltas(repo_path=workspace, keep_recent=15).archived_count == 4
    assert cli_verifier.verify_workspace(repo_path=workspace, base_ref="--bad")[0] is False
    assert cli_verifier.verify_workspace(repo_path=workspace, base_ref="origin/main", delta_id="a/b")[0] is False


def test_executor_blocker_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify per-run artifact dir isolation, git status -uall, uncommitted/warning drift flags, and strict metadata types."""
    store = PatchArtifactStore(tmp_path / "artifacts")
    digest = compute_artifact_digest(
        patch_text="diff",
        file_changes=(),
        repo_id=1,
        ticket_id=1,
        pr_number=1,
        branch="b",
        base_head_sha=PINNED_SHA,
        spec_id="DLT-2026-010",
        delta_path=DELTA_PATH,
        spec_verified=True,
    )
    store.save(
        StagedPatchArtifact(
            patch_sha256=digest,
            patch_text="diff",
            file_changes=(),
            repo_id=1,
            ticket_id=1,
            pr_number=1,
            branch="b",
            base_head_sha=PINNED_SHA,
            spec_id="DLT-2026-010",
            delta_path=DELTA_PATH,
            spec_verified=True,
        )
    )
    art_file = tmp_path / "artifacts" / f"{digest}.json"
    raw = json.loads(art_file.read_text(encoding="utf-8"))
    for field in ("repo_id", "ticket_id", "pr_number"):
        mutated = dict(raw)
        mutated[field] = True
        art_file.write_text(json.dumps(mutated), encoding="utf-8")
        with pytest.raises(ValueError, match="integer"):
            store.load(digest)
    art_file.write_text(json.dumps(raw), encoding="utf-8")

    review_file = tmp_path / "artifacts" / f"{digest}.review.json"
    review_file.write_text(
        json.dumps(
            {
                "patch_sha256": digest,
                "repo_id": True,
                "ticket_id": 1,
                "spec_id": "DLT-2026-010",
                "pr_number": 1,
                "approved": True,
                "reason": "spoof",
            }
        ),
        encoding="utf-8",
    )
    assert store.load_review(digest, repo_id=1, ticket_id=1, spec_id="DLT-2026-010", pr_number=1) is False

    draft_file = tmp_path / "artifacts" / "draft-1-1-dlt-2026-010.json"
    draft_file.write_text(json.dumps({"delta_path": "eidos/deltas/dlt-2026-999-wrong.md"}), encoding="utf-8")
    assert store.load_draft_delta_path(1, 1, "DLT-2026-010") is None

    git_repo = tmp_path / "repo"
    _init_git_repo(git_repo, {"base.py": "base = 1\n"})

    new_file_patch = (
        "diff --git a/newpkg/sub/mod.py b/newpkg/sub/mod.py\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        "+++ b/newpkg/sub/mod.py\n"
        "@@ -0,0 +1 @@\n"
        "+VALUE = 42\n"
    )
    shared_runs = tmp_path / "sandbox-runs"
    seen_run_dirs: list[Path] = []
    call_idx = {"n": 0}

    class _FakeDockerRunnerClass:
        def __init__(self, adapter: Any, *, config: DockerRunConfig) -> None:
            self._config = config

        def run(self, request: Any, *, cancel_event: Any = None) -> Any:
            from types import SimpleNamespace

            assert self._config.artifact_dir is not None
            run_dir = self._config.artifact_dir
            run_dir.mkdir(parents=True, exist_ok=True)
            seen_run_dirs.append(run_dir)
            call_idx["n"] += 1
            patch_p = run_dir / "patch.diff"
            stdout_p = run_dir / "stdout.log"
            stderr_p = run_dir / "stderr.log"
            patch_p.write_text(new_file_patch, encoding="utf-8")
            stdout_p.write_text(f"run-{call_idx['n']}", encoding="utf-8")
            stderr_p.write_text("", encoding="utf-8")
            return SimpleNamespace(
                exit_code=0,
                timed_out=False,
                patch_path=str(patch_p),
                stdout_path=str(stdout_p),
                stderr_path=str(stderr_p),
            )

    monkeypatch.setattr("worker.services.sandboxes.LocalDockerRunner", _FakeDockerRunnerClass)
    sandbox = LocalDockerSandboxRunner(docker_config=DockerRunConfig(base_ref="HEAD", artifact_dir=shared_runs))
    default_dir_sandbox = LocalDockerSandboxRunner(docker_config=DockerRunConfig(base_ref="HEAD", artifact_dir=None))

    async def _run() -> None:
        out1, out2 = await asyncio.gather(
            sandbox.run_stage(
                role="builder",
                prompt="p1",
                repo_path=git_repo,
                base_ref="HEAD",
                provider="openai",
                model="gpt-5",
                api_key_env="OPENAI_API_KEY",
                read_only=False,
                timeout_seconds=60,
                max_turns=2,
            ),
            sandbox.run_stage(
                role="builder",
                prompt="p2",
                repo_path=git_repo,
                base_ref="HEAD",
                provider="openai",
                model="gpt-5",
                api_key_env="OPENAI_API_KEY",
                read_only=False,
                timeout_seconds=60,
                max_turns=2,
            ),
        )
        assert len(seen_run_dirs) == 2 and seen_run_dirs[0] != seen_run_dirs[1]
        assert all(d.parent == shared_runs for d in seen_run_dirs)
        assert not any(d.exists() for d in seen_run_dirs)
        for out in (out1, out2):
            assert [c.path for c in out.file_changes] == ["newpkg/sub/mod.py"]
            assert out.file_changes[0].action == "create"
            assert "VALUE = 42" in out.file_changes[0].content

        # Also verifies temp artifact_dir cleanup when docker_config.artifact_dir is None
        await default_dir_sandbox.run_stage(
            role="builder",
            prompt="p3",
            repo_path=git_repo,
            base_ref="HEAD",
            provider="openai",
            model="gpt-5",
            api_key_env="OPENAI_API_KEY",
            read_only=False,
            timeout_seconds=60,
            max_turns=2,
        )
        assert len(seen_run_dirs) == 3 and not seen_run_dirs[2].exists()

        # FactoryStageExecutor.build_and_verify passes uncommitted=True when verifying a patched temp clone
        cfg = _default_test_config()
        verifier = _FakeVerifier()
        broker = _FakeBroker({})
        exec_sandbox = _FakeSandboxRunner(
            {"builder": StageRunOutput(exit_code=0, timed_out=False, patch_text=new_file_patch)}
        )
        executor = FactoryStageExecutor(
            config=cfg.model_copy(update={"x_eidos": cfg.x_eidos.model_copy(update={"base_ref": "HEAD"})}),
            repo_path=git_repo,
            broker=broker,
            sandbox_runner=exec_sandbox,
            artifact_store=store,
            eidos_verifier=verifier,
        )
        res = await executor.build_and_verify(1, 77, None, None, "factory/t77", "", "", "openai", "gpt-5")
        assert res.ok is True
        assert verifier.seen_uncommitted == [True]
        assert verifier.seen_paths[0] != git_repo

    asyncio.run(_run())

    # CliEidosVerifier emits --uncommitted/--base and respects strict_drift & fail_on_warnings
    argv_log = tmp_path / "argv.jsonl"
    fake_cli = tmp_path / "fake_eidos_argv"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"with open({str(argv_log)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print(json.dumps({'ok': True}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IEXEC)
    cli_verifier = CliEidosVerifier(eidos_binary=str(fake_cli), strict_drift=True, fail_on_warnings=True)
    assert cli_verifier.verify_workspace(repo_path=git_repo, base_ref="origin/main", uncommitted=True)[0] is True
    assert cli_verifier.verify_workspace(repo_path=git_repo, base_ref="origin/main", uncommitted=False)[0] is True
    recorded = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert ["drift", "--uncommitted", "--strict", "--fail-on-warnings", "--json"] in recorded
    assert ["drift", "--base", "origin/main", "--strict", "--fail-on-warnings", "--json"] in recorded


def test_postgres_patch_artifact_store_and_fs_prune(tmp_path: Path) -> None:
    """Verify PostgresPatchArtifactStore round-trips via state_store and FilesystemPatchArtifactStore perms/TTL."""
    import os

    assert FilesystemPatchArtifactStore is PatchArtifactStore
    fs_root = tmp_path / "fs-artifacts"
    fs_store = FilesystemPatchArtifactStore(fs_root)
    assert (fs_root.stat().st_mode & 0o777) == 0o700

    state_store = InMemoryFactoryStateStore()
    pg_store = PostgresPatchArtifactStore(state_store)
    changes = (FileChange(path="src/demo.py", content="x = 1\n", action="create"),)
    digest = compute_artifact_digest(
        patch_text="diff --git a/src/demo.py b/src/demo.py\n+x = 1\n",
        file_changes=changes,
        repo_id=1,
        ticket_id=10,
        pr_number=12,
        branch="factory/ticket-10",
        base_head_sha=PINNED_SHA,
        spec_id="DLT-2026-010",
        delta_path=DELTA_PATH,
        spec_verified=True,
    )
    artifact = StagedPatchArtifact(
        patch_sha256=digest,
        patch_text="diff --git a/src/demo.py b/src/demo.py\n+x = 1\n",
        file_changes=changes,
        repo_id=1,
        ticket_id=10,
        pr_number=12,
        branch="factory/ticket-10",
        base_head_sha=PINNED_SHA,
        spec_id="DLT-2026-010",
        delta_path=DELTA_PATH,
        spec_verified=True,
    )

    async def _run() -> None:
        # Shared DB artifact store save/idempotent save/load/review
        assert await pg_store.asave(artifact) == digest
        assert await pg_store.asave(artifact) == digest
        loaded = await pg_store.aload(digest)
        assert loaded == artifact

        assert (
            await pg_store.aload_review(digest, repo_id=1, ticket_id=10, spec_id="DLT-2026-010", pr_number=12) is False
        )
        await pg_store.asave_review(
            digest,
            repo_id=1,
            ticket_id=10,
            spec_id="DLT-2026-010",
            pr_number=12,
            approved=True,
            reason="clean",
        )
        assert (
            await pg_store.aload_review(digest, repo_id=1, ticket_id=10, spec_id="DLT-2026-010", pr_number=12) is True
        )
        assert (
            await pg_store.aload_review(digest, repo_id=1, ticket_id=99, spec_id="DLT-2026-010", pr_number=12) is False
        )

        # Reject invalid digest format and missing digest
        with pytest.raises(ValueError, match="64-character"):
            await pg_store.aload("bad")
        with pytest.raises(FileNotFoundError):
            await pg_store.aload("0" * 64)

        # Tampering with stored JSON payload fails canonical digest check on aload
        state_store._staged_artifacts[digest]["payload"]["patch_text"] = "tampered"
        with pytest.raises(ValueError, match="integrity check failed"):
            await pg_store.aload(digest)

        # Filesystem async API + 0o600 permissions + prune_expired
        assert await fs_store.asave(artifact) == digest
        assert await fs_store.aload(digest) == artifact
        art_file = fs_root / f"{digest}.json"
        assert (art_file.stat().st_mode & 0o777) == 0o600
        await fs_store.asave_review(
            digest,
            repo_id=1,
            ticket_id=10,
            spec_id="DLT-2026-010",
            pr_number=12,
            approved=True,
            reason="ok",
        )
        assert (
            await fs_store.aload_review(digest, repo_id=1, ticket_id=10, spec_id="DLT-2026-010", pr_number=12) is True
        )
        os.utime(art_file, (1, 1))
        assert fs_store.prune_expired(max_age_seconds=60) == 1
        assert not art_file.exists()
        assert (fs_root / f"{digest}.review.json").exists()

    asyncio.run(_run())


def test_seeded_builder_and_patched_reviewer_workspaces_and_db_lifecycle(tmp_path: Path) -> None:
    """Verify Stage 2 seeded SpecDelta workspace, Stage 3 patched reviewer workspace, DB updates, blast-radius locks, and isolated archive PR."""
    git_repo = tmp_path / "repo"
    _init_git_repo(
        git_repo,
        {
            "src/base.py": "BASE = 1\n",
        },
    )

    cfg = _default_test_config()
    cfg = cfg.model_copy(update={"x_eidos": cfg.x_eidos.model_copy(update={"base_ref": "HEAD"})})
    contract_hash = compute_delta_contract_hash(VALID_DELTA)
    patch_text = (
        "diff --git a/src/demo.py b/src/demo.py\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        "+++ b/src/demo.py\n"
        "@@ -0,0 +1 @@\n"
        "+VALUE = 99\n"
    )

    state_store = InMemoryFactoryStateStore()
    artifact_store = PostgresPatchArtifactStore(state_store)
    broker = _FakeBroker({(PINNED_SHA, DELTA_PATH): VALID_DELTA})
    # Match real `eidos index blast-radius --json` output shape (including depth==0 seed node)
    index_svc = _FakeIndexService(
        {
            "entity_id": "CMP-DEMO",
            "resolved_entities": ["CMP-DEMO"],
            "count": 2,
            "neighbors": [
                {"id": "CMP-DEMO", "depth": 0},
                {"id": "CMP-DOWNSTREAM", "depth": 1},
            ],
        }
    )
    verifier = _FakeVerifier(archived=2, mutate_archive=True)

    observations: dict[str, dict[str, Any]] = {}

    def _inspect_stage(detail: dict[str, Any]) -> None:
        role = detail["role"]
        repo_dir: Path = detail["repo_path"]
        observations[role] = {
            "repo_path": repo_dir,
            "base_ref": detail["base_ref"],
            "provider": detail["provider"],
            "api_key_env": detail["api_key_env"],
            "prompt": detail["prompt"],
            "has_delta": (repo_dir / DELTA_PATH).is_file(),
            "demo_content": (repo_dir / "src/demo.py").read_text(encoding="utf-8")
            if (repo_dir / "src/demo.py").is_file()
            else None,
        }

    sandbox = _FakeSandboxRunner(
        {
            "planner": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text="",
                file_changes=(FileChange(path=DELTA_PATH, content=VALID_DELTA),),
            ),
            "builder": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text=patch_text,
                file_changes=(FileChange(path="src/demo.py", content="VALUE = 99\n", action="create"),),
            ),
            "reviewer": StageRunOutput(
                exit_code=0,
                timed_out=False,
                patch_text="",
                stdout='```json\n{"approved": true, "reason": "verified patched workspace"}\n```',
            ),
        },
        on_call=_inspect_stage,
    )

    executor = FactoryStageExecutor(
        config=cfg,
        repo_path=git_repo,
        broker=broker,
        sandbox_runner=sandbox,
        artifact_store=artifact_store,
        eidos_verifier=verifier,
        reviewer_provider="openai",
        reviewer_model="gpt-5",
        state_store=state_store,
        expected_repo_id=1,
        index_service=index_svc,
    )

    async def _run() -> None:
        await state_store.register_repo("mchawa/eidos-factory", "github")
        await state_store.upsert_ticket(
            10,
            repo_id=1,
            title="Demo feature",
            body="Ticket body details",
            mode="planned",
        )
        await state_store.upsert_ticket(
            11,
            repo_id=1,
            title="Tamper fail",
            body="Details",
            mode="planned",
            state="awaiting_spec_approval",
        )

        # Early build_and_verify failure (pinned spec hash mismatch) transitions DB state to failed
        pre_fail = await executor.build_and_verify(
            1,
            11,
            "DLT-2026-010",
            12,
            "factory/ticket-11",
            PINNED_SHA,
            "0" * 64,
            "anthropic",
            "claude-sonnet-4-6",
            delta_path=DELTA_PATH,
        )
        assert pre_fail.ok is False
        assert state_store._tickets[11].state == "failed"

        # Stage 1 rejects mismatched frontmatter id or non-draft status
        bad_id_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=git_repo,
            broker=broker,
            sandbox_runner=_FakeSandboxRunner(
                {
                    "planner": StageRunOutput(
                        exit_code=0,
                        timed_out=False,
                        patch_text="",
                        file_changes=(
                            FileChange(path=DELTA_PATH, content=VALID_DELTA.replace("DLT-2026-010", "DLT-2026-999")),
                        ),
                    )
                }
            ),
            artifact_store=artifact_store,
            eidos_verifier=verifier,
        )
        with pytest.raises(RuntimeError, match="frontmatter id"):
            await bad_id_exec.open_draft_spec_pr(1, 10, "DLT-2026-010", "Demo", "", "anthropic", "claude-sonnet-4-6")

        bad_status_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=git_repo,
            broker=broker,
            sandbox_runner=_FakeSandboxRunner(
                {
                    "planner": StageRunOutput(
                        exit_code=0,
                        timed_out=False,
                        patch_text="",
                        file_changes=(
                            FileChange(path=DELTA_PATH, content=VALID_DELTA.replace("in_review", "applied")),
                        ),
                    )
                }
            ),
            artifact_store=artifact_store,
            eidos_verifier=verifier,
        )
        with pytest.raises(RuntimeError, match="status"):
            await bad_status_exec.open_draft_spec_pr(
                1, 10, "DLT-2026-010", "Demo", "", "anthropic", "claude-sonnet-4-6"
            )

        # Full Planned Mode lifecycle
        plan = await executor.open_draft_spec_pr(
            1, 10, "DLT-2026-010", "Demo feature", "Ticket body details", "anthropic", "claude-sonnet-4-6"
        )
        assert plan.lock_scopes == ("CMP-DEMO", "blast:CMP-DOWNSTREAM")
        assert index_svc.queries == [("CMP-DEMO", 1)]
        assert state_store._tickets[10].draft_head_sha == PINNED_SHA
        assert state_store._tickets[10].state == "awaiting_spec_approval"

        build_res = await executor.build_and_verify(
            1,
            10,
            "DLT-2026-010",
            plan.pr_number,
            plan.branch,
            plan.head_sha,
            contract_hash,
            "anthropic",
            "claude-sonnet-4-6",
            title="Demo feature",
            body="Ticket body details",
            file_paths=("src/demo.py",),
            delta_path=plan.delta_path,
        )
        assert build_res.ok is True
        # Stage 2 builder saw the approved SpecDelta seeded on disk at HEAD and in the prompt
        assert observations["builder"]["repo_path"] != git_repo
        assert observations["builder"]["base_ref"] == "HEAD"
        assert observations["builder"]["has_delta"] is True
        assert "# Planner Worker" in observations["planner"]["prompt"]
        assert "workerRole:" not in observations["planner"]["prompt"]
        assert "# Builder Worker" in observations["builder"]["prompt"]
        assert "Ticket body details" in observations["builder"]["prompt"]
        assert "Approved SpecDelta:" in observations["builder"]["prompt"]
        # Seeded builder temp clone was cleaned up after completion
        assert not observations["builder"]["repo_path"].exists()

        # Pass routed provider="google" to verify reviewer executes on the routed provider + API key env
        review_res = await executor.review_changes(
            1, 10, "DLT-2026-010", plan.pr_number, build_res.patch_sha256, "google"
        )
        assert review_res.approved is True
        assert "# Independent Reviewer Worker" in observations["reviewer"]["prompt"]
        assert "workerRole:" not in observations["reviewer"]["prompt"]
        assert observations["reviewer"]["provider"] == "google"
        assert observations["reviewer"]["api_key_env"] == "GEMINI_API_KEY"
        # Stage 3 reviewer saw BOTH the approved SpecDelta and the builder's patched src/demo.py at HEAD
        assert observations["reviewer"]["repo_path"] != git_repo
        assert observations["reviewer"]["base_ref"] == "HEAD"
        assert observations["reviewer"]["has_delta"] is True
        assert observations["reviewer"]["demo_content"] == "VALUE = 99\n"
        assert "+VALUE = 99" in observations["reviewer"]["prompt"]
        assert not observations["reviewer"]["repo_path"].exists()

        pub_res = await executor.publish_and_mark_ready(
            1, 10, plan.pr_number, plan.branch, plan.head_sha, build_res.patch_sha256, title="Demo feature"
        )
        await executor.publish_commit_statuses(1, 10, pub_res.pr_number, pub_res.head_sha, True)
        assert state_store._tickets[10].state == "awaiting_merge"
        assert [run.stage for run in state_store.worker_runs] == ["plan", "build", "review"]
        assert state_store.worker_runs[-1].provider == "google"
        event_types = {e.event_type for e in state_store.audit_events}
        assert {
            "draft_spec_pr_opened",
            "build_verified",
            "review_completed",
            "pr_published",
            "commit_statuses_published",
        } <= event_types

        # Delta archival clones repo cleanly, opens a non-draft PR, and does NOT dirty git_repo
        archive_res = await executor.run_delta_archive(1, "mchawa/eidos-factory", 15)
        assert archive_res.archived_count == 2
        assert archive_res.pr_number == 12
        assert broker.opened_prs[-1].draft is False
        assert not (git_repo / "eidos").exists()

    asyncio.run(_run())


def test_review_verdict_parsing_jsonl_and_fences() -> None:
    """Verify strict JSON, single fenced block, JSONL streaming events, and fail-closed rejection."""
    assert _parse_review_verdict('{"approved": true, "reason": "ok"}').approved is True
    assert _parse_review_verdict('Summary:\n```json\n{"approved": true, "reason": "fenced"}\n```').approved is True
    jsonl = "\n".join(
        [
            '{"type": "status", "text": "starting"}',
            '{"role": "assistant", "content": [{"type": "text", "text": "```json\\n{\\"approved\\": true, \\"reason\\": \\"stream\\"}\\n```"}]}',
        ]
    )
    res_jsonl = _parse_review_verdict(jsonl)
    assert res_jsonl.approved is True and res_jsonl.reason == "stream"

    # Multiple fenced JSON blocks fail closed to prevent prompt injection ambiguity
    multi = '```json\n{"approved": false, "reason": "a"}\n```\n```json\n{"approved": true, "reason": "b"}\n```'
    assert _parse_review_verdict(multi).approved is False
    assert _parse_review_verdict("").approved is False
    assert _parse_review_verdict('{"approved": "yes"}').approved is False


def test_executor_direct_mode_db_tracking_and_safety_guards(tmp_path: Path) -> None:
    """Verify Direct Mode DB pr_number persistence, failure transitions, and symlink/traversal write guards."""
    from worker.services.executor import _write_file_changes_to_clone

    clone = tmp_path / "clone"
    clone.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (clone / "link.py").symlink_to(outside)
    (clone / "dirlink").symlink_to(tmp_path)

    with pytest.raises(ValueError, match="symlink target"):
        _write_file_changes_to_clone(clone, (FileChange(path="link.py", content="x"),))
    with pytest.raises(ValueError, match="symlink directory"):
        _write_file_changes_to_clone(clone, (FileChange(path="dirlink/sub.py", content="x"),))
    with pytest.raises(ValueError, match=r"\.git"):
        _write_file_changes_to_clone(clone, (FileChange(path=".git/config", content="x"),))

    _write_file_changes_to_clone(
        clone,
        (
            FileChange(path="bin/run.sh", content="#!/bin/sh\n", action="create", executable=True),
            FileChange(path="tmp.txt", content="hello", action="create"),
            FileChange(path="tmp.txt", content="", action="delete"),
        ),
    )
    assert ((clone / "bin/run.sh").stat().st_mode & 0o111) != 0
    assert not (clone / "tmp.txt").exists()

    cfg = _default_test_config()
    state_store = InMemoryFactoryStateStore()
    artifact_store = PostgresPatchArtifactStore(state_store)
    broker = _FakeBroker({})
    verifier = _FakeVerifier()

    async def _run() -> None:
        await state_store.register_repo("mchawa/eidos-factory", "github")
        await state_store.upsert_ticket(20, repo_id=1, title="Direct bug", body="Fix", mode="direct")
        await state_store.upsert_ticket(21, repo_id=1, title="Explore fail", body="Fail", mode="planned")

        sandbox = _FakeSandboxRunner(
            {
                "researcher": StageRunOutput(exit_code=1, timed_out=False, patch_text=""),
                "builder": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text="diff --git a/a.py b/a.py\n+x = 1\n",
                    file_changes=(FileChange(path="a.py", content="x = 1\n", action="create"),),
                ),
                "reviewer": StageRunOutput(
                    exit_code=0,
                    timed_out=False,
                    patch_text="",
                    stdout='{"approved": true, "reason": "ok"}',
                ),
            }
        )
        ex = FactoryStageExecutor(
            config=cfg,
            repo_path=tmp_path / "non_git",
            broker=broker,
            sandbox_runner=sandbox,
            artifact_store=artifact_store,
            eidos_verifier=verifier,
            reviewer_provider="openai",
            reviewer_model="gpt-5",
            state_store=state_store,
            expected_repo_id=1,
        )
        with pytest.raises(RuntimeError, match="Exploration spike"):
            await ex.run_exploration_spike(
                1, 21, "EXP-2026-002", "Explore fail", "Fail", "anthropic", "claude-sonnet-4-6"
            )
        assert state_store._tickets[21].state == "failed"

        b = await ex.build_and_verify(
            1, 20, None, None, "factory/ticket-20", "", "", "openai", "gpt-5", title="Direct bug"
        )
        assert b.ok is True
        r = await ex.review_changes(1, 20, None, None, b.patch_sha256)
        assert r.approved is True
        pub = await ex.publish_and_mark_ready(1, 20, None, "factory/ticket-20", "", b.patch_sha256, title="Direct bug")
        assert pub.pr_number == 12
        assert state_store._tickets[20].pr_number == 12
        assert state_store._tickets[20].state == "awaiting_merge"

        # Rejected review transitions ticket state to failed
        rej_exec = FactoryStageExecutor(
            config=cfg,
            repo_path=tmp_path / "non_git",
            broker=broker,
            sandbox_runner=_FakeSandboxRunner(
                {
                    "reviewer": StageRunOutput(
                        exit_code=0, timed_out=False, patch_text="", stdout='{"approved": false, "reason": "bug"}'
                    )
                }
            ),
            artifact_store=artifact_store,
            eidos_verifier=verifier,
            reviewer_provider="openai",
            reviewer_model="gpt-5",
            state_store=state_store,
        )
        rej = await rej_exec.review_changes(1, 20, None, None, b.patch_sha256)
        assert rej.approved is False
        assert state_store._tickets[20].state == "failed"

    asyncio.run(_run())


def test_worker_role_prompt_loader_uses_embedded_defaults(tmp_path: Path) -> None:
    """Verify _load_worker_role_prompt serves embedded seed defaults and ignores filesystem workers/ files."""
    cfg = _default_test_config()
    broker = _FakeBroker({})
    artifact_store = FilesystemPatchArtifactStore(tmp_path / "artifacts")
    sandbox = _FakeSandboxRunner(
        {"researcher": StageRunOutput(exit_code=0, timed_out=False, patch_text="", stdout="ok")}
    )
    repo = tmp_path / "repo"
    (repo / "workers" / "builder").mkdir(parents=True)
    (repo / "workers" / "builder" / "worker.md").write_text("UNTRUSTED_FS_OVERRIDE", encoding="utf-8")
    ex = FactoryStageExecutor(
        config=cfg, repo_path=repo, broker=broker, sandbox_runner=sandbox, artifact_store=artifact_store
    )
    builder_prompt = ex._load_worker_role_prompt("builder")
    assert "Builder Worker" in builder_prompt
    assert "UNTRUSTED_FS_OVERRIDE" not in builder_prompt
    for bad_role in ("../outside", "builder/sub", "UPPER", "", "a" * 40):
        assert ex._load_worker_role_prompt(bad_role) == ""

    # 4. Researcher template is composed into run_exploration_spike prompt.
    (repo / "workers" / "researcher").mkdir(parents=True)
    (repo / "workers" / "researcher" / "worker.md").write_text(
        "---\nname: researcher\n---\n# Researcher Rules\nKeep exploration spikes strictly branch-isolated.\n",
        encoding="utf-8",
    )
    asyncio.run(
        ex.run_exploration_spike(1, 55, "EXP-2026-009", "Spike title", "Spike body", "anthropic", "claude-sonnet-4-6")
    )
    assert sandbox.call_details[-1]["role"] == "researcher"
    assert "# Researcher Worker" in str(sandbox.call_details[-1]["prompt"])
    assert "Run isolated exploration spike EXP-2026-009" in str(sandbox.call_details[-1]["prompt"])


def test_http_index_blast_radius_client() -> None:
    """Verify HttpIndexBlastRadiusClient auth, URL validation, payload encoding, and error mapping."""
    import httpx
    import orjson

    from factory_core.contracts.index import IndexServiceError
    from worker import HttpIndexBlastRadiusClient

    for bad_url in (
        "ftp://index-service:8081",
        "http://",
        "http://[::1",
        "http://user:pass@index-service:8081",
        "http://index-service:99999",
        "http://index-service:abc",
        "http://index-service:8081?x=1",
        "http://index-service:8081#frag",
        "http://bad host:8081",
    ):
        with pytest.raises(ValueError):
            HttpIndexBlastRadiusClient(bad_url)
    for bad_timeout in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="timeout_seconds"):
            HttpIndexBlastRadiusClient("http://index-service:8081", timeout_seconds=bad_timeout)

    seen: list[tuple[str, str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization", ""), orjson.loads(request.content)))
        return httpx.Response(200, json={"neighbors": ["CMP-DEP"]})

    async def _run() -> None:
        client = HttpIndexBlastRadiusClient(
            "http://index-service:8081/",
            api_token_env="IDX_TOK",
            host_env={"IDX_TOK": "sec-123"},
            transport=httpx.MockTransport(_handler),
        )
        res = await client.aget_blast_radius("CMP-CORE", depth=1)
        assert res == {"neighbors": ["CMP-DEP"]}
        assert seen == [
            (
                "http://index-service:8081/v1/blast-radius",
                "Bearer sec-123",
                {"target": "CMP-CORE", "depth": 1, "min_confidence": "derived"},
            )
        ]

        no_tok = HttpIndexBlastRadiusClient("http://index-service:8081", api_token_env="IDX_TOK", host_env={})
        with pytest.raises(IndexServiceError) as exc_tok:
            await no_tok.aget_blast_radius("CMP-CORE")
        assert exc_tok.value.status_code == 503

        def _err_500(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        bad_http = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_err_500),
        )
        with pytest.raises(IndexServiceError) as exc_500:
            await bad_http.aget_blast_radius("CMP-CORE")
        assert exc_500.value.status_code == 500

        def _bad_json(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"{invalid")

        bad_json = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_bad_json),
        )
        with pytest.raises(IndexServiceError) as exc_json:
            await bad_json.aget_blast_radius("CMP-CORE")
        assert exc_json.value.status_code == 502

        def _list_json(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["not", "an", "object"])

        list_json = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_list_json),
        )
        with pytest.raises(IndexServiceError) as exc_list:
            await list_json.aget_blast_radius("CMP-CORE")
        assert exc_list.value.status_code == 502

        # Base path prefix is preserved (e.g. reverse proxy mount /idx)
        prefixed_urls: list[str] = []

        def _prefix_handler(request: httpx.Request) -> httpx.Response:
            prefixed_urls.append(str(request.url))
            return httpx.Response(200, json={"neighbors": []})

        prefixed = HttpIndexBlastRadiusClient(
            "http://proxy:8080/idx/",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_prefix_handler),
        )
        await prefixed.aget_blast_radius("CMP-CORE", depth=1)
        assert prefixed_urls == ["http://proxy:8080/idx/v1/blast-radius"]

        # 3xx redirects are never followed and map cleanly to 502
        redir = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(302, headers={"Location": "http://evil.invalid/"})
            ),
        )
        with pytest.raises(IndexServiceError) as exc_redir:
            await redir.aget_blast_radius("CMP-CORE")
        assert exc_redir.value.status_code == 502

        # TimeoutException maps cleanly to 502
        def _timeout(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=req)

        timed_out = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_timeout),
        )
        with pytest.raises(IndexServiceError) as exc_to:
            await timed_out.aget_blast_radius("CMP-CORE")
        assert exc_to.value.status_code == 502

        def _connect_err(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=req)

        down = HttpIndexBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": "t"},
            transport=httpx.MockTransport(_connect_err),
        )
        with pytest.raises(IndexServiceError) as exc_down:
            await down.aget_blast_radius("CMP-CORE")
        assert exc_down.value.status_code == 502

    asyncio.run(_run())


def test_multi_repo_index_repo_id_propagation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover Finding #7: FactoryStageExecutor and LocalDockerSandboxRunner propagate per-ticket repo_id without pinning Repo #1."""
    import worker.services.sandboxes as sb_mod
    from factory_core.runner.docker_runner import SandboxRunResult
    from worker.services.executor import ResolvedAgentSpec

    repo_dir = tmp_path / "repo2"
    _init_git_repo(repo_dir)

    # 1. LocalDockerSandboxRunner overrides index_repo_id per run when repo_id is supplied (base config has index_repo_id=None)
    seen_configs: list[DockerRunConfig] = []

    class _CapturingDockerRunner:
        def __init__(self, _adapter: Any, *, config: DockerRunConfig) -> None:
            seen_configs.append(config)

        def run(self, _req: Any, **_kwargs: Any) -> SandboxRunResult:
            out_dir = seen_configs[-1].artifact_dir or tmp_path
            out_dir.mkdir(parents=True, exist_ok=True)
            patch_p = out_dir / "patch.diff"
            stdout_p = out_dir / "stdout.log"
            stderr_p = out_dir / "stderr.log"
            receipt_p = out_dir / "receipt.json"
            patch_p.write_text("", encoding="utf-8")
            stdout_p.write_text("ok", encoding="utf-8")
            stderr_p.write_text("", encoding="utf-8")
            receipt_p.write_text("{}", encoding="utf-8")
            return SandboxRunResult(
                run_id="r1",
                repo_path=str(repo_dir),
                base_sha="a" * 40,
                exit_code=0,
                timed_out=False,
                duration_seconds=0.01,
                patch_path=str(patch_p),
                patch_sha256="0" * 64,
                changed_files=[],
                stdout_path=str(stdout_p),
                stderr_path=str(stderr_p),
                receipt_path=str(receipt_p),
                docker_command=["docker"],
                forwarded_env_keys=[],
            )

    monkeypatch.setattr(sb_mod, "LocalDockerRunner", _CapturingDockerRunner)
    base_docker_cfg = DockerRunConfig(
        image="eidos-worker:test",
        base_ref="HEAD",
        index_service_url="http://index-service:8081",
        index_repo_id=None,
    )
    docker_stage_runner = LocalDockerSandboxRunner(docker_config=base_docker_cfg)

    async def _run_docker_stages() -> None:
        for rid in (2, 7):
            out = await docker_stage_runner.run_stage(
                role="triage",
                prompt="Triage",
                repo_path=repo_dir,
                base_ref="HEAD",
                provider="anthropic",
                model="claude-sonnet-4-6",
                api_key_env="ANTHROPIC_API_KEY",
                read_only=True,
                timeout_seconds=60,
                max_turns=5,
                repo_id=rid,
            )
            assert out.exit_code == 0

    asyncio.run(_run_docker_stages())
    assert [cfg.index_repo_id for cfg in seen_configs] == [2, 7]
    assert base_docker_cfg.index_repo_id is None

    # 2. FactoryStageExecutor forwards each ticket's repo_id to sandbox_runner.run_stage
    cfg = _default_test_config()
    fake_runner = _FakeSandboxRunner(
        {
            "triage": StageRunOutput(exit_code=0, timed_out=False, patch_text="", stdout="ok"),
            "researcher": StageRunOutput(exit_code=0, timed_out=False, patch_text="", stdout="ok"),
        }
    )
    executor = FactoryStageExecutor(
        config=cfg,
        repo_path=repo_dir,
        broker=_FakeBroker({}),
        sandbox_runner=fake_runner,
        artifact_store=PatchArtifactStore(tmp_path / "artifacts"),
        eidos_verifier=_FakeVerifier(),
        reviewer_model="claude-sonnet-4-6",
    )
    triage_spec = ResolvedAgentSpec(
        stage="triage",
        agent_profile_id=1,
        agent_slug="triage",
        agent_version=1,
        role="triage",
        harness_name="goose",
        provider_name="anthropic",
        provider_api_key_env="ANTHROPIC_API_KEY",
        provider_max_concurrent_runs=10,
        model="claude-sonnet-4-6",
        max_concurrent_runs=5,
        default_timeout_seconds=60,
        max_turns_per_stage=5,
        prompt_body="Triage prompt",
    )

    async def _run_exec() -> None:
        await executor.triage_ticket(
            repo_id=2, ticket_id=101, title="Repo 2 triage", body="details", agent_spec=triage_spec
        )
        await executor.run_exploration_spike(
            repo_id=7,
            ticket_id=102,
            spec_id="EXP-2026-001",
            title="Repo 7 explore",
            body="details",
            provider="anthropic",
            model="claude-sonnet-4-6",
        )

    asyncio.run(_run_exec())
    assert [detail["repo_id"] for detail in fake_runner.call_details] == [2, 7]
