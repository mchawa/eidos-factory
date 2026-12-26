"""Tests for the eidos-factory Typer CLI."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from factory_core.cli import app
from factory_core.version import __version__

runner = CliRunner()


def test_version_and_info() -> None:
    """Exercise --version and info (table + JSON)."""
    res_ver = runner.invoke(app, ["--version"])
    assert res_ver.exit_code == 0
    assert __version__ in res_ver.output

    res_info_json = runner.invoke(app, ["info", "--json"])
    assert res_info_json.exit_code == 0
    payload = json.loads(res_info_json.output)
    assert payload["name"] == "eidos-factory"
    assert payload["default_harness"] == "goose"
    assert payload["spec_approval_mode"] == "single_pr_hash_verified"

    res_info_table = runner.invoke(app, ["info"])
    assert res_info_table.exit_code == 0
    assert "eidos-factory" in res_info_table.output


def test_config_validate_and_show(tmp_path: Path) -> None:
    """Exercise config validate and config show on valid and invalid inputs."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    res_ok = runner.invoke(app, ["config", "validate", factory_yaml])
    assert res_ok.exit_code == 0
    assert "Valid" in res_ok.output

    res_ok_json = runner.invoke(app, ["config", "validate", factory_yaml, "--json"])
    assert res_ok_json.exit_code == 0
    assert json.loads(res_ok_json.output)["valid"] is True

    res_show = runner.invoke(app, ["config", "show", factory_yaml])
    assert res_show.exit_code == 0
    dumped = json.loads(res_show.output)
    assert dumped["schemaVersion"] == "0.1"
    assert "x-eidos" in dumped

    missing = str(tmp_path / "missing.yaml")
    res_bad = runner.invoke(app, ["config", "validate", missing])
    assert res_bad.exit_code == 1

    res_bad_json = runner.invoke(app, ["config", "validate", missing, "--json"])
    assert res_bad_json.exit_code == 1
    assert json.loads(res_bad_json.output)["valid"] is False

    res_show_bad = runner.invoke(app, ["config", "show", missing])
    assert res_show_bad.exit_code == 1


def test_run_dry_run_and_validation_errors(tmp_path: Path) -> None:
    """Exercise eidos-factory run --dry-run (JSON + text) and input error paths."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    res_no_prompt = runner.invoke(app, ["run", "--config", factory_yaml])
    assert res_no_prompt.exit_code == 1

    res_bad_cfg = runner.invoke(app, ["run", "--prompt", "hi", "--config", str(tmp_path / "missing.yaml")])
    assert res_bad_cfg.exit_code == 1

    res_bad_provider = runner.invoke(app, ["run", "--prompt", "hi", "--config", factory_yaml, "--provider", "unknown"])
    assert res_bad_provider.exit_code == 1

    prompt_file = tmp_path / "task.txt"
    prompt_file.write_text("Fix unit test", encoding="utf-8")

    res_dry_json = runner.invoke(
        app,
        ["run", "--prompt-file", str(prompt_file), "--config", factory_yaml, "--mode", "acp", "--dry-run", "--json"],
    )
    assert res_dry_json.exit_code == 0
    plan = json.loads(res_dry_json.output)
    assert plan["harness_command"][-1] == "acp"
    assert "docker" in plan["docker_command"][0]

    res_dry_text = runner.invoke(
        app,
        ["run", "--prompt", "Fix unit test", "--config", factory_yaml, "--dry-run"],
    )
    assert res_dry_text.exit_code == 0
    assert "Dry-run plan" in res_dry_text.output

    bad_prompt = tmp_path / "bad_prompt.txt"
    bad_prompt.write_bytes(b"\xff\xfe\x00\x01")
    assert runner.invoke(app, ["run", "--prompt-file", str(bad_prompt), "--config", factory_yaml]).exit_code == 1


def test_run_end_to_end_protected_path_rejection(tmp_path: Path, monkeypatch) -> None:
    """Verify real CLI -> LocalDockerRunner -> protected-path violation returns exit 1."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    (repo / "eidos" / "policies").mkdir(parents=True)
    (repo / "eidos" / "policies" / "rule.md").write_text("old\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    fake_docker = tmp_path / "docker"
    fake_docker.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "if args[0] == 'run':\n"
        "    mount_val = args[args.index('--mount') + 1]\n"
        "    src_part = [p for p in mount_val.split(',') if p.startswith('source=')][0]\n"
        "    ws = pathlib.Path(src_part.split('=', 1)[1])\n"
        "    (ws / 'eidos' / 'policies' / 'rule.md').write_text('tampered\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ.get('PATH', '')}")

    repo_root = Path(__file__).resolve().parents[3]
    res = runner.invoke(
        app,
        [
            "run",
            "--prompt",
            "edit policy",
            "--repo",
            str(repo),
            "--base-ref",
            "main",
            "--config",
            str(repo_root / "factory.yaml"),
            "--artifact-dir",
            str(tmp_path / "art"),
            "--json",
        ],
    )
    assert res.exit_code == 1
    out = json.loads(res.output)
    assert out["ok"] is False
    assert out["protected_path_violations"] == ["eidos/policies/rule.md"]


