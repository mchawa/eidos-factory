"""Command-line interface for eidos-factory."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Annotated, Literal, Never

import orjson
import typer
from rich.console import Console
from rich.table import Table

from factory_core.adapters import AdapterRequest, GooseAdapter
from factory_core.config import FactoryConfigError, is_forbidden_sandbox_env_key, load_factory_config
from factory_core.forge_broker import (
    DEFAULT_GITHUB_API_URL,
    DEFAULT_GITLAB_API_URL,
    GitHubForgeBroker,
    GitLabForgeBroker,
)
from factory_core.gatekeeper import (
    DEFAULT_HASH_SECTIONS,
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_patch_paths,
    extract_patch_symlink_paths,
    find_protected_path_violations,
)
from factory_core.runner import DockerRunConfig, LocalDockerRunner
from factory_core.version import __version__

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
        typer.echo(orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8"))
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
            typer.echo(orjson.dumps({"valid": False, "path": str(path), "error": str(exc)}).decode("utf-8"))
        else:
            console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(
            orjson.dumps(
                {"valid": True, "path": str(path), "name": cfg.name, "repositories": len(cfg.repositories)}
            ).decode("utf-8")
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
    typer.echo(orjson.dumps(cfg.model_dump(by_alias=True, mode="json"), option=orjson.OPT_INDENT_2).decode("utf-8"))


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

    extra_forbidden = {
        env_name for r in cfg.repositories for env_name in (r.token_env, r.webhook_secret_env) if env_name
    }
    if is_forbidden_sandbox_env_key(provider_cfg.api_key_env, allow_api_key=True, extra_forbidden=extra_forbidden):
        console.print(
            f"[red]Error:[/red] Provider '{provider}' apiKeyEnv '{provider_cfg.api_key_env}' "
            "must not reference a control-plane secret."
        )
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
            typer.echo(orjson.dumps(plan.model_dump(mode="json"), option=orjson.OPT_INDENT_2).decode("utf-8"))
            return
        console.print(f"[cyan]Dry-run plan[/cyan] run_id={plan.run_id} image={plan.image} base_ref={plan.base_ref}")
        console.print(f"Forwarded env keys: {', '.join(plan.forwarded_env_keys)}")
        console.print(f"Docker argv: {' '.join(plan.docker_command)}")
        return

    result = runner.run(request)
    patch_text = Path(result.patch_path).read_text(encoding="utf-8")
    touched_paths = list(dict.fromkeys([*result.changed_files, *extract_patch_paths(patch_text)]))
    symlink_paths = extract_patch_symlink_paths(patch_text)
    violations = list(
        dict.fromkeys([*find_protected_path_violations(touched_paths, cfg.x_eidos.protected_paths), *symlink_paths])
    )
    ok = result.exit_code == 0 and not result.timed_out and not violations
    payload = {
        **result.model_dump(mode="json"),
        "protected_path_violations": violations,
        "ok": ok,
    }
    if as_json:
        typer.echo(orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8"))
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
            typer.echo(orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8"))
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
        typer.echo(
            orjson.dumps(
                {"path": str(delta_path), "contract_hash": digest, "sections": list(sections)},
                option=orjson.OPT_INDENT_2,
            ).decode("utf-8")
        )
        return
    typer.echo(digest)


@app.command(name="register-repo", rich_help_panel="Hosting")
def register_repo(
    config_path: Annotated[Path, typer.Option("--config", "-c", help="Path to factory.yaml.")] = Path("factory.yaml"),
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN.")
    ] = "DATABASE_URL",
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Idempotently register repositories from factory.yaml in PostgreSQL repos table."""
    from factory_core.db import PostgresFactoryStateStore, create_postgres_engine

    try:
        cfg = load_factory_config(config_path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    default_branch = cfg.x_eidos.base_ref.removeprefix("origin/")

    async def _register() -> list[dict[str, object]]:
        engine = create_postgres_engine(database_url)
        try:
            store = PostgresFactoryStateStore(engine)
            rows: list[dict[str, object]] = []
            for repo_cfg in cfg.repositories:
                slug = f"{repo_cfg.owner.strip('/')}/{repo_cfg.name.strip('/')}"
                rec = await store.register_repo(
                    slug,
                    repo_cfg.forge,
                    default_branch=default_branch,
                    internal_remote_url=repo_cfg.api_base_url,
                )
                rows.append(
                    {
                        "id": rec.id,
                        "forge": rec.forge,
                        "slug": rec.slug,
                        "default_branch": rec.default_branch,
                    }
                )
            return rows
        finally:
            await engine.dispose()

    registered = asyncio.run(_register())
    if as_json:
        typer.echo(orjson.dumps({"repositories": registered}, option=orjson.OPT_INDENT_2).decode("utf-8"))
        return
    table = Table(title="Registered Repositories")
    table.add_column("ID", style="cyan")
    table.add_column("Forge")
    table.add_column("Slug")
    table.add_column("Default Branch")
    for item in registered:
        table.add_row(str(item["id"]), str(item["forge"]), str(item["slug"]), str(item["default_branch"]))
    console.print(table)


@app.command(name="serve-intake", rich_help_panel="Hosting")
def serve_intake(
    config_path: Annotated[Path, typer.Option("--config", "-c", help="Path to factory.yaml.")] = Path("factory.yaml"),
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8080,
    api_token_env: Annotated[
        str, typer.Option("--api-token-env", help="Env var holding Bearer token for POST /v1/tickets.")
    ] = "FACTORY_API_TOKEN",
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN for approval lookups.")
    ] = "DATABASE_URL",
    reviewer_provider: Annotated[
        str | None, typer.Option("--reviewer-provider", help="Configured provider queue for independent review.")
    ] = None,
) -> None:
    """Start the bearer-authenticated ticket intake and GitHub/GitLab webhook HTTP server."""
    try:
        import uvicorn
        from temporalio.client import Client

        from factory_core.db import PostgresFactoryStateStore, create_postgres_engine
        from intake import StoreApprovalResolver, TemporalTicketDispatcher, create_intake_app
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-intake' requires the 'eidos-factory-intake' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    try:
        cfg = load_factory_config(config_path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if reviewer_provider is not None and reviewer_provider not in cfg.x_eidos.providers:
        console.print(f"[red]Error:[/red] --reviewer-provider '{reviewer_provider}' is not configured.")
        raise typer.Exit(code=1)
    if not os.environ.get(api_token_env, "").strip():
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    allowed_approvers = cfg.x_eidos.spec_approval.allowed_approvers
    github_broker: GitHubForgeBroker | None = None
    gitlab_broker: GitLabForgeBroker | None = None
    for repo in cfg.repositories:
        if repo.forge == "github" and github_broker is None:
            secret_env = repo.webhook_secret_env or "GITHUB_WEBHOOK_SECRET"
            if not os.environ.get(secret_env, "").strip():
                console.print(f"[red]Error:[/red] Required GitHub webhook secret env var '{secret_env}' is not set.")
                raise typer.Exit(code=1)
            github_broker = GitHubForgeBroker(
                owner=repo.owner,
                repo=repo.name,
                token_env=repo.token_env or "GITHUB_TOKEN",
                webhook_secret_env=secret_env,
                api_base_url=repo.api_base_url or DEFAULT_GITHUB_API_URL,
                allowed_approvers=allowed_approvers,
            )
        elif repo.forge == "gitlab" and gitlab_broker is None:
            secret_env = repo.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN"
            if not os.environ.get(secret_env, "").strip():
                console.print(f"[red]Error:[/red] Required GitLab webhook secret env var '{secret_env}' is not set.")
                raise typer.Exit(code=1)
            if not allowed_approvers:
                console.print(
                    "[red]Error:[/red] x-eidos.specApproval.allowedApprovers must be non-empty when GitLab webhooks are enabled."
                )
                raise typer.Exit(code=1)
            gitlab_broker = GitLabForgeBroker(
                owner=repo.owner,
                repo=repo.name,
                token_env=repo.token_env or "GITLAB_TOKEN",
                webhook_secret_env=secret_env,
                api_base_url=repo.api_base_url or DEFAULT_GITLAB_API_URL,
                allowed_approvers=allowed_approvers,
            )

    temporal_address = os.environ.get("TEMPORAL_ADDRESS") or cfg.x_eidos.temporal.address
    temporal_namespace = os.environ.get("TEMPORAL_NAMESPACE") or cfg.x_eidos.temporal.namespace
    allowed_providers = frozenset(cfg.x_eidos.providers)
    configured_forges: list[tuple[Literal["github", "gitlab"], str]] = []
    seen_forges: set[str] = set()
    for repo in cfg.repositories:
        if repo.forge in ("github", "gitlab") and repo.forge not in seen_forges:
            seen_forges.add(repo.forge)
            slug = f"{repo.owner.strip('/')}/{repo.name.strip('/')}"
            configured_forges.append((repo.forge, slug))

    async def _serve() -> None:
        engine = create_postgres_engine(database_url)
        try:
            store = PostgresFactoryStateStore(engine)
            repo_ids_by_forge: dict[Literal["github", "gitlab"], int] = {}
            for forge_name, slug in configured_forges:
                rec = await store.get_repo_by_forge_slug(forge_name, slug)
                if rec is None:
                    console.print(
                        f"[red]Error:[/red] Repository '{forge_name}:{slug}' is not registered in repos table. "
                        "Run `eidos-factory register-repo` first."
                    )
                    raise typer.Exit(code=1)
                repo_ids_by_forge[forge_name] = rec.id
            resolver = StoreApprovalResolver(store, repo_ids_by_forge=repo_ids_by_forge)
            client = await Client.connect(temporal_address, namespace=temporal_namespace)
            dispatcher = TemporalTicketDispatcher(
                client,
                base_queue=cfg.x_eidos.temporal.task_queue,
                approval_resolver=resolver,
                state_store=store,
                repo_ids_by_forge=repo_ids_by_forge,
                reviewer_provider=reviewer_provider,
            )
            asgi_app = create_intake_app(
                dispatcher=dispatcher,
                github_broker=github_broker,
                gitlab_broker=gitlab_broker,
                api_token_env=api_token_env,
                approval_label=cfg.x_eidos.spec_approval.label,
                approval_command=cfg.x_eidos.spec_approval.command,
                allowed_providers=allowed_providers,
            )
            server = uvicorn.Server(uvicorn.Config(asgi_app, host=host, port=port, log_level="info"))
            await server.serve()
        finally:
            if github_broker is not None:
                await github_broker.aclose()
            if gitlab_broker is not None:
                await gitlab_broker.aclose()
            await engine.dispose()

    asyncio.run(_serve())


@app.command(name="serve-console-api", rich_help_panel="Hosting")
def serve_console_api(
    config_path: Annotated[Path, typer.Option("--config", "-c", help="Path to factory.yaml.")] = Path("factory.yaml"),
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8082,
    api_token_env: Annotated[
        str, typer.Option("--api-token-env", help="Env var holding Bearer token for /v1/* console API endpoints.")
    ] = "FACTORY_API_TOKEN",
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN.")
    ] = "DATABASE_URL",
    index_service_url: Annotated[
        str | None, typer.Option("--index-service-url", help="Optional HTTP URL of CNT-FACTORY-INDEX-SERVICE.")
    ] = None,
    repo: Annotated[
        Path | None, typer.Option("--repo", help="Optional local repository checkout for blast-radius previews.")
    ] = None,
) -> None:
    """Start the dedicated Control-Plane Operator Console Ops API (read queries, SSE, and mutating controls)."""
    try:
        import uvicorn
        from temporalio.client import Client

        from console_api import (
            BlastRadiusClient,
            HttpBlastRadiusClient,
            LocalBlastRadiusClient,
            TemporalConsoleController,
            create_console_api_app,
        )
        from factory_core.db import PostgresFactoryStateStore, create_postgres_engine
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-console-api' requires the 'eidos-factory-console-api' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    try:
        cfg = load_factory_config(config_path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if not os.environ.get(api_token_env, "").strip():
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    github_broker: GitHubForgeBroker | None = None
    gitlab_broker: GitLabForgeBroker | None = None
    allowed_approvers = cfg.x_eidos.spec_approval.allowed_approvers
    for repo_cfg in cfg.repositories:
        if repo_cfg.forge == "github" and github_broker is None:
            token_env = repo_cfg.token_env or "GITHUB_TOKEN"
            if os.environ.get(token_env, "").strip():
                github_broker = GitHubForgeBroker(
                    owner=repo_cfg.owner,
                    repo=repo_cfg.name,
                    token_env=token_env,
                    webhook_secret_env=repo_cfg.webhook_secret_env or "GITHUB_WEBHOOK_SECRET",
                    api_base_url=repo_cfg.api_base_url or DEFAULT_GITHUB_API_URL,
                    allowed_approvers=allowed_approvers,
                )
        elif repo_cfg.forge == "gitlab" and gitlab_broker is None:
            token_env = repo_cfg.token_env or "GITLAB_TOKEN"
            if os.environ.get(token_env, "").strip():
                gitlab_broker = GitLabForgeBroker(
                    owner=repo_cfg.owner,
                    repo=repo_cfg.name,
                    token_env=token_env,
                    webhook_secret_env=repo_cfg.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN",
                    api_base_url=repo_cfg.api_base_url or DEFAULT_GITLAB_API_URL,
                    allowed_approvers=allowed_approvers,
                )

    blast_client: BlastRadiusClient | None = None
    resolved_index_url = (index_service_url or os.environ.get("INDEX_SERVICE_URL", "")).strip()
    if resolved_index_url:
        blast_client = HttpBlastRadiusClient(resolved_index_url, api_token_env=api_token_env)
    elif repo is not None:
        if not repo.is_dir():
            console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
            raise typer.Exit(code=1)
        try:
            from index_service import ReadOnlyIndexService
        except ModuleNotFoundError as exc:
            console.print(
                f"[red]Error:[/red] Local --repo blast-radius requires 'eidos-factory-index-service' ({exc.name})."
            )
            raise typer.Exit(code=1) from exc
        blast_client = LocalBlastRadiusClient(ReadOnlyIndexService(repo))

    temporal_address = os.environ.get("TEMPORAL_ADDRESS") or cfg.x_eidos.temporal.address
    temporal_namespace = os.environ.get("TEMPORAL_NAMESPACE") or cfg.x_eidos.temporal.namespace

    async def _serve() -> None:
        engine = create_postgres_engine(database_url)
        try:
            store = PostgresFactoryStateStore(engine)
            client = await Client.connect(temporal_address, namespace=temporal_namespace)
            controller = TemporalConsoleController(client, base_queue=cfg.x_eidos.temporal.task_queue)
            asgi_app = create_console_api_app(
                store=store,
                controller=controller,
                config=cfg,
                github_broker=github_broker,
                gitlab_broker=gitlab_broker,
                blast_radius_client=blast_client,
                api_token_env=api_token_env,
                event_listener_dsn=database_url,
            )
            server = uvicorn.Server(uvicorn.Config(asgi_app, host=host, port=port, log_level="info"))
            await server.serve()
        finally:
            await engine.dispose()

    asyncio.run(_serve())


@app.command(name="serve-index", rich_help_panel="Hosting")
def serve_index(
    repo: Annotated[Path, typer.Option("--repo", help="Target repository checkout path (writable eidos/.cache).")] = (
        Path(".")
    ),
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8081,
    eidos_binary: Annotated[str, typer.Option("--eidos-binary", help="Path to eidos CLI executable.")] = "eidos",
    api_token_env: Annotated[
        str, typer.Option("--api-token-env", help="Env var holding Bearer token for index queries.")
    ] = "FACTORY_API_TOKEN",
) -> None:
    """Start the read-only Eidos context and blast-radius HTTP index service."""
    try:
        import uvicorn

        from index_service import ReadOnlyIndexService, build_index_http_app
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-index' requires the 'eidos-factory-index-service' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    if not repo.is_dir():
        console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
        raise typer.Exit(code=1)
    if not os.environ.get(api_token_env, "").strip():
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    service = ReadOnlyIndexService(repo, eidos_binary=eidos_binary)
    asgi_app = build_index_http_app(service, api_token_env=api_token_env)
    uvicorn.run(asgi_app, host=host, port=port, log_level="info")


@app.command(name="metrics", rich_help_panel="Ramp")
def metrics_cmd(
    input_path: Annotated[Path, typer.Option("--input", "-i", help="Path to JSON array of ticket metric samples.")],
    current_concurrency: Annotated[
        int, typer.Option("--current-concurrency", help="Current ramp rung (5, 25, 100, 500, or 1000).")
    ] = 5,
    min_samples: Annotated[int, typer.Option("--min-samples", help="Minimum sample count required to promote.")] = 20,
    min_merge_rate: Annotated[
        float, typer.Option("--min-merge-rate", help="Minimum merge success rate in (0.0, 1.0].")
    ] = 0.75,
    fail_on_rollback: Annotated[
        bool, typer.Option("--fail-on-rollback", help="Exit with code 2 when decision action is rollback.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Evaluate Phase 4 readiness metrics and concurrency ramp gate from a JSON snapshot."""
    from dataclasses import asdict

    from factory_core.metrics import RampThresholds, TicketMetricSample, evaluate_ramp_gate

    if not input_path.is_file():
        console.print(f"[red]Error:[/red] Metrics input file not found: {input_path}")
        raise typer.Exit(code=1)
    try:
        raw = orjson.loads(input_path.read_bytes())
        if not isinstance(raw, list):
            raise ValueError("Metrics input JSON must be an array of sample objects.")
        samples = [TicketMetricSample(**item) if isinstance(item, dict) else _invalid_sample() for item in raw]
        thresholds = RampThresholds(min_sample_size=min_samples, min_merge_success_rate=min_merge_rate)
        decision = evaluate_ramp_gate(samples, current_concurrency=current_concurrency, thresholds=thresholds)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        console.print(f"[red]Error:[/red] Invalid metrics input: {exc}")
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(orjson.dumps(asdict(decision), option=orjson.OPT_INDENT_2).decode("utf-8"))
    else:
        table = Table(title="Eidos Factory Concurrency Ramp Gate")
        table.add_column("Field", style="cyan")
        table.add_column("Value")
        table.add_row("Action", decision.action)
        table.add_row("Current Concurrency", str(decision.current_concurrency))
        table.add_row("Recommended Concurrency", str(decision.recommended_concurrency))
        table.add_row("Merge Success Rate", str(decision.metrics.merge_success_rate))
        table.add_row("Missed Conflict Rate", str(decision.metrics.missed_conflict_rate))
        table.add_row("Revert Rate", str(decision.metrics.revert_rate))
        table.add_row("Holdout Runs", str(decision.metrics.holdout_runs))
        table.add_row("Holdout Failure Rate", str(decision.metrics.holdout_failure_rate))
        table.add_row("p95 Wave Latency (s)", str(decision.metrics.p95_wave_latency_seconds))
        table.add_row("Tokens / Merged PR", str(decision.metrics.tokens_per_merged_pr))
        table.add_row("Compute (s) / Merged PR", str(decision.metrics.compute_seconds_per_merged_pr))
        table.add_row("Reasons", ", ".join(decision.reasons))
        console.print(table)
    if fail_on_rollback and decision.action == "rollback":
        raise typer.Exit(code=2)


def _invalid_sample() -> Never:
    raise ValueError("Each metrics sample entry must be a JSON object.")


@app.command(name="serve-worker", rich_help_panel="Hosting")
def serve_worker(
    config_path: Annotated[Path, typer.Option("--config", "-c", help="Path to factory.yaml.")] = Path("factory.yaml"),
    repo: Annotated[Path, typer.Option("--repo", help="Target repository checkout path.")] = Path("."),
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN.")
    ] = "DATABASE_URL",
    artifact_backend: Annotated[
        Literal["postgres", "filesystem"],
        typer.Option("--artifact-backend", help="Staged patch artifact backend: postgres (multi-pod) or filesystem."),
    ] = "postgres",
    artifact_dir: Annotated[
        Path, typer.Option("--artifact-dir", help="Directory for sandbox runs and filesystem artifact backend.")
    ] = Path(".eidos-factory-artifacts"),
    max_control_activities: Annotated[
        int, typer.Option("--max-control-activities", help="Max concurrent control-plane activities.")
    ] = 32,
    reviewer_provider: Annotated[
        str | None, typer.Option("--reviewer-provider", help="Configured provider name for independent review.")
    ] = None,
    reviewer_model: Annotated[
        str | None, typer.Option("--reviewer-model", help="Model ID for independent read-only review.")
    ] = None,
    runner: Annotated[
        Literal["local-docker", "k8s"],
        typer.Option(
            "--runner", help="Sandbox runner backend: local-docker (host Docker) or k8s (ephemeral K8s Jobs)."
        ),
    ] = "local-docker",
    k8s_namespace: Annotated[
        str, typer.Option("--k8s-namespace", help="Kubernetes namespace for ephemeral worker sandbox Jobs.")
    ] = "eidos-factory",
    k8s_runtime_class: Annotated[
        str | None,
        typer.Option("--k8s-runtime-class", help="Kubernetes runtimeClassName for sandbox Jobs (e.g., gvisor)."),
    ] = "gvisor",
    k8s_worker_secret: Annotated[
        str,
        typer.Option("--k8s-worker-secret", help="Kubernetes Secret name holding ONLY model provider API keys."),
    ] = "eidos-factory-worker-secrets",
    k8s_repo_clone_url: Annotated[
        str | None,
        typer.Option("--k8s-repo-clone-url", help="Optional https:// Git clone URL for large repos (>768 KiB bundle)."),
    ] = None,
    holdout_dir: Annotated[
        Path | None,
        typer.Option("--holdout-dir", help="Optional out-of-repo holdout suite directory (local-docker runner only)."),
    ] = None,
    holdout_command: Annotated[
        list[str] | None,
        typer.Option(
            "--holdout-command",
            help="Repeatable holdout command argv tokens executed inside the isolated holdout container.",
        ),
    ] = None,
    holdout_timeout: Annotated[
        int | None,
        typer.Option("--holdout-timeout", help="Holdout verification timeout in seconds (1-3600)."),
    ] = None,
    index_service_url: Annotated[
        str | None,
        typer.Option(
            "--index-service-url",
            help="Optional HTTP base URL of index-service for k-hop blast-radius lock expansion (or INDEX_SERVICE_URL).",
        ),
    ] = None,
    api_token_env: Annotated[
        str,
        typer.Option(
            "--api-token-env",
            help="Env var holding the Bearer token for index-service requests when --index-service-url is set.",
        ),
    ] = "FACTORY_API_TOKEN",
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print resolved worker queue topology without connecting.")
    ] = False,
) -> None:
    """Run Temporal control-plane and per-provider workers backed by FactoryStageExecutor."""
    from pydantic import ValidationError

    from factory_core.contracts.workflows import provider_task_queue
    from factory_core.gatekeeper.holdout import DockerHoldoutConfig
    from factory_core.runner import K8sRunConfig

    try:
        import worker as _worker_pkg  # noqa: F401
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-worker' requires the 'eidos-factory-worker' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    try:
        cfg = load_factory_config(config_path)
    except FactoryConfigError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if max_control_activities < 1:
        console.print("[red]Error:[/red] --max-control-activities must be >= 1.")
        raise typer.Exit(code=1)
    if not cfg.x_eidos.providers:
        console.print("[red]Error:[/red] At least one provider must be configured under x-eidos.providers.")
        raise typer.Exit(code=1)
    if reviewer_provider is not None and reviewer_provider not in cfg.x_eidos.providers:
        console.print(f"[red]Error:[/red] --reviewer-provider '{reviewer_provider}' is not configured.")
        raise typer.Exit(code=1)

    resolved_reviewer_model = (reviewer_model or cfg.worker_defaults.model or "").strip()

    # Resolve optional out-of-repo holdout suite from CLI flags or x-eidos.holdout (never allow unsafe host exec).
    cfg_holdout = cfg.x_eidos.holdout
    resolved_holdout_dir: Path | None = (
        holdout_dir if holdout_dir is not None else (Path(cfg_holdout.suite_dir) if cfg_holdout is not None else None)
    )
    resolved_holdout_cmd: tuple[str, ...] = (
        tuple(holdout_command)
        if holdout_command is not None
        else (tuple(cfg_holdout.command) if cfg_holdout is not None else ())
    )
    resolved_holdout_timeout: int = (
        holdout_timeout
        if holdout_timeout is not None
        else (cfg_holdout.timeout_seconds if cfg_holdout is not None else 300)
    )
    if (resolved_holdout_dir is None) != (not resolved_holdout_cmd):
        console.print(
            "[red]Error:[/red] Configure both --holdout-dir and --holdout-command (or x-eidos.holdout) together."
        )
        raise typer.Exit(code=1)
    if resolved_holdout_dir is not None:
        if any(not token or "\x00" in token for token in resolved_holdout_cmd):
            console.print("[red]Error:[/red] --holdout-command tokens must be non-empty strings without NUL bytes.")
            raise typer.Exit(code=1)
        if resolved_holdout_timeout < 1 or resolved_holdout_timeout > 3600:
            console.print("[red]Error:[/red] --holdout-timeout must be between 1 and 3600 seconds.")
            raise typer.Exit(code=1)
        if runner == "k8s":
            console.print(
                "[red]Error:[/red] Out-of-repo holdout execution requires Docker isolation and is not supported "
                "with --runner k8s (the control-plane worker pod has no Docker daemon)."
            )
            raise typer.Exit(code=1)
    resolved_holdout_image = (
        cfg_holdout.image if cfg_holdout is not None and cfg_holdout.image else None
    ) or cfg.x_eidos.runners.prebaked_image
    resolved_holdout_cpus = cfg_holdout.cpus if cfg_holdout is not None else "2"
    resolved_holdout_memory = cfg_holdout.memory if cfg_holdout is not None else "2g"
    resolved_holdout_pids = cfg_holdout.pids_limit if cfg_holdout is not None else 256

    k8s_cfg: K8sRunConfig | None = None
    if runner == "k8s":
        normalized_rc = (k8s_runtime_class or "").strip() or None
        normalized_clone_url = (k8s_repo_clone_url or "").strip() or None
        try:
            k8s_cfg = K8sRunConfig(
                namespace=k8s_namespace,
                image=cfg.x_eidos.runners.prebaked_image,
                base_ref=cfg.x_eidos.base_ref,
                runtime_class_name=normalized_rc,
                worker_secret_name=k8s_worker_secret,
                repo_clone_url=normalized_clone_url,
            )
        except ValidationError as exc:
            console.print(f"[red]Invalid Kubernetes runner configuration:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    base_queue = cfg.x_eidos.temporal.task_queue
    try:
        providers_topology: dict[str, dict[str, object]] = {}
        seen_queues: dict[str, str] = {}
        for name, pcfg in sorted(cfg.x_eidos.providers.items()):
            q = provider_task_queue(name, base_queue=base_queue)
            if q in seen_queues:
                raise ValueError(f"Providers '{seen_queues[q]}' and '{name}' collide on queue '{q}'.")
            seen_queues[q] = name
            providers_topology[name] = {
                "task_queue": q,
                "max_concurrent_runs": pcfg.max_concurrent_runs,
                "api_key_env": pcfg.api_key_env,
            }
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    extra_forbidden = {database_url_env}
    for repo_ref in cfg.repositories:
        if repo_ref.token_env:
            extra_forbidden.add(repo_ref.token_env)
        if repo_ref.webhook_secret_env:
            extra_forbidden.add(repo_ref.webhook_secret_env)
    from factory_core.contracts.index import validate_index_service_url

    raw_index_url = (index_service_url or os.environ.get("INDEX_SERVICE_URL", "")).strip()
    resolved_index_url = ""
    if raw_index_url:
        try:
            resolved_index_url = validate_index_service_url(raw_index_url)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        if api_token_env.strip():
            extra_forbidden.add(api_token_env.strip())
    for name, pcfg in sorted(cfg.x_eidos.providers.items()):
        if is_forbidden_sandbox_env_key(pcfg.api_key_env, allow_api_key=True, extra_forbidden=extra_forbidden):
            console.print(
                f"[red]Error:[/red] Provider '{name}' apiKeyEnv '{pcfg.api_key_env}' must not reference a control-plane secret."
            )
            raise typer.Exit(code=1)

    topology: dict[str, object] = {
        "temporal_address": os.environ.get("TEMPORAL_ADDRESS") or cfg.x_eidos.temporal.address,
        "temporal_namespace": os.environ.get("TEMPORAL_NAMESPACE") or cfg.x_eidos.temporal.namespace,
        "control_queue": base_queue,
        "max_control_activities": max_control_activities,
        "reviewer_provider": reviewer_provider,
        "reviewer_model": resolved_reviewer_model or None,
        "providers": providers_topology,
        "runner": runner,
        "artifact_backend": artifact_backend,
        "artifact_dir": str(artifact_dir),
    }
    if k8s_cfg is not None:
        topology["k8s"] = {
            "namespace": k8s_cfg.namespace,
            "runtime_class_name": k8s_cfg.runtime_class_name,
            "worker_secret_name": k8s_cfg.worker_secret_name,
            "repo_clone_url": k8s_cfg.repo_clone_url,
        }
    if resolved_holdout_dir is not None:
        topology["holdout"] = {
            "suite_dir": str(resolved_holdout_dir),
            "command": list(resolved_holdout_cmd),
            "timeout_seconds": resolved_holdout_timeout,
            "image": resolved_holdout_image,
        }
    if resolved_index_url:
        topology["index_service_url"] = resolved_index_url

    if dry_run:
        typer.echo(orjson.dumps(topology, option=orjson.OPT_INDENT_2).decode("utf-8"))
        return

    if not resolved_reviewer_model:
        console.print(
            "[red]Error:[/red] Configure --reviewer-model or workerDefaults.model before starting serve-worker."
        )
        raise typer.Exit(code=1)
    if not repo.is_dir():
        console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
        raise typer.Exit(code=1)
    if resolved_holdout_dir is not None:
        suite_abs = Path(os.path.normpath(str(resolved_holdout_dir.absolute())))
        repo_abs = Path(os.path.normpath(str(repo.absolute())))
        suite_res = suite_abs.resolve()
        repo_res = repo_abs.resolve()
        if not suite_res.is_dir():
            console.print(f"[red]Error:[/red] Holdout suite directory not found: {resolved_holdout_dir}")
            raise typer.Exit(code=1)
        if (
            suite_abs == repo_abs
            or suite_abs.is_relative_to(repo_abs)
            or repo_abs.is_relative_to(suite_abs)
            or suite_res == repo_res
            or suite_res.is_relative_to(repo_res)
            or repo_res.is_relative_to(suite_res)
        ):
            console.print(
                "[red]Error:[/red] Holdout suite directory must reside strictly outside the target repository."
            )
            raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    primary = cfg.repositories[0]
    if primary.forge == "github":
        token_env = primary.token_env or "GITHUB_TOKEN"
        broker: GitHubForgeBroker | GitLabForgeBroker = GitHubForgeBroker(
            owner=primary.owner,
            repo=primary.name,
            token_env=token_env,
            webhook_secret_env=primary.webhook_secret_env or "GITHUB_WEBHOOK_SECRET",
            api_base_url=primary.api_base_url or DEFAULT_GITHUB_API_URL,
            allowed_approvers=cfg.x_eidos.spec_approval.allowed_approvers,
        )
    elif primary.forge == "gitlab":
        token_env = primary.token_env or "GITLAB_TOKEN"
        broker = GitLabForgeBroker(
            owner=primary.owner,
            repo=primary.name,
            token_env=token_env,
            webhook_secret_env=primary.webhook_secret_env or "GITLAB_WEBHOOK_TOKEN",
            api_base_url=primary.api_base_url or DEFAULT_GITLAB_API_URL,
            allowed_approvers=cfg.x_eidos.spec_approval.allowed_approvers,
        )
    else:
        console.print(f"[red]Error:[/red] Unsupported primary forge for serve-worker: '{primary.forge}'.")
        raise typer.Exit(code=1)

    # In k8s mode, provider API keys live exclusively in worker_secret_name via single-provider secretKeyRef
    # and must NOT be mounted into the control-plane serve-worker Pod.
    if runner == "local-docker":
        for name, pcfg in sorted(cfg.x_eidos.providers.items()):
            if not os.environ.get(pcfg.api_key_env, "").strip():
                console.print(
                    f"[red]Error:[/red] Required API key env var '{pcfg.api_key_env}' for '{name}' is not set."
                )
                raise typer.Exit(code=1)
    if not os.environ.get(token_env, "").strip():
        console.print(f"[red]Error:[/red] Required forge token env var '{token_env}' is not set.")
        raise typer.Exit(code=1)
    if resolved_index_url and not os.environ.get(api_token_env, "").strip():
        console.print(
            f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set for --index-service-url."
        )
        raise typer.Exit(code=1)

    from factory_core.db import PostgresFactoryStateStore, create_postgres_engine
    from factory_core.runner import DockerRunConfig
    from factory_core.scheduler import LockManager, SpecIdAllocator
    from worker import (
        FactoryActivities,
        FactoryStageExecutor,
        GitWaveMergeDriver,
        HoldoutConfig,
        HttpIndexBlastRadiusClient,
        KubernetesStageSandboxRunner,
        LocalDockerSandboxRunner,
        PatchArtifactStore,
        PatchArtifactStoreProtocol,
        PostgresPatchArtifactStore,
        SandboxRunnerProtocol,
        run_workers,
    )

    temporal_cfg = cfg.x_eidos.temporal.model_copy(
        update={
            "address": topology["temporal_address"],
            "namespace": topology["temporal_namespace"],
        }
    )
    primary_slug = f"{primary.owner.strip('/')}/{primary.name.strip('/')}"

    async def _run() -> None:
        engine = create_postgres_engine(database_url)
        k8s_stage_runner: KubernetesStageSandboxRunner | None = None
        try:
            store = PostgresFactoryStateStore(engine)
            repo_rec = await store.get_repo_by_forge_slug(primary.forge, primary_slug)
            if repo_rec is None:
                console.print(
                    f"[red]Error:[/red] Repository '{primary.forge}:{primary_slug}' is not registered in repos table. "
                    "Run `eidos-factory register-repo` first."
                )
                raise typer.Exit(code=1)
            artifact_store: PatchArtifactStoreProtocol = (
                PostgresPatchArtifactStore(store)
                if artifact_backend == "postgres"
                else PatchArtifactStore(artifact_dir)
            )
            sandbox_runner: SandboxRunnerProtocol
            if runner == "k8s":
                assert k8s_cfg is not None
                k8s_stage_runner = KubernetesStageSandboxRunner(k8s_config=k8s_cfg)
                sandbox_runner = k8s_stage_runner
            else:
                sandbox_runner = LocalDockerSandboxRunner(
                    docker_config=DockerRunConfig(
                        image=cfg.x_eidos.runners.prebaked_image,
                        base_ref=cfg.x_eidos.base_ref,
                        artifact_dir=artifact_dir / "sandbox-runs",
                    )
                )
            index_svc = None
            if resolved_index_url:
                index_svc = HttpIndexBlastRadiusClient(resolved_index_url, api_token_env=api_token_env)
            elif (repo / "eidos").is_dir():
                try:
                    from index_service import ReadOnlyIndexService

                    index_svc = ReadOnlyIndexService(repo)
                except ModuleNotFoundError as exc:
                    if exc.name != "index_service":
                        raise
                    console.print(
                        "[yellow]Warning:[/yellow] 'eidos-factory-index-service' is not installed and "
                        "--index-service-url / INDEX_SERVICE_URL is unset; "
                        "k-hop blast-radius lock expansion is disabled (locking direct targets only)."
                    )
                    index_svc = None
            holdout_cfg: HoldoutConfig | None = None
            if resolved_holdout_dir is not None:
                holdout_cfg = HoldoutConfig(
                    command=resolved_holdout_cmd,
                    suite_dir=resolved_holdout_dir,
                    timeout_seconds=resolved_holdout_timeout,
                    docker_config=DockerHoldoutConfig(
                        image=resolved_holdout_image,
                        cpus=resolved_holdout_cpus,
                        memory=resolved_holdout_memory,
                        pids_limit=resolved_holdout_pids,
                    ),
                    allow_unsafe_host_exec=False,
                )
            executor = FactoryStageExecutor(
                config=cfg,
                repo_path=repo,
                broker=broker,
                sandbox_runner=sandbox_runner,
                artifact_store=artifact_store,
                holdout=holdout_cfg,
                reviewer_provider=reviewer_provider,
                reviewer_model=resolved_reviewer_model,
                state_store=store,
                expected_repo_id=repo_rec.id,
                index_service=index_svc,
            )
            wave_driver = GitWaveMergeDriver(
                repo_path=repo,
                base_ref=cfg.x_eidos.base_ref,
                state_store=store,
                forge_broker=broker,
                repo_owner=primary.owner,
                repo_name=primary.name,
                fetch_remote=True,
                git_token_env=token_env,
            )
            activities = FactoryActivities(
                spec_allocator=SpecIdAllocator(store),
                lock_manager=LockManager(store),
                stage_executor=executor,
                state_store=store,
                wave_merge_driver=wave_driver,
                expected_repo_id=repo_rec.id,
            )
            await run_workers(
                temporal_cfg,
                providers=cfg.x_eidos.providers,
                activities=activities,
                max_control_activities=max_control_activities,
            )
        finally:
            try:
                if k8s_stage_runner is not None:
                    await k8s_stage_runner.aclose()
            finally:
                try:
                    await broker.aclose()
                finally:
                    await engine.dispose()

    asyncio.run(_run())


def _redact_dsn_secrets(text: str, raw_dsn: str) -> str:
    """Scrub full DSN, normalized DSN, and encoded/decoded password tokens from migration errors."""
    from urllib.parse import unquote, urlsplit

    from factory_core.db import normalize_psycopg_url

    if not raw_dsn:
        return text
    candidates: list[str] = [raw_dsn]
    try:
        normalized = normalize_psycopg_url(raw_dsn)
        if normalized:
            candidates.append(normalized)
    except ValueError:
        pass
    try:
        parsed = urlsplit(raw_dsn)
        if parsed.password:
            candidates.append(parsed.password)
            decoded = unquote(parsed.password)
            if decoded:
                candidates.append(decoded)
    except ValueError:
        pass
    out = text
    for secret in sorted(set(candidates), key=len, reverse=True):
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


@app.command(name="db-upgrade", rich_help_panel="Hosting")
def db_upgrade(
    revision: Annotated[str, typer.Option("--revision", help="Target Alembic revision.")] = "head",
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN.")
    ] = "DATABASE_URL",
    sql: Annotated[bool, typer.Option("--sql", help="Emit offline PostgreSQL DDL SQL without connecting.")] = False,
) -> None:
    """Apply Alembic PostgreSQL schema migrations (or emit offline SQL with --sql)."""
    from factory_core.db import run_upgrade

    database_url: str | None = None
    if not sql:
        database_url = os.environ.get(database_url_env, "").strip()
        if not database_url:
            console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
            raise typer.Exit(code=1)
    try:
        run_upgrade(revision, database_url=database_url, sql=sql)
    except Exception as exc:
        candidate = database_url or os.environ.get(database_url_env, "").strip()
        detail = _redact_dsn_secrets(str(exc), candidate)
        console.print(f"[red]Error:[/red] Migration failed: {detail}")
        raise typer.Exit(code=1) from exc


if __name__ == "__main__":  # pragma: no cover
    app()
