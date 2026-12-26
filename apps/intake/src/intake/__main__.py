"""Direct entrypoint for running the intake service via `python -m intake`."""

import typer

from factory_core.cli import serve_intake

if __name__ == "__main__":
    typer.run(serve_intake)
