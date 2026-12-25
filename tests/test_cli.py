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

from eidos_factory import __version__
from eidos_factory.cli import app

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
    repo_root = Path(__file__).resolve().parents[1]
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
    repo_root = Path(__file__).resolve().parents[1]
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

    repo_root = Path(__file__).resolve().parents[1]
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
    repo_root = Path(__file__).resolve().parents[1]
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
    repo_root = Path(__file__).resolve().parents[1]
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
    """Verify serve-intake queries repos table via SQLModel and exits 1 if configured forge/slug is unregistered."""
    import sqlmodel.ext.asyncio.session as sm_async

    import eidos_factory.db as factory_db

    repo_root = Path(__file__).resolve().parents[1]
    factory_yaml = str(repo_root / "factory.yaml")
    monkeypatch.setenv("FACTORY_API_TOKEN", "tok-ok")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "wh-secret")

    from sqlalchemy.dialects import postgresql

    closed = {"engine": False}
    seen_queries: list[tuple[str, dict[str, object]]] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            closed["engine"] = True

    class _FakeResult:
        def first(self) -> None:
            return None

    class _FakeSession:
        def __init__(self, engine: object, *, expire_on_commit: bool = False) -> None:
            assert isinstance(engine, _FakeEngine)

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def exec(self, stmt: Any) -> _FakeResult:
            compiled = stmt.compile(dialect=postgresql.dialect())
            seen_queries.append((str(compiled), dict(compiled.params or {})))
            return _FakeResult()

    def _fake_create_engine(dsn: str, **kwargs: object) -> _FakeEngine:
        assert dsn == "postgresql://u:p@localhost/db"
        return _FakeEngine()

    monkeypatch.setattr(factory_db, "create_postgres_engine", _fake_create_engine)
    monkeypatch.setattr(sm_async, "AsyncSession", _FakeSession)
    res = runner.invoke(app, ["serve-intake", "--config", factory_yaml])
    assert res.exit_code == 1 and "not registered in repos table" in " ".join(res.output.split())
    assert closed["engine"] is True
    assert seen_queries
    sql_text, sql_params = seen_queries[0]
    assert "FROM repos" in sql_text and "lower(repos.slug)" in sql_text
    assert sql_params["forge_1"] == "github" and sql_params["lower_1"] == "mchawa/eidos-factory"


def test_metrics_and_serve_worker_cli(tmp_path: Path, monkeypatch) -> None:
    """Verify eidos-factory metrics and serve-worker CLI contracts (CTR-FACTORY-CLI 0.6.1)."""
    import json

    repo_root = Path(__file__).resolve().parents[1]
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

    # serve-worker --dry-run prints queue topology without connecting or leaking secret values
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-super-secret-value")
    dry = runner.invoke(
        app,
        [
            "serve-worker",
            "--config",
            factory_yaml,
            "--max-control-activities",
            "8",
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
    coll_res = runner.invoke(app, ["serve-worker", "--config", str(bad_cfg), "--repo", str(tmp_path)])
    assert coll_res.exit_code == 1 and "control-plane" in " ".join(coll_res.output.split()).lower()

    # serve-worker fails closed on missing DB/API keys/repo
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert (
        runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path / "nope")]).exit_code == 1
    )
    assert runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path)]).exit_code == 1
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    r_key = runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path)])
    assert r_key.exit_code == 1 and "ANTHROPIC_API_KEY" in r_key.output
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    r_tok = runner.invoke(app, ["serve-worker", "--config", factory_yaml, "--repo", str(tmp_path)])
    assert r_tok.exit_code == 1 and "GITHUB_TOKEN" in r_tok.output
