"""Runnable entry point for ``python -m northbound_mcp``."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence

from northbound_mcp.app import create_app
from northbound_mcp.composition import (
    build_catalog_async,
    build_connection_provider,
    build_dispatcher,
)
from northbound_mcp.settings import Settings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="northbound-mcp")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_MCP_HOST", "0.0.0.0"),  # noqa: S104
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_MCP_PORT", "8084")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_MCP_LOG_LEVEL", "info"),
    )
    parser.add_argument("--check", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    # Composition root: seed the whitelisted tool catalog and, when a
    # control-plane URL is configured, the runtime-wired dispatcher.
    # Falls back to create_app's defaults (empty catalog + echo
    # dispatcher) when the CF_MCP_* knobs are unset.
    settings = Settings()
    # Reading manifests is async and happens once, before the server
    # starts serving: a tool that appears in ``tools/list`` should be
    # dispatchable on the first call, not after a warm-up.
    catalog = asyncio.run(build_catalog_async(settings))
    app = create_app(
        settings=settings,
        catalog=catalog,
        dispatcher=build_dispatcher(settings),
        connection_provider=build_connection_provider(settings),
    )
    if args.check:
        assert app is not None  # noqa: S101
        return 0
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
