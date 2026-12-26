"""Command-line interface for eidos-factory (PostgreSQL-primary configuration)."""

from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
from typing import Annotated, Literal, Never

import orjson
import typer
from rich.console import Console
from rich.table import Table

from factory_core.config import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    FORBIDDEN_SANDBOX_ENV_PREFIXES,
    is_forbidden_sandbox_env_key,
)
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
)
from factory_core.version import __version__

console = Console()

app = typer.Typer(
    name="eidos-factory",
    help="High-concurrency software factory control plane backed by PostgreSQL 18.",
    no_args_is_help=True,
)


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
        "config_backend": "postgresql",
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


@app.command(name="spec-hash", rich_help_panel="Governance")
def spec_hash(
    delta_path: Annotated[Path, typer.Argument(help="Path to SpecDelta markdown file (e.g. eidos/deltas/dlt-*.md).")],
    verify: Annotated[
        str | None,
        typer.Option("--verify", help="Expected 64-char SHA-256 approved_contract_hash to check against."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Compute or verify the canonical Option 1 contract hash for a SpecDelta."""
    if not delta_path.is_file():
        console.print(f"[red]Error:[/red] SpecDelta file not found: {delta_path}")
        raise typer.Exit(code=1)
    sections: tuple[str, ...] = DEFAULT_HASH_SECTIONS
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


@app.command(name="serve-intake", rich_help_panel="Hosting")
def serve_intake(
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8080,
    api_token_env: Annotated[
        str, typer.Option("--api-token-env", help="Env var holding Bearer token for POST /v1/tickets.")
    ] = "FACTORY_API_TOKEN",
    database_url_env: Annotated[
        str, typer.Option("--database-url-env", help="Env var holding PostgreSQL DSN.")
    ] = "DATABASE_URL",
    reviewer_provider: Annotated[
        str | None, typer.Option("--reviewer-provider", help="Optional provider queue override for independent review.")
    ] = None,
    index_service_url: Annotated[
        str | None,
        typer.Option("--index-service-url", help="Optional HTTP URL of index-service for push rebuild dispatch."),
    ] = None,
) -> None:
    """Start the DB-driven ticket intake and GitHub/GitLab webhook HTTP server."""
    from factory_core.contracts.index import validate_index_service_url

    try:
        import uvicorn
        from temporalio.client import Client

        from factory_core.db import PostgresFactoryStateStore, create_postgres_engine, seed_factory_defaults
        from intake import StoreApprovalResolver, TemporalTicketDispatcher, create_intake_app
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-intake' requires the 'eidos-factory-intake' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    if not os.environ.get(api_token_env, "").strip():
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    raw_index_url = (index_service_url or os.environ.get("INDEX_SERVICE_URL", "")).strip()
    resolved_index_url: str | None = None
    if raw_index_url:
        try:
            resolved_index_url = validate_index_service_url(raw_index_url)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    temporal_address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233").strip() or "localhost:7233"
    temporal_namespace = os.environ.get("TEMPORAL_NAMESPACE", "default").strip() or "default"

    async def _serve() -> None:
        engine = create_postgres_engine(database_url)
        try:
            store = PostgresFactoryStateStore(engine)
            await seed_factory_defaults(
                store,
                temporal_address=temporal_address,
                temporal_namespace=temporal_namespace,
            )
            settings = await store.get_factory_settings()
            task_queue = settings.temporal_task_queue if settings is not None else "eidos-factory"
            eff_temporal_addr = os.environ.get("TEMPORAL_ADDRESS", "").strip() or (
                settings.temporal_address if settings is not None else temporal_address
            )
            eff_temporal_ns = os.environ.get("TEMPORAL_NAMESPACE") or (
                settings.temporal_namespace if settings is not None else temporal_namespace
            )
            if settings is None or not settings.setup_completed:
                console.print(
                    "[yellow]Notice:[/yellow] Factory setup is incomplete (setup_completed=false); "
                    "intake will serve /healthz and reject POST /v1/tickets with 503 until setup finishes."
                )
            resolver = StoreApprovalResolver(store, repo_ids_by_forge={})
            client = await Client.connect(eff_temporal_addr, namespace=eff_temporal_ns)
            dispatcher = TemporalTicketDispatcher(
                client,
                base_queue=task_queue,
                approval_resolver=resolver,
                state_store=store,
                repo_ids_by_forge={},
                reviewer_provider=reviewer_provider,
            )
            asgi_app = create_intake_app(
                dispatcher=dispatcher,
                state_store=store,
                index_service_url=resolved_index_url,
                api_token_env=api_token_env,
            )
            server = uvicorn.Server(uvicorn.Config(asgi_app, host=host, port=port, log_level="info"))
            await server.serve()
        finally:
            await engine.dispose()

    asyncio.run(_serve())


@app.command(name="serve-console-api", rich_help_panel="Hosting")
def serve_console_api(
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8082,
    mode: Annotated[
        Literal["full", "index-only"],
        typer.Option(
            "--mode",
            help="Deployment mode: 'full' (connects to Temporal) or 'index-only' (zero Temporal, Remote Index UI).",
        ),
    ] = "full",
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
    """Start the DB-driven Control-Plane Operator Console Ops API (full or Temporal-free index-only mode)."""
    from factory_core.contracts.index import validate_index_service_url

    try:
        import uvicorn

        from console_api import (
            BlastRadiusClient,
            ConsoleWorkflowController,
            HttpBlastRadiusClient,
            HttpIndexAdminClient,
            IndexOnlyConsoleController,
            LocalBlastRadiusClient,
            TemporalConsoleController,
            create_console_api_app,
        )
        from factory_core.db import PostgresFactoryStateStore, create_postgres_engine, seed_factory_defaults
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-console-api' requires the 'eidos-factory-console-api' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    if not os.environ.get(api_token_env, "").strip():
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)

    blast_client: BlastRadiusClient | None = None
    index_admin_client: HttpIndexAdminClient | None = None
    raw_index_url = (index_service_url or os.environ.get("INDEX_SERVICE_URL", "")).strip()
    if raw_index_url:
        try:
            validated_index_url = validate_index_service_url(raw_index_url)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        blast_client = HttpBlastRadiusClient(validated_index_url, api_token_env=api_token_env)
        index_admin_client = HttpIndexAdminClient(validated_index_url, api_token_env=api_token_env)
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

    temporal_address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233").strip() or "localhost:7233"
    temporal_namespace = os.environ.get("TEMPORAL_NAMESPACE", "default").strip() or "default"
    env_mode = os.environ.get("FACTORY_DEPLOYMENT_MODE", "").strip().lower()
    is_index_only = mode == "index-only" or env_mode in ("index-only", "index_only")

    async def _serve() -> None:
        engine = create_postgres_engine(database_url)
        try:
            store = PostgresFactoryStateStore(engine)
            await seed_factory_defaults(
                store,
                temporal_address=temporal_address,
                temporal_namespace=temporal_namespace,
                deployment_mode="index_only" if is_index_only else "full",
            )
            settings = await store.get_factory_settings()
            controller: ConsoleWorkflowController
            if is_index_only:
                controller = IndexOnlyConsoleController()
            else:
                from temporalio.client import Client

                task_queue = settings.temporal_task_queue if settings is not None else "eidos-factory"
                eff_temporal_addr = os.environ.get("TEMPORAL_ADDRESS", "").strip() or (
                    settings.temporal_address if settings is not None else temporal_address
                )
                eff_temporal_ns = os.environ.get("TEMPORAL_NAMESPACE") or (
                    settings.temporal_namespace if settings is not None else temporal_namespace
                )
                client = await Client.connect(eff_temporal_addr, namespace=eff_temporal_ns)
                controller = TemporalConsoleController(client, base_queue=task_queue)
            asgi_app = create_console_api_app(
                store=store,
                controller=controller,
                config=None,
                blast_radius_client=blast_client,
                index_admin_client=index_admin_client,
                default_deployment_mode="index_only" if is_index_only else "full",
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
    repo: Annotated[Path | None, typer.Option("--repo", help="Optional single local repository checkout path.")] = None,
    repos_config: Annotated[
        Path | None, typer.Option("--repos-config", help="Optional YAML/JSON file listing multi-repo index configs.")
    ] = None,
    repo_id: Annotated[int, typer.Option("--repo-id", help="Repository ID for single-repo headless mode.")] = 1,
    repo_slug: Annotated[
        str | None, typer.Option("--repo-slug", help="Repository slug (owner/name) for single-repo mode.")
    ] = None,
    repo_clone_url: Annotated[
        str | None, typer.Option("--repo-clone-url", help="Remote HTTPS Git clone URL for single-repo headless mode.")
    ] = None,
    default_branch: Annotated[str, typer.Option("--default-branch", help="Default branch to index.")] = "main",
    forge: Annotated[
        Literal["github", "gitlab", "bare_git"],
        typer.Option("--forge", help="Forge kind for single-repo mode (github, gitlab, bare_git)."),
    ] = "bare_git",
    git_token_env: Annotated[
        str | None, typer.Option("--git-token-env", help="Env var holding Git clone token for single-repo mode.")
    ] = None,
    webhook_secret_env: Annotated[
        str | None,
        typer.Option("--webhook-secret-env", help="Env var holding GitHub/GitLab webhook secret for direct webhooks."),
    ] = None,
    snapshot_dir: Annotated[
        Path,
        typer.Option("--snapshot-dir", help="Persistent directory storing snapshots, mirrors, and admin_config.json."),
    ] = Path(".eidos-factory-snapshots"),
    enable_embeddings: Annotated[
        bool,
        typer.Option(
            "--enable-embeddings/--no-enable-embeddings",
            help="Enable Harrier ONNX spec embedding generation and POST /v1/embed.",
        ),
    ] = False,
    model_dir: Annotated[
        Path | None,
        typer.Option(
            "--model-dir", help="Directory containing Harrier ONNX model weights (or EIDOS_SEMANTIC_MODEL_DIR)."
        ),
    ] = None,
    history_depth: Annotated[
        int, typer.Option("--history-depth", help="Git shallow clone/fetch commit depth (default 500).")
    ] = 500,
    max_snapshots: Annotated[
        int, typer.Option("--max-snapshots", help="Maximum retained snapshots per repository (default 5).")
    ] = 5,
    max_rebuild_queue: Annotated[
        int, typer.Option("--max-rebuild-queue", help="Maximum queued concurrent snapshot rebuilds (default 4).")
    ] = 4,
    poll_interval_seconds: Annotated[
        int, typer.Option("--poll-interval-seconds", help="Optional git ls-remote poll interval in seconds (0=off).")
    ] = 0,
    host: Annotated[str, typer.Option("--host", help="Bind host interface.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind TCP port.")] = 8081,
    eidos_binary: Annotated[str, typer.Option("--eidos-binary", help="Path to eidos CLI executable.")] = "eidos",
    api_token_env: Annotated[
        str, typer.Option("--api-token-env", help="Env var holding administrative Bearer token (FACTORY_API_TOKEN).")
    ] = "FACTORY_API_TOKEN",
    read_token_env: Annotated[
        str, typer.Option("--read-token-env", help="Env var holding read-only Bearer token (INDEX_READ_TOKEN).")
    ] = "INDEX_READ_TOKEN",
) -> None:
    """Start the DB-free multi-repo Eidos index snapshot, warm embedding, webhook, and context service."""
    try:
        import uvicorn

        from index_service import (
            EmbeddingServer,
            IndexSnapshotBuilder,
            ReadOnlyIndexService,
            RepoIndexConfig,
            build_index_http_app,
            load_repos_config_file,
        )
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-index' requires the 'eidos-factory-index-service' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    if repo is not None and not repo.is_dir():
        console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
        raise typer.Exit(code=1)
    clean_api_env = api_token_env.strip()
    clean_read_env = read_token_env.strip()
    admin_token_val = os.environ.get(clean_api_env, "").strip() if clean_api_env else ""
    if not admin_token_val:
        console.print(f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set.")
        raise typer.Exit(code=1)
    if clean_read_env and clean_read_env.upper() == clean_api_env.upper():
        console.print(
            f"[red]Error:[/red] --read-token-env ('{read_token_env}') must not match --api-token-env ('{api_token_env}')."
        )
        raise typer.Exit(code=1)
    read_token_val = os.environ.get(clean_read_env, "").strip() if clean_read_env else ""
    if read_token_val and hmac.compare_digest(read_token_val.encode("utf-8"), admin_token_val.encode("utf-8")):
        console.print(
            f"[red]Error:[/red] '{read_token_env}' must not reuse the identical token value as '{api_token_env}'."
        )
        raise typer.Exit(code=1)

    resolved_model_dir = model_dir
    if resolved_model_dir is None:
        env_model = os.environ.get("EIDOS_SEMANTIC_MODEL_DIR", "").strip()
        if env_model:
            resolved_model_dir = Path(env_model)

    initial_repos: list[RepoIndexConfig] = []
    eff_enable_embeddings = enable_embeddings
    eff_history_depth = history_depth
    eff_max_snapshots = max_snapshots
    eff_poll_interval = poll_interval_seconds
    if repos_config is not None:
        if not repos_config.is_file():
            console.print(f"[red]Error:[/red] Repos config file not found: {repos_config}")
            raise typer.Exit(code=1)
        try:
            globals_cfg, loaded_repos = load_repos_config_file(repos_config)
        except (OSError, ValueError) as exc:
            console.print(f"[red]Error:[/red] Invalid --repos-config: {exc}")
            raise typer.Exit(code=1) from exc
        initial_repos.extend(loaded_repos)
        if "enable_embeddings" in globals_cfg:
            eff_enable_embeddings = bool(globals_cfg["enable_embeddings"])
        if "history_depth" in globals_cfg:
            eff_history_depth = int(globals_cfg["history_depth"])
        if "max_snapshots" in globals_cfg:
            eff_max_snapshots = int(globals_cfg["max_snapshots"])
        if "poll_interval_seconds" in globals_cfg:
            eff_poll_interval = int(globals_cfg["poll_interval_seconds"])

    if repo is not None or repo_clone_url is not None:
        slug = (repo_slug or (f"local/{repo.resolve().name}" if repo is not None else "remote/repo")).strip()
        try:
            initial_repos.append(
                RepoIndexConfig(
                    repo_id=repo_id,
                    slug=slug,
                    forge=forge,
                    default_branch=default_branch,
                    clone_url=repo_clone_url,
                    local_path=str(repo.resolve()) if repo is not None else None,
                    token_env=git_token_env,
                    webhook_secret_env=webhook_secret_env,
                )
            )
        except ValueError as exc:
            console.print(f"[red]Error:[/red] Invalid repository flags: {exc}")
            raise typer.Exit(code=1) from exc

    try:
        builder = IndexSnapshotBuilder(
            snapshot_dir=snapshot_dir,
            eidos_binary=eidos_binary,
            model_dir=resolved_model_dir,
            enable_embeddings=eff_enable_embeddings,
            history_depth=eff_history_depth,
            max_snapshots=eff_max_snapshots,
            max_rebuild_queue=max_rebuild_queue,
            poll_interval_seconds=eff_poll_interval,
            repos=initial_repos,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    embed_server = EmbeddingServer(
        enabled=builder.enable_embeddings,
        eidos_binary=eidos_binary,
        model_dir=resolved_model_dir,
    )
    service = ReadOnlyIndexService(repo, snapshot_builder=builder, eidos_binary=eidos_binary)
    asgi_app = build_index_http_app(
        service,
        snapshot_builder=builder,
        embedding_server=embed_server,
        api_token_env=api_token_env,
        read_token_env=read_token_env,
    )
    uvicorn.run(asgi_app, host=host, port=port, log_level="info")


@app.command(name="build-index-snapshot", rich_help_panel="Hosting")
def build_index_snapshot(
    repo: Annotated[
        Path | None, typer.Option("--repo", help="Local Git repository path to build snapshot from.")
    ] = None,
    repo_id: Annotated[int, typer.Option("--repo-id", help="Target integer repository ID.")] = 1,
    repo_slug: Annotated[str, typer.Option("--repo-slug", help="Repository slug (owner/name).")] = "local/repo",
    repo_clone_url: Annotated[
        str | None, typer.Option("--repo-clone-url", help="Optional remote Git clone URL.")
    ] = None,
    default_branch: Annotated[str, typer.Option("--default-branch", help="Branch to snapshot.")] = "main",
    forge: Annotated[
        Literal["github", "gitlab", "bare_git"],
        typer.Option("--forge", help="Repository forge kind."),
    ] = "bare_git",
    git_token_env: Annotated[
        str | None, typer.Option("--git-token-env", help="Env var holding Git clone token.")
    ] = None,
    sha: Annotated[str | None, typer.Option("--sha", help="Optional specific commit SHA to snapshot.")] = None,
    snapshot_dir: Annotated[Path, typer.Option("--snapshot-dir", help="Destination snapshot store directory.")] = Path(
        ".eidos-factory-snapshots"
    ),
    eidos_binary: Annotated[str, typer.Option("--eidos-binary", help="Path to eidos CLI executable.")] = "eidos",
    enable_embeddings: Annotated[
        bool,
        typer.Option("--enable-embeddings/--no-enable-embeddings", help="Build Harrier ONNX embeddings in snapshot."),
    ] = False,
    model_dir: Annotated[
        Path | None, typer.Option("--model-dir", help="Directory containing Harrier ONNX weights.")
    ] = None,
    history_depth: Annotated[int, typer.Option("--history-depth", help="Git history depth (default 500).")] = 500,
    max_snapshots: Annotated[int, typer.Option("--max-snapshots", help="Retained snapshots per repo.")] = 5,
    as_json: Annotated[bool, typer.Option("--json", help="Emit snapshot manifest as JSON.")] = False,
) -> None:
    """Build and publish one verified compressed Eidos index snapshot from CLI or CI."""
    try:
        from index_service import IndexSnapshotBuilder, RepoIndexConfig
    except ModuleNotFoundError as exc:
        console.print(f"[red]Error:[/red] 'build-index-snapshot' requires 'eidos-factory-index-service' ({exc.name}).")
        raise typer.Exit(code=1) from exc

    if repo is None and not repo_clone_url:
        console.print("[red]Error:[/red] Provide either --repo or --repo-clone-url.")
        raise typer.Exit(code=1)
    if repo is not None and not repo.is_dir():
        console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
        raise typer.Exit(code=1)

    resolved_model_dir = model_dir
    if resolved_model_dir is None:
        env_model = os.environ.get("EIDOS_SEMANTIC_MODEL_DIR", "").strip()
        if env_model:
            resolved_model_dir = Path(env_model)

    try:
        repo_cfg = RepoIndexConfig(
            repo_id=repo_id,
            slug=repo_slug,
            forge=forge,
            default_branch=default_branch,
            clone_url=repo_clone_url,
            local_path=str(repo.resolve()) if repo is not None else None,
            token_env=git_token_env,
        )
        builder = IndexSnapshotBuilder(
            snapshot_dir=snapshot_dir,
            eidos_binary=eidos_binary,
            model_dir=resolved_model_dir,
            enable_embeddings=enable_embeddings,
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            repos=[repo_cfg],
            load_persisted_config=False,
        )
        manifest = builder.build_snapshot_sync(repo_id, sha=sha, branch=default_branch)
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(orjson.dumps(manifest.to_dict(), option=orjson.OPT_INDENT_2).decode("utf-8"))
        return

    table = Table(title="Eidos Index Snapshot Built")
    table.add_column("Field", style="cyan")
    table.add_column("Value")
    table.add_row("Repo ID", str(manifest.repo_id))
    table.add_row("Commit SHA", manifest.commit_sha)
    table.add_row("Schema Version", manifest.schema_version)
    table.add_row("Embedding Schema", manifest.embedding_schema_version or "(none)")
    table.add_row("Has Embeddings", str(manifest.has_embeddings))
    table.add_row("Uncompressed SHA-256", manifest.uncompressed_sha256)
    table.add_row("Uncompressed Bytes", str(manifest.uncompressed_bytes))
    table.add_row("Zstd Wire Bytes", str(manifest.wire_bytes_zstd))
    table.add_row("Gzip Wire Bytes", str(manifest.wire_bytes_gzip))
    console.print(table)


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
    repo: Annotated[
        Path | None,
        typer.Option(
            "--repo",
            help="Optional local repo checkout for single-repo dev; omit for dynamic multi-repo PostgreSQL cloning.",
        ),
    ] = None,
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
        typer.Option("--runner", help="Sandbox runner backend: local-docker or k8s."),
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
        typer.Option("--k8s-repo-clone-url", help="Optional https:// Git clone URL for large repos."),
    ] = None,
    holdout_dir: Annotated[
        Path | None,
        typer.Option("--holdout-dir", help="Optional out-of-repo holdout suite directory (local-docker runner only)."),
    ] = None,
    holdout_command: Annotated[
        list[str] | None,
        typer.Option("--holdout-command", help="Repeatable holdout command argv tokens."),
    ] = None,
    holdout_timeout: Annotated[
        int | None,
        typer.Option("--holdout-timeout", help="Holdout verification timeout in seconds (1-3600)."),
    ] = None,
    index_service_url: Annotated[
        str | None,
        typer.Option("--index-service-url", help="Optional HTTP base URL of index-service (or INDEX_SERVICE_URL)."),
    ] = None,
    api_token_env: Annotated[
        str,
        typer.Option("--api-token-env", help="Env var holding Bearer token for control-plane index-service requests."),
    ] = "FACTORY_API_TOKEN",
    index_read_token_env: Annotated[
        str,
        typer.Option(
            "--index-read-token-env",
            help="Env var holding read-only INDEX_READ_TOKEN forwarded to local-docker sandboxes (never FACTORY_API_TOKEN).",
        ),
    ] = "INDEX_READ_TOKEN",
    k8s_index_read_secret: Annotated[
        str | None,
        typer.Option(
            "--k8s-index-read-secret",
            help="Optional dedicated non-control Kubernetes Secret name holding INDEX_READ_TOKEN for sandbox Jobs.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print resolved env-driven worker topology without connecting.")
    ] = False,
) -> None:
    """Run Temporal control-plane and per-provider workers configured from PostgreSQL 18."""
    from pydantic import ValidationError

    from factory_core.contracts.index import validate_index_service_url
    from factory_core.contracts.workflows import provider_task_queue
    from factory_core.db.seed import DEFAULT_WORKER_IMAGE
    from factory_core.gatekeeper.holdout import DockerHoldoutConfig
    from factory_core.runner import K8sRunConfig

    try:
        import worker as _worker_pkg  # noqa: F401
    except ModuleNotFoundError as exc:
        console.print(
            f"[red]Error:[/red] 'serve-worker' requires the 'eidos-factory-worker' workspace package ({exc.name})."
        )
        raise typer.Exit(code=1) from exc

    if max_control_activities < 1:
        console.print("[red]Error:[/red] --max-control-activities must be >= 1.")
        raise typer.Exit(code=1)

    clean_read_env = index_read_token_env.strip()
    clean_api_env = api_token_env.strip()
    upper_read_env = clean_read_env.upper()
    if (
        not clean_read_env
        or upper_read_env == "FACTORY_API_TOKEN"
        or (clean_api_env and upper_read_env == clean_api_env.upper())
        or upper_read_env in FORBIDDEN_SANDBOX_ENV_KEYS
        or upper_read_env.startswith(FORBIDDEN_SANDBOX_ENV_PREFIXES)
    ):
        console.print(
            f"[red]Error:[/red] --index-read-token-env ('{clean_read_env}') must never reference "
            f"FACTORY_API_TOKEN, --api-token-env ('{clean_api_env}'), or a forbidden control-plane secret."
        )
        raise typer.Exit(code=1)

    if (holdout_dir is None) != (not holdout_command):
        console.print("[red]Error:[/red] Configure both --holdout-dir and --holdout-command together.")
        raise typer.Exit(code=1)
    if holdout_dir is not None and runner == "k8s":
        console.print(
            "[red]Error:[/red] Out-of-repo holdout execution requires Docker isolation and is not supported with --runner k8s."
        )
        raise typer.Exit(code=1)

    raw_index_url = (index_service_url or os.environ.get("INDEX_SERVICE_URL", "")).strip()
    resolved_index_url = ""
    if raw_index_url:
        try:
            resolved_index_url = validate_index_service_url(raw_index_url)
        except ValueError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    k8s_cfg: K8sRunConfig | None = None
    if runner == "k8s":
        try:
            k8s_cfg = K8sRunConfig(
                namespace=k8s_namespace,
                image=DEFAULT_WORKER_IMAGE,
                base_ref="origin/main",
                runtime_class_name=(k8s_runtime_class or "").strip() or None,
                worker_secret_name=k8s_worker_secret,
                repo_clone_url=(k8s_repo_clone_url or "").strip() or None,
                index_service_url=resolved_index_url or None,
                index_read_secret_name=(k8s_index_read_secret or "").strip() or None,
            )
        except ValidationError as exc:
            console.print(f"[red]Invalid Kubernetes runner configuration:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    temporal_address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233").strip() or "localhost:7233"
    temporal_namespace = os.environ.get("TEMPORAL_NAMESPACE", "default").strip() or "default"
    topology: dict[str, object] = {
        "config_backend": "postgresql",
        "temporal_address": temporal_address,
        "temporal_namespace": temporal_namespace,
        "max_control_activities": max_control_activities,
        "reviewer_provider": reviewer_provider,
        "reviewer_model": reviewer_model,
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
            "index_read_secret_name": k8s_cfg.index_read_secret_name,
        }
    if resolved_index_url:
        topology["index_service_url"] = resolved_index_url
        topology["index_read_token_env"] = index_read_token_env

    if dry_run:
        typer.echo(orjson.dumps(topology, option=orjson.OPT_INDENT_2).decode("utf-8"))
        return

    if repo is not None and not repo.is_dir():
        console.print(f"[red]Error:[/red] Repository directory not found: {repo}")
        raise typer.Exit(code=1)
    database_url = os.environ.get(database_url_env, "").strip()
    if not database_url:
        console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
        raise typer.Exit(code=1)
    if resolved_index_url and not os.environ.get(api_token_env, "").strip():
        console.print(
            f"[red]Error:[/red] Required API token env var '{api_token_env}' is not set for --index-service-url."
        )
        raise typer.Exit(code=1)

    from factory_core.db import (
        PostgresFactoryStateStore,
        build_factory_config_snapshot,
        create_postgres_engine,
        seed_factory_defaults,
    )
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

    async def _run() -> None:
        engine = create_postgres_engine(database_url)
        k8s_stage_runner: KubernetesStageSandboxRunner | None = None
        broker: GitHubForgeBroker | GitLabForgeBroker | None = None
        try:
            store = PostgresFactoryStateStore(engine)
            await seed_factory_defaults(
                store,
                temporal_address=temporal_address,
                temporal_namespace=temporal_namespace,
            )
            # Cold-start gracefully: wait until Setup Wizard enables at least one repo and provider.
            while True:
                settings = await store.get_factory_settings()
                repos = [r for r in await store.list_repos() if r.enabled]
                providers = await store.list_providers(include_disabled=False)
                if settings is not None and settings.setup_completed and repos and providers:
                    break
                console.print(
                    "[yellow]Waiting:[/yellow] Factory setup incomplete (need setup_completed=true, >=1 repo, >=1 provider)."
                )
                await asyncio.sleep(5.0)

            harnesses = await store.list_harnesses(include_disabled=False)
            h = harnesses[0] if harnesses else None
            cfg = build_factory_config_snapshot(
                settings=settings,
                repos=repos,
                providers=providers,
                harness_image=h.image if h is not None else DEFAULT_WORKER_IMAGE,
                default_timeout_seconds=h.default_timeout_seconds if h is not None else 1800,
                max_turns_per_stage=h.max_turns_per_stage if h is not None else 40,
                default_harness=h.name if h is not None else "goose",
            )
            if reviewer_provider is not None and reviewer_provider not in cfg.x_eidos.providers:
                console.print(f"[red]Error:[/red] --reviewer-provider '{reviewer_provider}' is not configured.")
                raise typer.Exit(code=1)
            extra_forbidden = {database_url_env}
            for repo_ref in cfg.repositories:
                if repo_ref.token_env:
                    extra_forbidden.add(repo_ref.token_env)
                if repo_ref.webhook_secret_env:
                    extra_forbidden.add(repo_ref.webhook_secret_env)
            if resolved_index_url and api_token_env.strip():
                extra_forbidden.add(api_token_env.strip())
            seen_queues: dict[str, str] = {}
            for name, pcfg in sorted(cfg.x_eidos.providers.items()):
                q = provider_task_queue(name, base_queue=cfg.x_eidos.temporal.task_queue)
                if q in seen_queues:
                    raise ValueError(f"Providers '{seen_queues[q]}' and '{name}' collide on queue '{q}'.")
                seen_queues[q] = name
                if is_forbidden_sandbox_env_key(pcfg.api_key_env, allow_api_key=True, extra_forbidden=extra_forbidden):
                    console.print(
                        f"[red]Error:[/red] Provider '{name}' apiKeyEnv '{pcfg.api_key_env}' must not reference a control-plane secret."
                    )
                    raise typer.Exit(code=1)

            primary_rec = repos[0]
            primary = cfg.repositories[0]
            if repo is not None:
                if primary.forge == "github":
                    token_env = primary.token_env or "GITHUB_TOKEN"
                    broker = GitHubForgeBroker(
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
            else:
                token_env = primary.token_env or ("GITHUB_TOKEN" if primary.forge == "github" else "GITLAB_TOKEN")

            resolved_reviewer_model = (reviewer_model or "").strip() or None
            if resolved_reviewer_model is None:
                agents = await store.list_agent_profiles(include_disabled=False)
                rev_agent = next((a for a in agents if a.role == "reviewer" and a.model), None)
                resolved_reviewer_model = rev_agent.model if rev_agent else None
            if not resolved_reviewer_model:
                console.print(
                    "[red]Error:[/red] Configure --reviewer-model or assign a model to the reviewer agent profile."
                )
                raise typer.Exit(code=1)

            artifact_store: PatchArtifactStoreProtocol = (
                PostgresPatchArtifactStore(store)
                if artifact_backend == "postgres"
                else PatchArtifactStore(artifact_dir)
            )
            static_index_repo_id = primary_rec.id if (repo is not None and resolved_index_url) else None
            sandbox_runner: SandboxRunnerProtocol
            if runner == "k8s":
                assert k8s_cfg is not None
                k8s_stage_runner = KubernetesStageSandboxRunner(
                    k8s_config=k8s_cfg.model_copy(
                        update={
                            "image": cfg.x_eidos.runners.prebaked_image,
                            "base_ref": cfg.x_eidos.base_ref,
                            "index_repo_id": static_index_repo_id,
                        }
                    )
                )
                sandbox_runner = k8s_stage_runner
            else:
                sandbox_runner = LocalDockerSandboxRunner(
                    docker_config=DockerRunConfig(
                        image=cfg.x_eidos.runners.prebaked_image,
                        base_ref=cfg.x_eidos.base_ref,
                        artifact_dir=artifact_dir / "sandbox-runs",
                        index_service_url=resolved_index_url or None,
                        index_read_token_env=index_read_token_env,
                        index_repo_id=static_index_repo_id,
                    )
                )
            index_svc = None
            if resolved_index_url:
                index_svc = HttpIndexBlastRadiusClient(resolved_index_url, api_token_env=api_token_env)
            elif repo is not None and (repo / "eidos").is_dir():
                try:
                    from index_service import ReadOnlyIndexService

                    index_svc = ReadOnlyIndexService(repo)
                except ModuleNotFoundError as exc:
                    if exc.name != "index_service":
                        raise
                    index_svc = None
            holdout_cfg: HoldoutConfig | None = None
            if holdout_dir is not None and holdout_command is not None:
                holdout_cfg = HoldoutConfig(
                    command=tuple(holdout_command),
                    suite_dir=holdout_dir,
                    timeout_seconds=holdout_timeout or 300,
                    docker_config=DockerHoldoutConfig(image=cfg.x_eidos.runners.prebaked_image),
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
                expected_repo_id=primary_rec.id if repo is not None else None,
                index_service=index_svc,
            )
            wave_driver = (
                GitWaveMergeDriver(
                    repo_path=repo,
                    base_ref=cfg.x_eidos.base_ref,
                    state_store=store,
                    forge_broker=broker,
                    repo_owner=primary.owner,
                    repo_name=primary.name,
                    fetch_remote=True,
                    git_token_env=token_env,
                )
                if repo is not None and broker is not None
                else None
            )
            activities = FactoryActivities(
                spec_allocator=SpecIdAllocator(store),
                lock_manager=LockManager(store),
                stage_executor=executor,
                state_store=store,
                wave_merge_driver=wave_driver,
                expected_repo_id=primary_rec.id if repo is not None else None,
                providers=cfg.x_eidos.providers,
            )
            temporal_cfg = cfg.x_eidos.temporal.model_copy(
                update={
                    "address": os.environ.get("TEMPORAL_ADDRESS", "").strip() or cfg.x_eidos.temporal.address,
                    "namespace": os.environ.get("TEMPORAL_NAMESPACE", "").strip() or cfg.x_eidos.temporal.namespace,
                }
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
                    if broker is not None:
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
    """Apply Alembic PostgreSQL schema migrations and idempotently seed first-boot defaults."""
    from factory_core.db import (
        PostgresFactoryStateStore,
        create_postgres_engine,
        run_upgrade,
        seed_factory_defaults,
    )

    database_url: str | None = None
    if not sql:
        database_url = os.environ.get(database_url_env, "").strip()
        if not database_url:
            console.print(f"[red]Error:[/red] Required database DSN env var '{database_url_env}' is not set.")
            raise typer.Exit(code=1)
    try:
        run_upgrade(revision, database_url=database_url, sql=sql)
        if not sql and database_url is not None and revision == "head":

            async def _seed() -> None:
                engine = create_postgres_engine(database_url)
                try:
                    await seed_factory_defaults(
                        PostgresFactoryStateStore(engine),
                        temporal_address=os.environ.get("TEMPORAL_ADDRESS", "localhost:7233").strip()
                        or "localhost:7233",
                        temporal_namespace=os.environ.get("TEMPORAL_NAMESPACE", "default").strip() or "default",
                    )
                finally:
                    await engine.dispose()

            asyncio.run(_seed())
    except Exception as exc:
        candidate = database_url or os.environ.get(database_url_env, "").strip()
        detail = _redact_dsn_secrets(str(exc), candidate)
        console.print(f"[red]Error:[/red] Migration failed: {detail}")
        raise typer.Exit(code=1) from exc


if __name__ == "__main__":  # pragma: no cover
    app()
