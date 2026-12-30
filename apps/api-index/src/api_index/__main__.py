"""Module entrypoint (`python -m api_index`) using stdlib argparse."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from api_index.api.app import serve_api_index


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for api-index."""
    parser = argparse.ArgumentParser(
        prog="python -m api_index",
        description="Start the stateless api-index HTTP server (port 8081).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host interface (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8081,
        help="Bind TCP port (default: 8081).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and launch the stateless api-index HTTP server."""
    args = build_parser().parse_args(argv)
    serve_api_index(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
