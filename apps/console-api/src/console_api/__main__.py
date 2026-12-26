"""Direct entrypoint for running the Console Ops API via `python -m console_api`."""

import typer

from factory_core.cli import serve_console_api

if __name__ == "__main__":
    typer.run(serve_console_api)
