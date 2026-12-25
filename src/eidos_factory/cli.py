"""Command-line interface for eidos-factory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.table import Table

from eidos_factory import __version__
from eidos_factory.adapters import AdapterRequest, GooseAdapter
from eidos_factory.config import FactoryConfigError, load_factory_config
from eidos_factory.gatekeeper import (
    DEFAULT_HASH_SECTIONS,
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_patch_paths,
    find_protected_path_violations,
)
from eidos_factory.runner import DockerRunConfig, LocalDockerRunner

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
        "default_harness": "goose",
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


@app.command(name="run", rich_help_panel="Execution")
def run_ticket(
    prompt: Annotated[str | None, typer.Option("--prompt", "-t", help="Task prompt for Goose.")] = None,
    prompt_file: Annotated[Path | None, typer.Option("--prompt-file", help="Read task prompt from file.")] = None,
    repo: Annotated[Path, typer.Option("--repo", help="Target Git repository path.")] = Path("."),
    config_path: Annotated[Path, typer.Option("--config", "-c", help="Path to factory.yaml.")] = Path("factory.yaml"),
    provider: Annotated[str, typer.Option("--provider", help="Configured provider key in x-eidos.providers.")] = (
        "anthropic"
    ),
    model: Annotated[str, typer.Option("--model", help="Model identifier passed to Goose.")] = "claude-sonnet-4-6",
    mode: Annotated[Literal["cli", "acp"], typer.Option("--mode", help="Goose transport mode: cli or acp.")] = "cli",
    base_ref: Annotated[str | None, typer.Option("--base-ref", help="Override x-eidos.baseRef.")] = None,
    image: Annotated[str | None, typer.Option("--image", help="Override x-eidos.runners.prebakedImage.")] = None,
    artifact_dir: Annotated[Path | None, typer.Option("--artifact-dir", help="Directory for patch and logs.")] = None,
    read_only: Annotated[bool, typer.Option("--read-only", help="Run Goose in read-only approval mode.")] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print sanitized execution plan without running Docker.")
    ] = (False),
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Execute one task in an isolated local Docker sandbox using Goose and check protected paths."""
    if prompt_file is not None:
        try:
            resolved_prompt = prompt_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            console.print(f"[red]Error:[/red] Could not read prompt file '{prompt_file}': {exc}")
            raise typer.Exit(code=1) from exc
    else:
        resolved_prompt = prompt or ""
    if not resolved_prompt.strip():
        console.print("[red]Error:[/red] Provide a non-empty --prompt or --prompt-file.")
        raise typer.Exit(code=1)

    try:
        cfg = load_factory_config(config_path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    provider_cfg = cfg.x_eidos.providers.get(provider)
    if provider_cfg is None:
        console.print(f"[red]Error:[/red] Provider '{provider}' is not defined under x-eidos.providers.")
        raise typer.Exit(code=1)

    adapter = GooseAdapter()
    runner = LocalDockerRunner(
        adapter=adapter,
        config=DockerRunConfig(
            image=image or cfg.x_eidos.runners.prebaked_image,
            base_ref=base_ref or cfg.x_eidos.base_ref,
            artifact_dir=artifact_dir,
        ),
    )
    request = AdapterRequest(
        prompt=resolved_prompt,
        workspace=repo,
        provider=provider,
        model=model,
        api_key_env=provider_cfg.api_key_env,
        max_turns=cfg.x_eidos.runners.max_turns_per_stage,
        timeout_seconds=cfg.x_eidos.runners.default_timeout_seconds,
        read_only=read_only,
        mode=mode,
    )

    if dry_run:
        plan = runner.plan_run(request)
        if as_json:
            typer.echo(json.dumps(plan.model_dump(mode="json"), indent=2))
            return
        console.print(f"[cyan]Dry-run plan[/cyan] run_id={plan.run_id} image={plan.image} base_ref={plan.base_ref}")
        console.print(f"Forwarded env keys: {', '.join(plan.forwarded_env_keys)}")
        console.print(f"Docker argv: {' '.join(plan.docker_command)}")
        return

    result = runner.run(request)
    patch_text = Path(result.patch_path).read_text(encoding="utf-8")
    touched_paths = list(dict.fromkeys([*result.changed_files, *extract_patch_paths(patch_text)]))
    violations = find_protected_path_violations(touched_paths, cfg.x_eidos.protected_paths)
    ok = result.exit_code == 0 and not result.timed_out and not violations
    payload = {
        **result.model_dump(mode="json"),
        "protected_path_violations": violations,
        "ok": ok,
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
    else:
        status_label = "[green]OK[/green]" if ok else "[red]FAILED[/red]"
        console.print(
            f"{status_label} run_id={result.run_id} exit_code={result.exit_code} "
            f"changed_files={len(result.changed_files)} violations={len(violations)} patch={result.patch_path}"
        )
        if violations:
            console.print(f"[red]Protected path violations:[/red] {', '.join(violations)}")
    if not ok:
        raise typer.Exit(code=1)


@app.command(name="spec-hash", rich_help_panel="Governance")
def spec_hash(
    delta_path: Annotated[Path, typer.Argument(help="Path to SpecDelta markdown file (e.g. eidos/deltas/dlt-*.md).")],
    verify: Annotated[
        str | None,
        typer.Option("--verify", help="Expected 64-char SHA-256 approved_contract_hash to check against."),
    ] = None,
    config_path: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional factory.yaml to load x-eidos.specApproval.hashSections."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Compute or verify the canonical Option 1 contract hash for a SpecDelta."""
    if not delta_path.is_file():
        console.print(f"[red]Error:[/red] SpecDelta file not found: {delta_path}")
        raise typer.Exit(code=1)

    sections: tuple[str, ...] = DEFAULT_HASH_SECTIONS
    if config_path is not None:
        try:
            cfg = load_factory_config(config_path)
            sections = tuple(cfg.x_eidos.spec_approval.hash_sections)
        except FactoryConfigError as exc:
            console.print(f"[red]Invalid configuration:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    try:
        markdown = delta_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        console.print(f"[red]Error:[/red] Could not read SpecDelta file '{delta_path}': {exc}")
        raise typer.Exit(code=1) from exc
    if verify is not None:
        result = evaluate_spec_approval(markdown, verify, sections=sections)
        payload = {
            "path": str(delta_path),
            "approved": result.approved,
            "expected_hash": result.expected_hash,
            "actual_hash": result.actual_hash,
            "reason": result.reason,
        }
        if as_json:
            typer.echo(json.dumps(payload, indent=2))
        else:
            label = "[green]APPROVED[/green]" if result.approved else "[red]REJECTED[/red]"
            console.print(f"{label} {result.reason}")
        if not result.approved:
            raise typer.Exit(code=1)
        return

    try:
        digest = compute_delta_contract_hash(markdown, sections=sections)
    except SpecApprovalError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(json.dumps({"path": str(delta_path), "contract_hash": digest, "sections": list(sections)}, indent=2))
        return
    typer.echo(digest)


if __name__ == "__main__":  # pragma: no cover
    app()
