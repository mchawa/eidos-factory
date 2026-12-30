"""Direct CLI entrypoint for running worker-indexer via `python -m worker_indexer`."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from worker_indexer.services.worker import serve_worker_indexer


def build_parser() -> argparse.ArgumentParser:
    """Build the stdlib argparse CLI for worker-indexer."""
    parser = argparse.ArgumentParser(
        prog="python -m worker_indexer",
        description="Start the stateless Eidos snapshot indexing worker, poller, and :8083 ops server.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host interface for the :8083 ops/health/metrics server (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8083,
        help="Bind TCP port for the ops/health/metrics server (default: 8083).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and start the worker-indexer daemon."""
    args = build_parser().parse_args(argv)
    serve_worker_indexer(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