def test_spec_hash_command(tmp_path: Path) -> None:
    """Exercise eidos-factory spec-hash computation, --verify match/mismatch, and error paths."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")
    delta_file = tmp_path / "dlt.md"
    delta_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\nstatus: in_review\n"
        "mutations:\n  - operation: add\n    target: CMP-A\n---\n# Delta\n",
        encoding="utf-8",
    )

    res_hash = runner.invoke(app, ["spec-hash", str(delta_file), "--config", factory_yaml])
    assert res_hash.exit_code == 0
    digest = res_hash.output.strip()
    assert len(digest) == 64

    res_json = runner.invoke(app, ["spec-hash", str(delta_file), "--json"])
    assert res_json.exit_code == 0
    assert json.loads(res_json.output)["contract_hash"] == digest

    res_ok = runner.invoke(app, ["spec-hash", str(delta_file), "--verify", digest, "--json"])
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.output)["approved"] is True

    res_bad = runner.invoke(app, ["spec-hash", str(delta_file), "--verify", "0" * 64])
    assert res_bad.exit_code == 1
    assert "REJECTED" in res_bad.output

    assert runner.invoke(app, ["spec-hash", str(tmp_path / "missing.md")]).exit_code == 1
    assert runner.invoke(app, ["spec-hash", str(delta_file), "--config", str(tmp_path / "no.yaml")]).exit_code == 1

    bad_delta = tmp_path / "bad.md"
    bad_delta.write_text("# missing delimiters\n", encoding="utf-8")
    assert runner.invoke(app, ["spec-hash", str(bad_delta)]).exit_code == 1

    custom_cfg = tmp_path / "factory.yaml"
    custom_cfg.write_text(
        'schemaVersion: "0.1"\nname: test\nrepositories:\n  - owner: o\n    name: r\n'
        "workerDefaults:\n  harness: goose\n  runner: r\n"
        "x-eidos:\n  specApproval:\n    hashSections:\n      - mutations\n      - intent\n",
        encoding="utf-8",
    )
    delta_with_intent = tmp_path / "dlt_intent.md"
    delta_with_intent.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\nstatus: in_review\n"
        "intent:\n  motivation: custom\nmutations:\n  - operation: add\n    target: CMP-A\n---\n# Delta\n",
        encoding="utf-8",
    )
    res_custom = runner.invoke(app, ["spec-hash", str(delta_with_intent), "--config", str(custom_cfg)])
    assert res_custom.exit_code == 0
    assert res_custom.output.strip() != digest

    binary_delta = tmp_path / "binary.md"
    binary_delta.write_bytes(b"\xff\xfe\x00\x01")
    assert runner.invoke(app, ["spec-hash", str(binary_delta)]).exit_code == 1


def test_serve_commands_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-intake and serve-index fail closed on missing config/repo, whitespace token, missing DB/secret."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")
    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)

    r1 = runner.invoke(app, ["serve-intake", "--config", str(tmp_path / "missing.yaml")])
    assert r1.exit_code == 1 and "Invalid configuration" in r1.output
    r2 = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert r2.exit_code == 1 and "FACTORY_API_TOKEN" in r2.output

    monkeypatch.setenv("FACTORY_API_TOKEN", "   ")
    r3 = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert r3.exit_code == 1 and "FACTORY_API_TOKEN" in r3.output
    r4 = runner.invoke(app, ["serve-index", "--repo", str(tmp_path)])
    assert r4.exit_code == 1 and "FACTORY_API_TOKEN" in r4.output

    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-ok")
    r5 = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert r5.exit_code == 1 and "DATABASE_URL" in r5.output

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r6 = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert r6.exit_code == 1 and "GITHUB_WEBHOOK_SECRET" in r6.output

    r7 = runner.invoke(app, ["serve-index", "--repo", str(tmp_path / "missing")])
    assert r7.exit_code == 1 and "not found" in r7.output


def test_serve_intake_missing_repo_row_fails_closed(monkeypatch) -> None:
    """Verify serve-intake queries repos table via PostgresFactoryStateStore and exits 1 if unregistered."""
    import factory_core.db as factory_db

    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")
    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-ok")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "wh-secret")

    closed = {"engine": False}
    seen_lookups: list[tuple[str, str]] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            closed["engine"] = True

    class _FakeStore:
        def __init__(self, engine: object) -> None:
            assert isinstance(engine, _FakeEngine)

        async def get_repo_by_forge_slug(self, forge: str, slug: str) -> None:
            seen_lookups.append((forge, slug))
            return None

    def _fake_create_engine(dsn: str, **kwargs: object) -> _FakeEngine:
        assert dsn == "postgresql://u:p@localhost/db"
        return _FakeEngine()

    monkeypatch.setattr(factory_db, "create_postgres_engine", _fake_create_engine)
    monkeypatch.setattr(factory_db, "PostgresFactoryStateStore", _FakeStore)
    res = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert res.exit_code == 1 and "not registered in repos table" in " ".join(res.output.split())
    assert closed["engine"] is True
    assert seen_lookups == [("github", "mchawa/eidos-factory")]


def test_register_repo_command(tmp_path: Path, monkeypatch) -> None:
    """Verify eidos-factory register-repo idempotently registers configured repositories and fails closed on missing DSN."""
    import factory_core.db as factory_db
    from factory_core.db import RepoRecord

    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    monkeypatch.delenv("DATABASE_URL", raising=False)
    missing_dsn = runner.invoke(app, ["register-repo", "--config", factory_yaml])
    assert missing_dsn.exit_code == 1 and "DATABASE_URL" in missing_dsn.output

    bad_cfg = runner.invoke(app, ["register-repo", "--config", str(tmp_path / "missing.yaml")])
    assert bad_cfg.exit_code == 1

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    disposed = {"count": 0}
    registered_calls: list[tuple[str, str, str]] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            disposed["count"] += 1

    class _FakeStore:
        def __init__(self, engine: object) -> None:
            assert isinstance(engine, _FakeEngine)

        async def register_repo(
            self,
            slug: str,
            forge: Any,
            *,
            default_branch: str = "main",
            internal_remote_url: str | None = None,
        ) -> RepoRecord:
            registered_calls.append((forge, slug, default_branch))
            return RepoRecord(id=1, slug=slug, forge=forge, default_branch=default_branch)

    monkeypatch.setattr(factory_db, "create_postgres_engine", lambda dsn, **kw: _FakeEngine())
    monkeypatch.setattr(factory_db, "PostgresFactoryStateStore", _FakeStore)

    res_json = runner.invoke(app, ["register-repo", "--config", factory_yaml, "--json"])
    assert res_json.exit_code == 0
    payload = json.loads(res_json.output)
    assert payload["repositories"][0]["slug"] == "mchawa/eidos-factory"
    assert payload["repositories"][0]["id"] == 1

    res_table = runner.invoke(app, ["register-repo", "--config", factory_yaml])
    assert res_table.exit_code == 0 and "mchawa/eidos-factory" in res_table.output
    assert disposed["count"] == 2
    assert registered_calls[0] == ("github", "mchawa/eidos-factory", "main")


def test_metrics_and_serve_worker_cli(tmp_path: Path, monkeypatch) -> None:
    """Verify eidos-factory metrics and serve-worker CLI contracts (CTR-FACTORY-CLI 0.7.0)."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    samples_file = tmp_path / "samples.json"
    samples = [
        {"ticket_id": i, "merged": (i <= 18), "wave_latency_seconds": 30.0, "total_tokens": 1000} for i in range(1, 21)
    ]
    samples_file.write_text(json.dumps(samples), encoding="utf-8")
    ok_metrics = runner.invoke(app, ["metrics", "--input", str(samples_file), "--current-concurrency", "5", "--json"])
    assert ok_metrics.exit_code == 0
    parsed = json.loads(ok_metrics.output)
    assert parsed["action"] == "promote" and parsed["recommended_concurrency"] == 25

    bad_samples_file = tmp_path / "bad.json"
    bad_samples_file.write_text(
        json.dumps([{"ticket_id": i, "merged": (i <= 5)} for i in range(1, 21)]), encoding="utf-8"
    )
    rb_metrics = runner.invoke(
        app,
        ["metrics", "--input", str(bad_samples_file), "--current-concurrency", "100", "--fail-on-rollback"],
    )
    assert rb_metrics.exit_code == 2 and "rollback" in rb_metrics.output

    assert runner.invoke(app, ["metrics", "--input", str(tmp_path / "missing.json")]).exit_code == 1
    bad_shape = tmp_path / "obj.json"
    bad_shape.write_text('{"not": "list"}', encoding="utf-8")
    assert runner.invoke(app, ["metrics", "--input", str(bad_shape)]).exit_code == 1

    # serve-worker --dry-run prints queue topology + artifact_backend without connecting or leaking secret values
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-super-secret-value")
    dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--max-control-activities",
            "8",
            "--artifact-backend",
            "postgres",
            "--reviewer-provider",
            "openai",
            "--reviewer-model",
            "gpt-5",
            "--dry-run",
        ],
    )
    assert dry.exit_code == 0
    assert "sk-super-secret-value" not in dry.output
    topo = json.loads(dry.output)
    assert topo["control_queue"] == "eidos-factory"
    assert topo["max_control_activities"] == 8
    assert topo["artifact_backend"] == "postgres"
    assert topo["reviewer_provider"] == "openai" and topo["reviewer_model"] == "gpt-5"
    assert {"anthropic", "openai", "google"} <= set(topo["providers"])
    assert (
        runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--max-control-activities", "0", "--dry-run"])
    ).exit_code == 1
    assert (
        runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--reviewer-provider", "nope", "--dry-run"])
    ).exit_code == 1

    # serve-worker rejects provider apiKeyEnv colliding with control-plane secret env vars
    bad_cfg = tmp_path / "bad_factory.yaml"
    bad_cfg.write_text(
        'schemaVersion: "0.1"\nname: t\nrepositories:\n  - owner: o\n    name: r\n'
        "workerDefaults:\n  harness: goose\n  runner: r\n"
        "x-eidos:\n  providers:\n    openai:\n      apiKeyEnv: GITHUB_TOKEN\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-secret")
    coll_res = runner.invoke(
        app, ["serve-worker", "--config", str(bad_cfg), "--repo", str(tmp_path), "--reviewer-model", "gpt-5"]
    )
    assert coll_res.exit_code == 1 and "control-plane" in " ".join(coll_res.output.split()).lower()

    # serve-worker fails closed on missing reviewer model, repo, DB, API keys, and forge token
    r_no_rev = runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path)])
    assert r_no_rev.exit_code == 1 and "--reviewer-model" in r_no_rev.output

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert (
        runner.invoke(
            app,
            ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path / "nope"), "--reviewer-model", "gpt-5"],
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(
            app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path), "--reviewer-model", "gpt-5"]
        ).exit_code
        == 1
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r_key = runner.invoke(
        app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path), "--reviewer-model", "gpt-5"]
    )
    assert r_key.exit_code == 1 and "ANTHROPIC_API_KEY" in r_key.output
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    r_tok = runner.invoke(
        app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path), "--reviewer-model", "gpt-5"]
    )
    assert r_tok.exit_code == 1 and "GITHUB_TOKEN" in r_tok.output


