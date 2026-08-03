"""The ``cf`` argparse entry point.

Subcommands
-----------
``cf new``       Scaffold a connector from a template.
``cf validate``  Load a connector's plugin class and call ``spec()``.
``cf test``      Run pytest for a connector directory.
``cf publish``   Thin shim over ``tools.publish_connector``.

Each subcommand has a small dedicated function so tests can call the
logic directly without going through argparse.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata as im
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from cf_cli.local import add_run_subparser, run_command
from cf_cli.doctor import add_doctor_subparser, doctor_command
from cf_cli.policy import add_policy_subparser, policy_command
from cf_cli.templates import (
    MissingVariableError,
    UnknownTemplateError,
    UnknownVariableError,
    get_template,
    iter_templates,
    render_template,
)

# The connector-framework entry-point group. Duplicated (rather than
# imported from runtime_worker.loader) so ``cf`` stays a leaf CLI with
# zero non-stdlib deps.
ENTRY_POINT_GROUP = "connector_framework.plugins"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_ERROR = 1


# ---------------------------------------------------------------------------
# Public: build_parser + main
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cf",
        description="Developer CLI for the connector framework.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # cf new -----------------------------------------------------------------
    p_new = sub.add_parser(
        "new",
        help="Scaffold a new connector from a template.",
        description=(
            "Materialise a template into a directory. Use --list-templates "
            "to see what's installed."
        ),
    )
    p_new.add_argument(
        "target",
        nargs="?",
        help="Target directory for the new connector.",
    )
    p_new.add_argument(
        "--template",
        "-t",
        help="Template name (see --list-templates).",
    )
    p_new.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="Template variable override. May be repeated.",
    )
    p_new.add_argument(
        "--from-openapi",
        metavar="SPEC",
        help=(
            "Path to an OpenAPI 3 document. Forces --template rest-pull and "
            "seeds config variables from the spec's info block."
        ),
    )
    p_new.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the target directory if it already exists.",
    )
    p_new.add_argument(
        "--list-templates",
        action="store_true",
        help="Print installed templates and exit.",
    )

    # cf validate ------------------------------------------------------------
    p_val = sub.add_parser(
        "validate",
        help="Load a connector plugin and validate its spec().",
        description=(
            "Import the plugin declared by --entry-point (or the single one "
            "declared under --package-dir/pyproject.toml) and call spec()."
        ),
    )
    p_val.add_argument(
        "--entry-point",
        help="Entry point name to load (defaults to the wheel's sole entry).",
    )
    p_val.add_argument(
        "--package-dir",
        default=".",
        help="Path to the connector's package root (default: cwd).",
    )

    # cf test ----------------------------------------------------------------
    p_test = sub.add_parser(
        "test",
        help="Run pytest for a connector directory.",
    )
    p_test.add_argument(
        "--package-dir",
        default=".",
        help="Path to the connector's package root (default: cwd).",
    )
    p_test.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="Extra args forwarded to pytest (prefix with --).",
    )

    # cf publish -------------------------------------------------------------
    p_pub = sub.add_parser(
        "publish",
        help="Publish a signed wheel to the control plane (delegates to tools.publish_connector).",
    )
    p_pub.add_argument("publish_args", nargs=argparse.REMAINDER)

    # cf run -----------------------------------------------------------------
    add_run_subparser(sub)

    # cf policy --------------------------------------------------------------
    add_policy_subparser(sub)

    # cf doctor --------------------------------------------------------------
    add_doctor_subparser(sub)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "new":
        return _cmd_new(args)
    if args.command == "validate":
        return _cmd_validate(args)
    if args.command == "test":
        return _cmd_test(args)
    if args.command == "publish":
        return _cmd_publish(args)
    if args.command == "run":
        return run_command(args)
    if args.command == "policy":
        return policy_command(args)
    if args.command == "doctor":
        return doctor_command(args)
    parser.error(f"unknown command: {args.command}")
    return EXIT_USAGE


# ---------------------------------------------------------------------------
# cf new
# ---------------------------------------------------------------------------


def _cmd_new(args: argparse.Namespace) -> int:
    if args.list_templates:
        for t in iter_templates():
            print(f"{t.name:<16} {t.description}")
        return EXIT_OK

    if args.target is None:
        print("cf new: TARGET is required (or pass --list-templates)", file=sys.stderr)
        return EXIT_USAGE

    variables = _parse_vars(args.var)

    template_name = args.template
    if args.from_openapi is not None:
        # --from-openapi implies rest-pull and seeds variables from the spec.
        # The codegen module is optional and imported lazily so plain
        # ``cf new`` never pays for it.
        from cf_cli.openapi import variables_from_openapi  # noqa: PLC0415

        seeded = variables_from_openapi(Path(args.from_openapi))
        # Explicit --var overrides always win over the spec.
        for k, v in seeded.items():
            variables.setdefault(k, v)
        template_name = template_name or "rest-pull"

    if template_name is None:
        print("cf new: --template is required (or use --from-openapi)", file=sys.stderr)
        return EXIT_USAGE

    try:
        template = get_template(template_name)
    except UnknownTemplateError as exc:
        print(f"cf new: {exc}", file=sys.stderr)
        return EXIT_ERROR

    target_dir = Path(args.target)
    try:
        written = render_template(
            template, variables, target_dir=target_dir, overwrite=args.force
        )
    except (MissingVariableError, UnknownVariableError, FileExistsError) as exc:
        print(f"cf new: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(f"cf new: wrote {len(written)} files under {target_dir}")
    return EXIT_OK


def _parse_vars(raw: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in raw:
        if "=" not in item:
            raise SystemExit(
                f"cf new: bad --var {item!r}; expected NAME=VALUE"
            )
        name, _, value = item.partition("=")
        parsed[name.strip()] = value
    return parsed


# ---------------------------------------------------------------------------
# cf validate
# ---------------------------------------------------------------------------


def _cmd_validate(args: argparse.Namespace) -> int:
    entry_points = list(im.entry_points(group=ENTRY_POINT_GROUP))
    if not entry_points:
        print(
            "cf validate: no plugins found in group "
            f"{ENTRY_POINT_GROUP!r}. Is the connector installed?",
            file=sys.stderr,
        )
        return EXIT_ERROR

    name = args.entry_point
    if name is None:
        if len(entry_points) > 1:
            names = sorted(ep.name for ep in entry_points)
            print(
                "cf validate: multiple plugins installed; pick one with "
                f"--entry-point (available: {names})",
                file=sys.stderr,
            )
            return EXIT_USAGE
        chosen = entry_points[0]
    else:
        picks = [ep for ep in entry_points if ep.name == name]
        if not picks:
            print(f"cf validate: no plugin named {name!r} is installed", file=sys.stderr)
            return EXIT_ERROR
        chosen = picks[0]

    try:
        cls = chosen.load()
        instance = cls()
        # We can't ``await`` here without wrapping asyncio; drive spec()
        # through asyncio.run so the check is fully synchronous from the
        # caller's perspective.
        import asyncio  # noqa: PLC0415

        pkg = asyncio.run(instance.spec())
    except Exception as exc:
        print(f"cf validate: {chosen.name}: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
        return EXIT_ERROR

    print(f"cf validate: {chosen.name}: OK  (spec.name={pkg.name!r} version={pkg.version!r})")
    return EXIT_OK


# ---------------------------------------------------------------------------
# cf test
# ---------------------------------------------------------------------------


def _cmd_test(args: argparse.Namespace) -> int:
    package_dir = Path(args.package_dir).resolve()
    tests_dir = package_dir / "tests"
    if not tests_dir.is_dir():
        print(f"cf test: no tests/ under {package_dir}", file=sys.stderr)
        return EXIT_ERROR

    # Forwarded pytest args come in with a leading '--' from argparse.REMAINDER.
    forwarded = [a for a in args.pytest_args if a != "--"]
    cmd = [sys.executable, "-m", "pytest", str(tests_dir), *forwarded]
    return subprocess.call(cmd)


# ---------------------------------------------------------------------------
# cf publish
# ---------------------------------------------------------------------------


def _cmd_publish(args: argparse.Namespace) -> int:
    # Import lazily: the publish helper depends on httpx, which is a
    # workspace-installed package but not something `cf --help` should pay for.
    try:
        publisher = importlib.import_module("tools.publish_connector")
    except ImportError as exc:
        print(f"cf publish: {exc}", file=sys.stderr)
        return EXIT_ERROR

    forwarded = [a for a in args.publish_args if a != "--"]
    # publish_connector.main() takes argv; give it exactly what the user did.
    rc: Any = publisher.main(forwarded)  # type: ignore[attr-defined]
    if isinstance(rc, int):
        return rc
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
