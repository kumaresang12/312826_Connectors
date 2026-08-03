"""Runnable entry point for ``python -m northbound_rest``."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from northbound_rest.app import create_app
from northbound_rest.composition import build_composition


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="northbound-rest")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_NR_HOST", "0.0.0.0"),  # noqa: S104
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_NR_PORT", "8081")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_NR_LOG_LEVEL", "info"),
    )
    parser.add_argument("--check", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    comp = build_composition()
    app = create_app(
        dispatcher=comp.dispatcher,
        registry=comp.registry,
        resolver=comp.resolver,
        engine=comp.engine,
    )

    if args.check:
        assert app is not None  # noqa: S101
        return 0

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