def test_serve_worker_runtime_wiring_and_db_upgrade_redaction(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-worker wires Postgres/Filesystem artifact stores, repo_id, and cleanup, and db-upgrade redacts passwords."""
    import factory_core.db as factory_db
    import worker as workflows_pkg
    from factory_core.db import RepoRecord
    from worker import PatchArtifactStore, PostgresPatchArtifactStore

    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-tok")

    (tmp_path / "eidos").mkdir()
    disposed = {"count": 0}
    captured_executors: list[Any] = []
    registered = {"repo": True}

    class _FakeEngine:
        async def dispose(self) -> None:
            disposed["count"] += 1

    class _FakeStore:
        def __init__(self, engine: object) -> None:
            assert isinstance(engine, _FakeEngine)

        async def get_repo_by_forge_slug(self, forge: str, slug: str) -> RepoRecord | None:
            if not registered["repo"]:
                return None
            return RepoRecord(id=7, slug=slug, forge="github", default_branch="main")

    async def _fake_run_workers(
        temporal_cfg: Any, *, providers: Any, activities: Any, max_control_activities: int
    ) -> None:
        captured_executors.append(activities._stage_executor)
        assert max_control_activities == 32

    monkeypatch.setattr(factory_db, "create_postgres_engine", lambda dsn, **kw: _FakeEngine())
    monkeypatch.setattr(factory_db, "PostgresFactoryStateStore", _FakeStore)
    monkeypatch.setattr(workflows_pkg, "run_workers", _fake_run_workers)

    # Unregistered repository fails closed and still disposes engine
    registered["repo"] = False
    unreg = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--repo",
            str(tmp_path),
            "--reviewer-model",
            "gpt-5",
            "--artifact-dir",
            str(tmp_path / "arts"),
        ],
    )
    assert unreg.exit_code == 1 and "not registered" in " ".join(unreg.output.split())
    assert disposed["count"] == 1

    # Postgres backend (default) and Filesystem backend both wire cleanly
    registered["repo"] = True
    for backend, expected_cls in (("postgres", PostgresPatchArtifactStore), ("filesystem", PatchArtifactStore)):
        res = runner.invoke(
            app,
            [
                "serve-worker",
                "--config",
                factory_yaml,
                "--repo",
                str(tmp_path),
                "--reviewer-model",
                "gpt-5",
                "--artifact-backend",
                backend,
                "--artifact-dir",
                str(tmp_path / "arts"),
            ],
        )
        assert res.exit_code == 0, res.output
        assert isinstance(captured_executors[-1]._artifact_store, expected_cls)
        assert captured_executors[-1]._expected_repo_id == 7
        assert captured_executors[-1]._index_service is not None
    assert disposed["count"] == 3

    # serve-worker --runner k8s dry-run, fail-closed validation, and runtime wiring WITHOUT host LLM API keys
    k8s_dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--runner",
            "k8s",
            "--k8s-namespace",
            "factory-prod",
            "--k8s-runtime-class",
            "gvisor",
            "--k8s-worker-secret",
            "eidos-factory-worker-secrets",
            "--k8s-repo-clone-url",
            "https://github.com/mchawa/eidos-factory.git",
            "--dry-run",
        ],
    )
    assert k8s_dry.exit_code == 0, k8s_dry.output
    k8s_topo = json.loads(k8s_dry.output)
    assert k8s_topo["runner"] == "k8s"
    assert k8s_topo["k8s"] == {
        "namespace": "factory-prod",
        "runtime_class_name": "gvisor",
        "worker_secret_name": "eidos-factory-worker-secrets",
        "repo_clone_url": "https://github.com/mchawa/eidos-factory.git",
    }

    bad_k8s_secret = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--runner",
            "k8s",
            "--k8s-worker-secret",
            "eidos-factory-control-secrets",
            "--dry-run",
        ],
    )
    assert bad_k8s_secret.exit_code == 1

    # In k8s mode, serve-worker must NOT require LLM API keys in the control-plane Pod environment.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from worker import KubernetesStageSandboxRunner

    k8s_run = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--repo",
            str(tmp_path),
            "--runner",
            "k8s",
            "--reviewer-model",
            "gpt-5",
        ],
    )
    assert k8s_run.exit_code == 0, k8s_run.output
    assert isinstance(captured_executors[-1]._sandbox_runner, KubernetesStageSandboxRunner)
    assert disposed["count"] == 4

    # db-upgrade redacts raw DSN, normalized DSN, encoded password, and URL-decoded password
    monkeypatch.setenv("DATABASE_URL", "postgresql://admin:p%40ss%2Fword@db.internal:5432/factory")

    def _boom_upgrade(revision: str = "head", *, database_url: str | None = None, sql: bool = False) -> None:
        raise RuntimeError(f"connection failed for {database_url} and raw password p@ss/word and encoded p%40ss%2Fword")

    monkeypatch.setattr(factory_db, "run_upgrade", _boom_upgrade)
    bad_up = runner.invoke(app, ["db-upgrade"])
    assert bad_up.exit_code == 1
    assert "p@ss/word" not in bad_up.output
    assert "p%40ss%2Fword" not in bad_up.output
    assert "db.internal" not in bad_up.output
    assert "[REDACTED]" in bad_up.output


def test_serve_console_api_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-console-api fails closed on invalid config, missing API token, missing DB URL, and bad repo path."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")

    assert runner.invoke(app, ["serve-console-api", "--config", str(tmp_path / "missing.yaml")]).exit_code == 1

    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    r_no_tok = runner.invoke(app, ["serve-console-api", "--config", factory_yaml])
    assert r_no_tok.exit_code == 1 and "FACTORY_API_TOKEN" in r_no_tok.output

    monkeypatch.setenv("FACTORY_API_TOKEN", "console-tok")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    r_no_db = runner.invoke(app, ["serve-console-api", "--config", factory_yaml])
    assert r_no_db.exit_code == 1 and "DATABASE_URL" in r_no_db.output

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r_bad_repo = runner.invoke(
        app,
        ["serve-console-api", "--config", factory_yaml, "--repo", str(tmp_path / "does-not-exist")],
    )
    assert r_bad_repo.exit_code == 1 and "Repository directory not found" in r_bad_repo.output


def test_serve_worker_holdout_wiring_and_k8s_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-worker holdout CLI/config wiring, dry-run output, outside-repo guard, and fail-closed k8s rejection."""
    repo_root = Path(__file__).resolve().parents[3]
    factory_yaml = str(repo_root / "factory.yaml")
    holdout_dir = tmp_path / "holdout-suite"
    holdout_dir.mkdir()
    target_repo = tmp_path / "target-repo"
    target_repo.mkdir()

    # 1. Partial holdout flags fail closed
    partial = runner.invoke(
        app,
        ["serve-worker", "--config", factory_yaml, "--holdout-dir", str(holdout_dir), "--dry-run"],
    )
    assert partial.exit_code == 1

    # 2. --runner k8s with holdout configured fails closed at startup (no Docker socket in K8s worker pod)
    k8s_holdout = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--runner",
            "k8s",
            "--holdout-dir",
            str(holdout_dir),
            "--holdout-command",
            "pytest",
            "--dry-run",
        ],
    )
    assert k8s_holdout.exit_code == 1
    assert "k8s" in k8s_holdout.output.lower()

    # 3. --runner local-docker --dry-run exposes holdout topology
    dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--runner",
            "local-docker",
            "--holdout-dir",
            str(holdout_dir),
            "--holdout-command",
            "pytest",
            "--holdout-command",
            "-q",
            "--holdout-timeout",
            "120",
            "--dry-run",
        ],
    )
    assert dry.exit_code == 0, dry.output
    topo = json.loads(dry.output)
    assert topo["holdout"]["suite_dir"] == str(holdout_dir)
    assert topo["holdout"]["command"] == ["pytest", "-q"]
    assert topo["holdout"]["timeout_seconds"] == 120

    # 4. Holdout directory inside target repo fails closed before connecting
    inside_holdout = target_repo / "nested-holdout"
    inside_holdout.mkdir()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GEMINI_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-test")
    inside_res = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--repo",
            str(target_repo),
            "--runner",
            "local-docker",
            "--reviewer-model",
            "gpt-5",
            "--holdout-dir",
            str(inside_holdout),
            "--holdout-command",
            "pytest",
        ],
    )
    assert inside_res.exit_code == 1
    assert "outside" in inside_res.output.lower()


