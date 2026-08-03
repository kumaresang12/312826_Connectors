"""Runnable entry point for ``python -m northbound_events``.

Boots the northbound-events ASGI app on env-configured host/port and
supports ``--check`` for container healthchecks / CI import proof.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from northbound_events.app import create_app


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="northbound-events")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_NORTHBOUND_EVENTS_HOST", "0.0.0.0"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_NORTHBOUND_EVENTS_PORT", "8082")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_NORTHBOUND_EVENTS_LOG_LEVEL", "info"),
    )
    parser.add_argument("--check", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    app = create_app()
    if args.check:
        assert app is not None
        return 0
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
