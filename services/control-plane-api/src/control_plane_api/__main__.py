"""Runnable entry point for ``python -m control_plane_api``.

The composition root is intentionally tiny: it defers every decision
(repository backend, OPA client, quotas, …) to :func:`create_app`,
which already reads ``CF_CONTROL_*`` env vars. This module only owns:

* argv parsing for host/port/log-level (env-overridable),
* a ``--check`` flag that constructs the app and exits 0 without
  binding a socket — used by the container's healthcheck and by CI
  to prove the composition root imports cleanly,
* the uvicorn boot.

Kept in-service (rather than a shared helper) so each service's boot
path is transparent when debugging a container that won't start.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from control_plane_api.app import create_app


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="control-plane-api")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_CONTROL_HOST", "0.0.0.0"),  # noqa: S104
        help="Bind host (default: 0.0.0.0, env: CF_CONTROL_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_CONTROL_PORT", "8080")),
        help="Bind port (default: 8080, env: CF_CONTROL_PORT).",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_CONTROL_LOG_LEVEL", "info"),
        help="uvicorn log level (default: info, env: CF_CONTROL_LOG_LEVEL).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build the app and exit 0 without binding a socket.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    # Build the app once — this exercises settings + optional backend
    # imports (SQLAlchemy, httpx clients) before we bind a port so a
    # misconfigured container fails loudly at startup, not on first
    # request.
    app = create_app()

    if args.check:
        # `app` is unused past this point; the point of --check is
        # proving construction succeeded.
        assert app is not None  # noqa: S101 -- defensive; app is never None
        return 0

    # Deferred so `--check` doesn't need uvicorn installed.
    import uvicorn

    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=args.log_level,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry
    sys.exit(main())