def test_serve_commands_emit_friendly_error_when_optional_package_missing(monkeypatch) -> None:
    """Verify serve-* commands fail closed with clear workspace-package guidance on ModuleNotFoundError."""
    import builtins

    real_import = builtins.__import__

    def _missing_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith(
            (
                "intake",
                "console_api",
                "index_service",
                "worker",
            )
        ):
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _missing_import)
    for cmd, pkg in [
        (["serve-intake"], "eidos-factory-intake"),
        (["serve-console-api"], "eidos-factory-console-api"),
        (["serve-index"], "eidos-factory-index-service"),
        (["serve-worker"], "eidos-factory-worker"),
    ]:
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1
        assert pkg in res.output


def test_python_module_entrypoints_parse_cli_flags() -> None:
    """Verify python -m <service> entrypoints run via Typer and honor --help and --dry-run."""
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[3]
    for module_name, expected_flag in [
        ("intake", "--api-token-env"),
        ("index_service", "--eidos-binary"),
        ("console_api", "--index-service-url"),
        ("worker", "--dry-run"),
    ]:
        proc = subprocess.run(
            [sys.executable, "-m", module_name, "--help"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, f"python -m {module_name} --help failed: {proc.stderr}"
        assert expected_flag in proc.stdout

    dry = subprocess.run(
        [
            sys.executable,
            "-m",
            "worker",
            "--config",
            str(repo_root / "factory.yaml"),
            "--reviewer-model",
            "gpt-5",
            "--dry-run",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert "control_queue" in dry.stdout


def test_serve_worker_index_service_url_and_missing_local_index_warning(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-worker validates --index-service-url / INDEX_SERVICE_URL and wires HttpIndexBlastRadiusClient."""
    import builtins
    import json

    import factory_core.db as factory_db
    import worker as worker_pkg

    factory_yaml = tmp_path / "factory.yaml"
    factory_yaml.write_text(
        """schemaVersion: "0.1"
name: idx-worker-test
repositories:
  - forge: github
    owner: mchawa
    name: demo
workerDefaults:
  harness: goose
  runner: k8s-gvisor-small
  model: gpt-5
x-eidos:
  baseRef: origin/main
  providers:
    openai:
      apiKeyEnv: OPENAI_API_KEY
      maxConcurrentRuns: 2
""",
        encoding="utf-8",
    )
    (tmp_path / "eidos").mkdir()

    # 1. Invalid URLs (bad scheme, malformed IPv6, bad/out-of-range port, embedded creds, query/fragment) rejected on --dry-run
    for bad_idx_url in (
        "ftp://index:8081",
        "http://[::1",
        "http://user:pass@index:8081",
        "http://index:99999",
        "http://index:abc",
        "http://index:8081?token=leak",
        "http://index:8081#frag",
        "http://bad host:8081",
    ):
        bad_url = runner.invoke(
            app,
            [
                "serve-worker",
                "--config",
                str(factory_yaml),
                "--index-service-url",
                bad_idx_url,
                "--dry-run",
            ],
        )
        assert bad_url.exit_code == 1, f"Expected exit 1 for {bad_idx_url}, got {bad_url.exit_code}: {bad_url.output}"
        assert "user:pass" not in bad_url.output

    # 1b. Custom --api-token-env collides with provider apiKeyEnv when --index-service-url is configured
    colliding = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            str(factory_yaml),
            "--index-service-url",
            "http://index-service:8081",
            "--api-token-env",
            "OPENAI_API_KEY",
            "--dry-run",
        ],
    )
    assert colliding.exit_code == 1
    assert "must not reference a control-plane secret" in " ".join(colliding.output.split())

    # 2. Valid INDEX_SERVICE_URL surfaces in --dry-run JSON without requiring FACTORY_API_TOKEN
    monkeypatch.setenv("INDEX_SERVICE_URL", "http://index-service:8081/")
    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    dry_res = runner.invoke(app, ["serve-worker", "--config", str(factory_yaml), "--dry-run"])
    assert dry_res.exit_code == 0, dry_res.output
    assert json.loads(dry_res.output)["index_service_url"] == "http://index-service:8081"

    # 3. Live start with INDEX_SERVICE_URL fails closed without FACTORY_API_TOKEN
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/f")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    no_tok = runner.invoke(
        app,
        ["serve-worker", "--config", str(factory_yaml), "--repo", str(tmp_path)],
    )
    assert no_tok.exit_code == 1
    assert "FACTORY_API_TOKEN" in no_tok.output

    # 4. Live start with FACTORY_API_TOKEN (and explicit --index-service-url + --api-token-env) wires HttpIndexBlastRadiusClient
    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-worker-idx")
    captured_index_clients: list[Any] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            return None

    class _FakeStore:
        def __init__(self, engine: Any) -> None:
            pass

        async def get_repo_by_forge_slug(self, forge: str, slug: str) -> Any:
            from types import SimpleNamespace

            return SimpleNamespace(id=1, forge=forge, slug=slug)

    class _CaptureExecutor:
        def __init__(self, **kwargs: Any) -> None:
            captured_index_clients.append(kwargs["index_service"])

    async def _noop_run_workers(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(factory_db, "create_postgres_engine", lambda dsn, **kw: _FakeEngine())
    monkeypatch.setattr(factory_db, "PostgresFactoryStateStore", _FakeStore)
    monkeypatch.setattr(worker_pkg, "FactoryStageExecutor", _CaptureExecutor)
    monkeypatch.setattr(worker_pkg, "run_workers", _noop_run_workers)

    real_import = builtins.__import__

    def _hide_index_service(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "index_service" or name.startswith("index_service."):
            raise ModuleNotFoundError("No module named 'index_service'", name="index_service")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _hide_index_service)

    ok_http = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            str(factory_yaml),
            "--repo",
            str(tmp_path),
            "--index-service-url",
            "http://index-service:8081",
            "--api-token-env",
            "CUSTOM_IDX_TOKEN",
        ],
    )
    assert ok_http.exit_code == 1 and "CUSTOM_IDX_TOKEN" in ok_http.output

    monkeypatch.setenv("CUSTOM_IDX_TOKEN", "custom-sec")
    ok_http = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            str(factory_yaml),
            "--repo",
            str(tmp_path),
            "--index-service-url",
            "http://index-service:8081",
            "--api-token-env",
            "CUSTOM_IDX_TOKEN",
        ],
    )
    assert ok_http.exit_code == 0, ok_http.output
    assert isinstance(captured_index_clients[-1], worker_pkg.HttpIndexBlastRadiusClient)

    # 5. Without INDEX_SERVICE_URL and without index_service, warns explicitly and passes index_service=None
    monkeypatch.delenv("INDEX_SERVICE_URL", raising=False)
    warn_res = runner.invoke(
        app,
        ["serve-worker", "--config", str(factory_yaml), "--repo", str(tmp_path)],
    )
    assert warn_res.exit_code == 0, warn_res.output
    assert "k-hop blast-radius lock expansion is disabled" in warn_res.output
    assert captured_index_clients[-1] is None
