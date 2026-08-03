"""cf — the connector-framework developer CLI.

Phase 6, round 1. Implements the four DX subcommands used every day by
connector authors:

- ``cf new``       — scaffold a new connector from a template.
- ``cf validate``  — sanity-check a connector's manifest and imports.
- ``cf test``      — run the connector's pytest suite.
- ``cf publish``   — delegate to ``tools.publish_connector`` (CI helper).

Two non-goals for round 1:

- ``cf run --local`` (depends on the docker-compose harness) is Phase 6
  round 2.
- ``cf new --from-openapi`` codegen is round 1d, wired here as a flag
  on ``new`` and implemented in ``cf.openapi``.

The CLI is intentionally stdlib-only. Typer would be prettier but adds
a dependency the workspace can't install offline right now; argparse
gives us the same public shape (subcommands, ``--help``, exit codes)
without any wheel to install.
"""

from cf_cli.app import build_parser, main
from cf_cli.templates import Template, iter_templates, render_template

__all__ = [
    "Template",
    "build_parser",
    "iter_templates",
    "main",
    "render_template",
]

__version__ = "0.1.0"
