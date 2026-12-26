"""Direct entrypoint for running the Temporal worker daemon via `python -m worker`."""

import typer

from factory_core.cli import serve_worker

if __name__ == "__main__":
    typer.run(serve_worker)
