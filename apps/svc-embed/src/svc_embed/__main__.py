"""Direct CLI entrypoint for running svc-embed via `python -m svc_embed`."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from svc_embed.api.app import serve_svc_embed


def main(argv: Sequence[str] | None = None) -> None:
    """Parse --host/--port CLI flags and start the svc-embed HTTP server."""
    parser = argparse.ArgumentParser(
        prog="python -m svc_embed",
        description="Start the DB-free warm Harrier ONNX embedding pool service (port 8082).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host interface (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8082, help="Bind TCP port (default: 8082).")
    args = parser.parse_args(argv)
    serve_svc_embed(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
