"""Tests for the eidos-factory Typer CLI."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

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
        "    ws = pathlib.Path(args[args.index('--volume') + 1].split(':', 1)[0])\n"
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
