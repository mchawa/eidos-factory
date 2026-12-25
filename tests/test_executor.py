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

from eidos_factory.config import load_factory_config
from eidos_factory.forge_broker import (
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    PullRequestRef,
)
from eidos_factory.gatekeeper import compute_delta_contract_hash
from eidos_factory.runner import DockerRunConfig
from eidos_factory.workflows import (
    CliEidosVerifier,
    FactoryStageExecutor,
    HoldoutConfig,
    LocalDockerSandboxRunner,
    PatchArtifactStore,
    StagedPatchArtifact,
    StageRunOutput,
    compute_artifact_digest,
    verify_pinned_spec_approval,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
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
            draft=True,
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

    async def merge_pr(self, pr: Any, **kwargs: Any) -> str:
        return "mergedsha"


class _FakeSandboxRunner:
    def __init__(self, outputs: dict[str, StageRunOutput]) -> None:
        self._outputs = outputs
        self.calls: list[tuple[str, bool, str]] = []

    async def run_stage(self, *, role: str, read_only: bool, provider: str, **kwargs: Any) -> StageRunOutput:
        self.calls.append((role, read_only, provider))
        return self._outputs[role]


class _FakeVerifier:
    def __init__(self, *, ok: bool = True, archived: int = 3) -> None:
        self.ok = ok
        self.archived = archived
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
        from eidos_factory.workflows import DeltaArchiveResult

        return DeltaArchiveResult(archived_count=self.archived)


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
            "src/eidos_factory/workflows/executor.py",
            "src/eidos_factory/gatekeeper/holdout.py",
            "src/eidos_factory/metrics/ramp.py",
        )
    )

    ddl = (REPO_ROOT / "src/eidos_factory/db/migrations/002_approval_index_and_metrics.sql").read_text(encoding="utf-8")
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_tickets_awaiting_approval_pr" in ddl
    assert "WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL" in ddl
    for col in ("gate_passed_at", "merged_at", "missed_conflict", "reverted"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in ddl

    cfg = load_factory_config(REPO_ROOT / "factory.yaml")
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
            await smuggle_exec.open_draft_spec_pr(1, 99, "DLT-2026-010", "Smuggle", "claude-sonnet-4-6")

        # Planned lifecycle succeeds end-to-end with slugged delta path and Goose envelope verdict
        await executor.run_exploration_spike(1, 1, "EXP-2026-001", "claude-sonnet-4-6")
        plan = await executor.open_draft_spec_pr(1, 10, "DLT-2026-010", "Demo", "claude-sonnet-4-6")
        assert plan.pr_number == 12 and plan.contract_hash == contract_hash and plan.lock_scopes == ("CMP-DEMO",)

        build_ok = await executor.build_and_verify(
            1, 10, "DLT-2026-010", 12, plan.branch, plan.head_sha, contract_hash, "claude-sonnet-4-6"
        )
        assert build_ok.ok is True
        artifact_sha = build_ok.patch_sha256

        # Publishing before review fails closed
        with pytest.raises(RuntimeError, match="without passing independent review"):
            await executor.publish_and_mark_ready(1, 10, 12, plan.branch, plan.head_sha, artifact_sha)

        # Cross-ticket/repo/PR review fails closed
        with pytest.raises(RuntimeError, match="metadata does not match"):
            await executor.review_changes(2, 10, "DLT-2026-010", 12, artifact_sha)

        rev = await executor.review_changes(1, 10, "DLT-2026-010", 12, artifact_sha)
        assert rev.approved is True
        assert ("reviewer", True, "openai") in sandbox.calls

        # Cross-branch, cross-repo, and cross-ticket publish replay all fail closed
        for args in (
            (1, 10, 12, "factory/other", plan.head_sha, artifact_sha),
            (2, 10, 12, plan.branch, plan.head_sha, artifact_sha),
            (1, 999, 12, plan.branch, plan.head_sha, artifact_sha),
        ):
            with pytest.raises(RuntimeError, match="metadata"):
                await executor.publish_and_mark_ready(*args)

        pub = await executor.publish_and_mark_ready(1, 10, 12, plan.branch, plan.head_sha, artifact_sha)
        assert pub.pr_number == 12 and pub.head_sha == NEW_SHA
        assert {s.context for s in broker.statuses} == {"eidos/spec-approved", "eidos/review"}

        # Partial Planned/Direct arguments fail closed
        partial = await executor.build_and_verify(1, 10, "DLT-2026-010", 12, plan.branch, plan.head_sha, "", "gpt-5")
        assert partial.ok is False and "Partial" in partial.error

        # Direct mode skips Option 1 spec hash check while still requiring verification & review
        direct_build = await executor.build_and_verify(1, 11, None, None, "factory/ticket-11", "", "", "gpt-5")
        assert direct_build.ok is True
        await executor.review_changes(1, 11, None, None, direct_build.patch_sha256)
        direct_pub = await executor.publish_and_mark_ready(
            1, 11, None, "factory/ticket-11", "", direct_build.patch_sha256
        )
        assert direct_pub.pr_number == 12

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
                1, 10, "DLT-2026-010", 12, plan.branch, PINNED_SHA, contract_hash, "claude-sonnet-4-6"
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
            1, 10, "DLT-2026-010", 12, plan.branch, PINNED_SHA, contract_hash, "claude-sonnet-4-6"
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
            1, 10, "DLT-2026-010", 12, plan.branch, PINNED_SHA, contract_hash, "claude-sonnet-4-6"
        )
        assert pre_fail.ok is False and "mismatch" in pre_fail.error.lower()
        assert len(sandbox.calls) == calls_before

        # Model provider misrouting fails closed instead of silent fallback
        with pytest.raises(ValueError, match="Cannot infer provider"):
            executor._resolve_provider_for_model("ollama/llama3")
        with pytest.raises(ValueError, match="reviewer_provider"):
            FactoryStageExecutor(
                config=cfg,
                repo_path=workspace,
                broker=broker,
                sandbox_runner=sandbox,
                artifact_store=store,
                reviewer_provider="missing",
            )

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
        prot_res = await prot_exec.build_and_verify(1, 14, None, None, "factory/t14", "", "", "gpt-5")
        assert prot_res.ok is False and "Protected path" in prot_res.error

        # Delta archive delegates to verifier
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
        git_repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(git_repo)], check=True)
        subprocess.run(["git", "-C", str(git_repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(git_repo), "config", "user.name", "Test"], check=True)
        (git_repo / "hello.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(git_repo), "add", "hello.py"], check=True)
        subprocess.run(["git", "-C", str(git_repo), "commit", "-q", "-m", "init"], check=True)
        patch_file = tmp_path / "fake.patch"
        patch_file.write_text(
            "diff --git a/hello.py b/hello.py\n--- a/hello.py\n+++ b/hello.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
            encoding="utf-8",
        )
        log_file = tmp_path / "fake.log"
        log_file.write_text("ok", encoding="utf-8")

        class _FakeLocalRunner:
            def run(self, request: Any) -> Any:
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
    """Verify per-run artifact dir isolation, git status -uall, uncommitted drift flag, and strict metadata types."""
    # 1. PatchArtifactStore rejects bool masquerading as int and mismatched draft delta_path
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

    # 2. LocalDockerSandboxRunner extracts new files inside brand-new directories (-uall)
    #    and isolates + cleans up per-run artifact_dir subdirs across concurrent/sequential calls.
    git_repo = tmp_path / "repo"
    git_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(git_repo)], check=True)
    subprocess.run(["git", "-C", str(git_repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(git_repo), "config", "user.name", "Test"], check=True)
    (git_repo / "base.py").write_text("base = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_repo), "add", "base.py"], check=True)
    subprocess.run(["git", "-C", str(git_repo), "commit", "-q", "-m", "init"], check=True)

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

        def run(self, request: Any) -> Any:
            from types import SimpleNamespace

            assert self._config.artifact_dir is not None
            run_dir = self._config.artifact_dir
            assert run_dir.parent == shared_runs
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

    monkeypatch.setattr("eidos_factory.workflows.executor.LocalDockerRunner", _FakeDockerRunnerClass)
    sandbox = LocalDockerSandboxRunner(docker_config=DockerRunConfig(base_ref="HEAD", artifact_dir=shared_runs))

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
        assert not any(d.exists() for d in seen_run_dirs)
        for out in (out1, out2):
            assert [c.path for c in out.file_changes] == ["newpkg/sub/mod.py"]
            assert out.file_changes[0].action == "create"
            assert "VALUE = 42" in out.file_changes[0].content

        # 3. FactoryStageExecutor.build_and_verify passes uncommitted=True when verifying a patched temp clone
        cfg = load_factory_config(REPO_ROOT / "factory.yaml")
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
        res = await executor.build_and_verify(1, 77, None, None, "factory/t77", "", "", "gpt-5")
        assert res.ok is True
        assert verifier.seen_uncommitted == [True]
        assert verifier.seen_paths[0] != git_repo

    asyncio.run(_run())

    # 4. CliEidosVerifier emits --uncommitted when uncommitted=True and --base otherwise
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
    cli_verifier = CliEidosVerifier(eidos_binary=str(fake_cli))
    assert cli_verifier.verify_workspace(repo_path=git_repo, base_ref="origin/main", uncommitted=True)[0] is True
    assert cli_verifier.verify_workspace(repo_path=git_repo, base_ref="origin/main", uncommitted=False)[0] is True
    recorded = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert ["drift", "--uncommitted", "--strict", "--json"] in recorded
    assert ["drift", "--base", "origin/main", "--strict", "--json"] in recorded
