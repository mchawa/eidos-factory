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
