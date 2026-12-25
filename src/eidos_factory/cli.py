"""Command-line interface for eidos-factory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from eidos_factory import __version__
from eidos_factory.config import FactoryConfigError, load_factory_config

console = Console()

app = typer.Typer(
    name="eidos-factory",
    help="High-concurrency software factory control plane for Eidos living specifications.",
    no_args_is_help=True,
)
config_app = typer.Typer(
    name="config",
    help="Validate and inspect factory.yaml (Open Factory Spec v0.1 + x-eidos).",
    no_args_is_help=True,
)
app.add_typer(config_app, name="config", rich_help_panel="Configuration")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"eidos-factory {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True, help="Show version and exit."),
    ] = None,
) -> None:
    """Eidos Factory control-plane CLI."""


@app.command(rich_help_panel="Setup & Workspace")
def info(
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Display eidos-factory version and control-plane profile."""
    payload = {
        "name": "eidos-factory",
        "version": __version__,
        "config_schema_version": "0.1",
        "spec_approval_mode": "single_pr_hash_verified",
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
        return
    table = Table(title="eidos-factory")
    table.add_column("Field", style="cyan")
    table.add_column("Value")
    for key, value in payload.items():
        table.add_row(key, str(value))
    console.print(table)


@config_app.command("validate")
def config_validate(
    path: Annotated[Path, typer.Argument(help="Path to factory.yaml.")] = Path("factory.yaml"),
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON validation output.")] = False,
) -> None:
    """Validate factory.yaml against Open Factory Spec v0.1 and x-eidos rules."""
    try:
        cfg = load_factory_config(path)
    except FactoryConfigError as exc:
        if as_json:
            typer.echo(json.dumps({"valid": False, "path": str(path), "error": str(exc)}))
        else:
            console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(
            json.dumps({"valid": True, "path": str(path), "name": cfg.name, "repositories": len(cfg.repositories)})
        )
        return
    console.print(f"[green]Valid[/green] factory configuration: {cfg.name} ({len(cfg.repositories)} repo(s))")


@config_app.command("show")
def config_show(
    path: Annotated[Path, typer.Argument(help="Path to factory.yaml.")] = Path("factory.yaml"),
) -> None:
    """Render parsed factory.yaml as JSON."""
    try:
        cfg = load_factory_config(path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(cfg.model_dump(by_alias=True, mode="json"), indent=2))


if __name__ == "__main__":  # pragma: no cover
    app()
