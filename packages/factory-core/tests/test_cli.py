"""Tests for the PostgreSQL-primary eidos-factory Typer CLI."""

from __future__ import annotations

import builtins
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from factory_core.cli import app
from factory_core.version import __version__

runner = CliRunner()


def test_version_and_info() -> None:
    """Exercise --version and info (table + JSON) reporting config_backend=postgresql."""
    res_ver = runner.invoke(app, ["--version"])
    assert res_ver.exit_code == 0
    assert __version__ in res_ver.output

    res_info_json = runner.invoke(app, ["info", "--json"])
    assert res_info_json.exit_code == 0
    payload = json.loads(res_info_json.output)
    assert payload["name"] == "eidos-factory"
    assert payload["config_backend"] == "postgresql"
    assert payload["default_harness"] == "goose"
    assert payload["spec_approval_mode"] == "single_pr_hash_verified"

    res_info_table = runner.invoke(app, ["info"])
    assert res_info_table.exit_code == 0
    assert "postgresql" in res_info_table.output


def test_retired_commands_removed() -> None:
    """Verify retired config validate/show, register-repo, and run commands are gone."""
    for retired in (["config", "validate"], ["config", "show"], ["register-repo"], ["run", "--prompt", "hi"]):
        res = runner.invoke(app, retired)
        assert res.exit_code == 2


def test_spec_hash_command(tmp_path: Path) -> None:
    """Exercise eidos-factory spec-hash computation, --verify match/mismatch, and error paths."""
    delta_file = tmp_path / "dlt.md"
    delta_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\nstatus: in_review\n"
        "mutations:\n  - operation: add\n    target: CMP-A\n---\n# Delta\n",
        encoding="utf-8",
    )

    res_hash = runner.invoke(app, ["spec-hash", str(delta_file)])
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

    bad_delta = tmp_path / "bad.md"
    bad_delta.write_text("# missing delimiters\n", encoding="utf-8")
    assert runner.invoke(app, ["spec-hash", str(bad_delta)]).exit_code == 1

    binary_delta = tmp_path / "binary.md"
    binary_delta.write_bytes(b"\xff\xfe\x00\x01")
    assert runner.invoke(app, ["spec-hash", str(binary_delta)]).exit_code == 1


