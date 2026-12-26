"""Direct entrypoint for running the index service via `python -m index_service`."""

import typer

from factory_core.cli import serve_index

if __name__ == "__main__":
    typer.run(serve_index)
