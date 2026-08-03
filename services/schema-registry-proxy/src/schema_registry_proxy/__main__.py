"""Runnable entry point for ``python -m schema_registry_proxy``."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from schema_registry_proxy.app import create_app


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="schema-registry-proxy")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_SCHEMA_HOST", "0.0.0.0"),  # noqa: S104
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_SCHEMA_PORT", "8089")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_SCHEMA_LOG_LEVEL", "info"),
    )
    parser.add_argument("--check", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    app = create_app()
    if args.check:
        assert app is not None  # noqa: S101
        return 0
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