def test_serve_commands_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Verify serve-intake, serve-console-api, and serve-index fail closed on missing token, DSN, or repo."""
    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert "FACTORY_API_TOKEN" in runner.invoke(app, ["serve-intake"]).output
    assert runner.invoke(app, ["serve-intake"]).exit_code == 1
    assert runner.invoke(app, ["serve-console-api"]).exit_code == 1

    monkeypatch.setenv("FACTORY_API_TOKEN", "   ")
    assert runner.invoke(app, ["serve-intake"]).exit_code == 1
    assert runner.invoke(app, ["serve-index", "--repo", str(tmp_path)]).exit_code == 1

    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-ok")
    r_intake_db = runner.invoke(app, ["serve-intake"])
    assert r_intake_db.exit_code == 1 and "DATABASE_URL" in r_intake_db.output
    r_console_db = runner.invoke(app, ["serve-console-api"])
    assert r_console_db.exit_code == 1 and "DATABASE_URL" in r_console_db.output

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r_bad_repo = runner.invoke(app, ["serve-console-api", "--repo", str(tmp_path / "does-not-exist")])
    assert r_bad_repo.exit_code == 1 and "Repository directory not found" in r_bad_repo.output
    r_idx_missing = runner.invoke(app, ["serve-index", "--repo", str(tmp_path / "missing")])
    assert r_idx_missing.exit_code == 1 and "not found" in r_idx_missing.output


def test_metrics_and_serve_worker_cli(tmp_path: Path, monkeypatch) -> None:
    """Verify eidos-factory metrics and env-driven serve-worker --dry-run / fail-closed checks."""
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

    # serve-worker --dry-run works purely from env vars without DB or factory.yaml
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.internal:7233")
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "prod")
    dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--max-control-activities",
            "8",
            "--artifact-backend",
            "postgres",
            "--reviewer-provider",
            "openai",
            "--reviewer-model",
            "gpt-5",
            "--index-service-url",
            "http://index-service:8081",
            "--dry-run",
        ],
    )
    assert dry.exit_code == 0, dry.output
    topo = json.loads(dry.output)
    assert topo["config_backend"] == "postgresql"
    assert topo["temporal_address"] == "temporal.internal:7233"
    assert topo["temporal_namespace"] == "prod"
    assert topo["max_control_activities"] == 8
    assert topo["index_service_url"] == "http://index-service:8081"

    assert runner.invoke(app, ["serve-worker", "--max-control-activities", "0", "--dry-run"]).exit_code == 1
    assert runner.invoke(app, ["serve-worker", "--holdout-dir", str(tmp_path), "--dry-run"]).exit_code == 1
    assert (
        runner.invoke(
            app,
            [
                "serve-worker",
                "--runner",
                "k8s",
                "--holdout-dir",
                str(tmp_path),
                "--holdout-command",
                "pytest",
                "--dry-run",
            ],
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(
            app,
            ["serve-worker", "--runner", "k8s", "--k8s-worker-secret", "eidos-factory-control-secrets", "--dry-run"],
        ).exit_code
        == 1
    )
    assert runner.invoke(app, ["serve-worker", "--index-service-url", "ftp://bad", "--dry-run"]).exit_code == 1

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert runner.invoke(app, ["serve-worker", "--repo", str(tmp_path / "nope")]).exit_code == 1
    assert runner.invoke(app, ["serve-worker", "--repo", str(tmp_path)]).exit_code == 1
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    assert (
        runner.invoke(
            app, ["serve-worker", "--repo", str(tmp_path), "--index-service-url", "http://index:8081"]
        ).exit_code
        == 1
    )


def test_db_upgrade_redacts_secrets(monkeypatch) -> None:
    """Verify db-upgrade redacts raw DSN, normalized DSN, encoded and decoded passwords on failure."""
    import factory_core.db as factory_db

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


def test_serve_commands_emit_friendly_error_when_optional_package_missing(monkeypatch) -> None:
    """Verify serve-* commands fail closed with clear workspace-package guidance on ModuleNotFoundError."""
    real_import = builtins.__import__

    def _missing_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith(("intake", "console_api", "index_service", "worker")):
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
    repo_root = Path(__file__).resolve().parents[3]
    help_env = {
        k: v for k, v in os.environ.items() if k not in {"FORCE_COLOR", "CLICOLOR_FORCE", "RICH_FORCE_TERMINAL"}
    }
    help_env.update({"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "160"})
    ansi_re = re.compile(r"\x1b\[[0-9;:?]*[ -/]*[@-~]")
    for module_name, expected_flag in [
        ("intake", "--api-token-env"),
        ("index_service", "--eidos-binary"),
        ("console_api", "--index-service-url"),
        ("worker", "--dry-run"),
    ]:
        proc = subprocess.run(
            [sys.executable, "-m", module_name, "--help"],
            cwd=repo_root,
            env=help_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, f"python -m {module_name} --help failed: {proc.stderr}"
        clean_stdout = ansi_re.sub("", proc.stdout)
        assert expected_flag in clean_stdout

    dry = subprocess.run(
        [sys.executable, "-m", "worker", "--reviewer-model", "gpt-5", "--dry-run"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert json.loads(dry.stdout)["config_backend"] == "postgresql"


def test_build_index_snapshot_cli(tmp_path: Path, monkeypatch: Any) -> None:
    """Cover build-index-snapshot fail-closed checks and successful --json / table output."""
    from index_service import IndexSnapshotBuilder, SnapshotManifest

    # Missing both --repo and --repo-clone-url fails closed
    r_missing_src = runner.invoke(app, ["build-index-snapshot"])
    assert r_missing_src.exit_code == 1
    assert "--repo" in r_missing_src.output

    # Nonexistent --repo dir fails closed
    r_missing_dir = runner.invoke(app, ["build-index-snapshot", "--repo", str(tmp_path / "nope")])
    assert r_missing_dir.exit_code == 1
    assert "Repository directory not found" in r_missing_dir.output

    # Missing optional index_service package emits friendly error
    real_import = builtins.__import__

    def _missing_index_pkg(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("index_service"):
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _missing_index_pkg)
    r_no_pkg = runner.invoke(app, ["build-index-snapshot", "--repo", str(tmp_path)])
    assert r_no_pkg.exit_code == 1
    assert "eidos-factory-index-service" in r_no_pkg.output
    monkeypatch.undo()

    # Invalid builder parameter fails cleanly
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    r_bad_depth = runner.invoke(
        app,
        [
            "build-index-snapshot",
            "--repo",
            str(repo_dir),
            "--snapshot-dir",
            str(tmp_path / "snaps"),
            "--history-depth",
            "0",
        ],
    )
    assert r_bad_depth.exit_code == 1

    # Successful --json and table output with mocked build_snapshot_sync and EIDOS_SEMANTIC_MODEL_DIR
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    monkeypatch.setenv("EIDOS_SEMANTIC_MODEL_DIR", str(model_dir))
    captured: dict[str, Any] = {}
    manifest = SnapshotManifest(
        repo_id=3,
        commit_sha="a" * 40,
        schema_version="v1",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256="b" * 64,
        uncompressed_bytes=4096,
        wire_sha256_zstd="c" * 64,
        wire_bytes_zstd=1024,
        wire_sha256_gzip="d" * 64,
        wire_bytes_gzip=1536,
        has_embeddings=True,
        built_at="2026-12-26T00:00:00+00:00",
    )

    def _fake_build_sync(
        self: IndexSnapshotBuilder,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
    ) -> SnapshotManifest:
        captured["repo_id"] = repo_id
        captured["sha"] = sha
        captured["branch"] = branch
        captured["model_dir"] = self.model_dir
        return manifest

    monkeypatch.setattr(IndexSnapshotBuilder, "build_snapshot_sync", _fake_build_sync)

    res_json = runner.invoke(
        app,
        [
            "build-index-snapshot",
            "--repo",
            str(repo_dir),
            "--repo-id",
            "3",
            "--repo-slug",
            "acme/demo",
            "--default-branch",
            "main",
            "--sha",
            "a" * 40,
            "--snapshot-dir",
            str(tmp_path / "snaps"),
            "--json",
        ],
    )
    assert res_json.exit_code == 0, res_json.output
    parsed = json.loads(res_json.output)
    assert parsed["repo_id"] == 3
    assert parsed["commit_sha"] == "a" * 40
    assert parsed["wire_bytes_zstd"] == 1024
    assert captured["model_dir"] == model_dir.resolve()
    assert captured["sha"] == "a" * 40

    res_table = runner.invoke(
        app,
        [
            "build-index-snapshot",
            "--repo",
            str(repo_dir),
            "--repo-id",
            "3",
            "--snapshot-dir",
            str(tmp_path / "snaps"),
        ],
    )
    assert res_table.exit_code == 0, res_table.output
    assert "Eidos Index Snapshot Built" in res_table.output
    assert "1024" in res_table.output


def test_serve_index_cli_fail_closed_and_wiring(tmp_path: Path, monkeypatch: Any) -> None:
    """Cover serve-index fail-closed checks (token, repos-config, repo dir, bounds) and happy uvicorn wiring."""
    import uvicorn

    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    r_no_tok = runner.invoke(app, ["serve-index"])
    assert r_no_tok.exit_code == 1 and "FACTORY_API_TOKEN" in r_no_tok.output

    monkeypatch.setenv("FACTORY_API_TOKEN", "idx-admin-tok")

    # Missing --repo directory
    r_bad_repo = runner.invoke(app, ["serve-index", "--repo", str(tmp_path / "missing")])
    assert r_bad_repo.exit_code == 1 and "Repository directory not found" in r_bad_repo.output

    # Missing --repos-config file
    r_missing_cfg = runner.invoke(app, ["serve-index", "--repos-config", str(tmp_path / "missing.json")])
    assert r_missing_cfg.exit_code == 1 and "Repos config file not found" in r_missing_cfg.output

    # Invalid --repos-config contents
    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text("[1, 2, 3]", encoding="utf-8")
    r_invalid_cfg = runner.invoke(app, ["serve-index", "--repos-config", str(bad_cfg)])
    assert r_invalid_cfg.exit_code == 1 and "Invalid --repos-config" in r_invalid_cfg.output

    # Invalid single-repo flags (ftp clone URL rejected for github forge)
    r_bad_flags = runner.invoke(
        app,
        ["serve-index", "--forge", "github", "--repo-clone-url", "ftp://bad.example/repo.git"],
    )
    assert r_bad_flags.exit_code == 1 and "Invalid repository flags" in r_bad_flags.output

    # Invalid builder bounds (--history-depth 0)
    r_bad_bounds = runner.invoke(
        app,
        ["serve-index", "--snapshot-dir", str(tmp_path / "snaps"), "--history-depth", "0"],
    )
    assert r_bad_bounds.exit_code == 1

    # Valid --repos-config + --repo + EIDOS_SEMANTIC_MODEL_DIR wired into uvicorn.run
    valid_cfg = tmp_path / "repos.json"
    valid_cfg.write_text(
        json.dumps(
            {
                "enable_embeddings": False,
                "history_depth": 200,
                "max_snapshots": 4,
                "poll_interval_seconds": 30,
                "repos": [
                    {
                        "repo_id": 10,
                        "slug": "acme/one",
                        "forge": "github",
                        "default_branch": "main",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    local_repo = tmp_path / "local_repo"
    local_repo.mkdir()
    model_dir = tmp_path / "embed_models"
    model_dir.mkdir()
    monkeypatch.setenv("EIDOS_SEMANTIC_MODEL_DIR", str(model_dir))

    uvicorn_calls: list[tuple[Any, str, int]] = []

    def _fake_uvicorn_run(asgi_app: Any, *, host: str = "127.0.0.1", port: int = 8081, **_kwargs: Any) -> None:
        uvicorn_calls.append((asgi_app, host, port))

    monkeypatch.setattr(uvicorn, "run", _fake_uvicorn_run)
    r_ok = runner.invoke(
        app,
        [
            "serve-index",
            "--repos-config",
            str(valid_cfg),
            "--repo",
            str(local_repo),
            "--repo-id",
            "11",
            "--snapshot-dir",
            str(tmp_path / "snaps_ok"),
            "--host",
            "127.0.0.1",
            "--port",
            "9091",
        ],
    )
    assert r_ok.exit_code == 0, r_ok.output
    assert len(uvicorn_calls) == 1
    assert uvicorn_calls[0][1:] == ("127.0.0.1", 9091)

    # Finding #11: serve-index rejects identical --read-token-env / --api-token-env name or identical token value
    r_same_name = runner.invoke(
        app,
        ["serve-index", "--api-token-env", "FACTORY_API_TOKEN", "--read-token-env", "factory_api_token"],
    )
    assert r_same_name.exit_code == 1 and "must not match" in r_same_name.output

    monkeypatch.setenv("INDEX_READ_TOKEN", "idx-admin-tok")
    r_same_val = runner.invoke(app, ["serve-index"])
    assert r_same_val.exit_code == 1 and "identical token value" in r_same_val.output
    monkeypatch.delenv("INDEX_READ_TOKEN", raising=False)


def test_serve_worker_and_console_api_index_only_checks(tmp_path: Path, monkeypatch: Any) -> None:
    """Cover serve-worker --index-read-token-env rejection, k8s dry-run, serve-console-api --mode index-only, and intake/db checks."""
    import uvicorn

    import console_api
    import factory_core.db as factory_db

    # 1. serve-worker rejects FACTORY_API_TOKEN, FORBIDDEN_SANDBOX_ENV_KEYS, prefixes, and custom --api-token-env
    for bad_read_env in ("FACTORY_API_TOKEN", "DATABASE_URL", "GITHUB_TOKEN", "GITLAB_TOKEN", "LD_PRELOAD"):
        r_bad_tok_env = runner.invoke(
            app,
            ["serve-worker", "--index-read-token-env", bad_read_env, "--dry-run"],
        )
        assert r_bad_tok_env.exit_code == 1, (bad_read_env, r_bad_tok_env.output)

    r_same_api_env = runner.invoke(
        app,
        [
            "serve-worker",
            "--api-token-env",
            "CUSTOM_ADMIN_TOKEN",
            "--index-read-token-env",
            "CUSTOM_ADMIN_TOKEN",
            "--dry-run",
        ],
    )
    assert r_same_api_env.exit_code == 1

    # k8s --dry-run with valid --k8s-index-read-secret and --index-service-url
    r_k8s_dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--runner",
            "k8s",
            "--index-service-url",
            "http://index-service:8081",
            "--k8s-index-read-secret",
            "eidos-index-read-secret",
            "--dry-run",
        ],
    )
    assert r_k8s_dry.exit_code == 0, r_k8s_dry.output
    k8s_topo = json.loads(r_k8s_dry.output)
    assert k8s_topo["k8s"]["index_read_secret_name"] == "eidos-index-read-secret"
    assert k8s_topo["index_read_token_env"] == "INDEX_READ_TOKEN"

    # 2. serve-console-api --mode index-only fail-closed checks
    monkeypatch.delenv("FACTORY_API_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("INDEX_SERVICE_URL", raising=False)

    r_ca_no_tok = runner.invoke(app, ["serve-console-api", "--mode", "index-only"])
    assert r_ca_no_tok.exit_code == 1 and "FACTORY_API_TOKEN" in r_ca_no_tok.output

    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-ca")
    r_ca_no_db = runner.invoke(app, ["serve-console-api", "--mode", "index-only"])
    assert r_ca_no_db.exit_code == 1 and "DATABASE_URL" in r_ca_no_db.output

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r_ca_bad_url = runner.invoke(
        app,
        ["serve-console-api", "--mode", "index-only", "--index-service-url", "ftp://bad-index"],
    )
    assert r_ca_bad_url.exit_code == 1

    r_ca_bad_repo = runner.invoke(
        app,
        ["serve-console-api", "--mode", "index-only", "--repo", str(tmp_path / "missing-repo")],
    )
    assert r_ca_bad_repo.exit_code == 1 and "Repository directory not found" in r_ca_bad_repo.output

    # serve-intake invalid --index-service-url also fails closed
    r_intake_bad_url = runner.invoke(app, ["serve-intake", "--index-service-url", "ftp://bad-index"])
    assert r_intake_bad_url.exit_code == 1

    # serve-console-api --mode index-only happy wiring without Temporal or live Postgres
    class _FakeEngine:
        def __init__(self) -> None:
            self.disposed = False

        async def dispose(self) -> None:
            self.disposed = True

    fake_engine = _FakeEngine()
    wired: dict[str, Any] = {}

    class _FakeStore:
        def __init__(self, engine: Any) -> None:
            self.engine = engine

        async def get_factory_settings(self) -> None:
            return None

    async def _fake_seed(store: Any, **kwargs: Any) -> None:
        wired["seed_kwargs"] = kwargs

    def _fake_create_app(**kwargs: Any) -> object:
        wired["app_kwargs"] = kwargs
        return object()

    async def _fake_serve(self: Any, sockets: Any = None) -> None:
        wired["served"] = True

    monkeypatch.setattr(factory_db, "create_postgres_engine", lambda _url: fake_engine)
    monkeypatch.setattr(factory_db, "PostgresFactoryStateStore", _FakeStore)
    monkeypatch.setattr(factory_db, "seed_factory_defaults", _fake_seed)
    monkeypatch.setattr(console_api, "create_console_api_app", _fake_create_app)
    monkeypatch.setattr(uvicorn.Server, "serve", _fake_serve)

    r_ca_ok = runner.invoke(
        app,
        [
            "serve-console-api",
            "--mode",
            "index-only",
            "--index-service-url",
            "http://index-service:8081",
        ],
    )
    assert r_ca_ok.exit_code == 0, r_ca_ok.output
    assert wired["served"] is True
    assert fake_engine.disposed is True
    assert wired["seed_kwargs"]["deployment_mode"] == "index_only"
    assert wired["app_kwargs"]["default_deployment_mode"] == "index_only"
    assert isinstance(wired["app_kwargs"]["controller"], console_api.IndexOnlyConsoleController)
    assert isinstance(wired["app_kwargs"]["index_admin_client"], console_api.HttpIndexAdminClient)
    assert isinstance(wired["app_kwargs"]["blast_radius_client"], console_api.HttpBlastRadiusClient)

    # 3. Bonus edge coverage: metrics non-object item and db-upgrade missing DATABASE_URL
    bad_item = tmp_path / "bad_item.json"
    bad_item.write_text("[123]", encoding="utf-8")
    assert runner.invoke(app, ["metrics", "--input", str(bad_item)]).exit_code == 1

    monkeypatch.delenv("DATABASE_URL", raising=False)
    r_db_missing = runner.invoke(app, ["db-upgrade"])
    assert r_db_missing.exit_code == 1 and "DATABASE_URL" in r_db_missing.output
