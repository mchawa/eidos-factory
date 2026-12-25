"""Tests for the eidos-factory Typer CLI."""

from __future__ import annotations

import json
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
