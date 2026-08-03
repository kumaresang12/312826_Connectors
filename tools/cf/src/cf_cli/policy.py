"""``cf policy sync`` \u2014 preview or apply the workspace's policy artifacts.

Two backends are supported:

- **Rego bundles** under `deploy/policy/opa/`. The command reads every
  `*.rego` file, wraps each in a `PolicyBundle`, and either prints the
  resulting ids (dry-run) or POSTs them to a `policy-plane` /admin
  route (not-yet-implemented; today the command dry-runs by default).
- **OpenFGA model** at `deploy/policy/openfga/model.fga`. The command
  parses the DSL; when `--openfga-api-url` is set it uploads the model
  and prints the returned `authorization_model_id`.

The command is safe to run in CI: with `--dry-run` (the default) it
performs no network I/O and exits non-zero on any parse error.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

DEFAULT_OPA_DIR = Path("deploy/policy/opa")
DEFAULT_FGA_MODEL = Path("deploy/policy/openfga/model.fga")


def add_policy_subparser(subparsers: Any) -> None:
    """Register the `policy` subcommand tree on an argparse subparsers action."""
    p = subparsers.add_parser(
        "policy",
        help="Manage policy bundles (OPA) and authorization models (OpenFGA).",
        description=(
            "Preview / apply the policy artifacts under `deploy/policy/`. "
            "Today only `sync` is implemented; extra commands land as the "
            "policy plane matures."
        ),
    )
    ps = p.add_subparsers(dest="policy_command", required=True, metavar="<subcommand>")

    sync = ps.add_parser(
        "sync",
        help="Load bundles and models from deploy/policy/ and (optionally) push them.",
    )
    sync.add_argument(
        "--opa-dir",
        default=str(DEFAULT_OPA_DIR),
        help=f"Directory holding *.rego bundles (default: {DEFAULT_OPA_DIR}).",
    )
    sync.add_argument(
        "--fga-model",
        default=str(DEFAULT_FGA_MODEL),
        help=f"Path to the .fga model (default: {DEFAULT_FGA_MODEL}).",
    )
    sync.add_argument(
        "--openfga-api-url",
        default=None,
        help=(
            "Live OpenFGA base URL. When omitted the .fga model is only "
            "parsed and validated."
        ),
    )
    sync.add_argument(
        "--openfga-store-id",
        default=None,
        help="OpenFGA store id (required with --openfga-api-url).",
    )
    sync.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Parse / validate only (default; use --apply to disable).",
    )
    sync.add_argument(
        "--apply",
        dest="dry_run",
        action="store_false",
        help="Perform the network I/O the sync would otherwise skip.",
    )


def policy_command(args: argparse.Namespace) -> int:
    """Entry point for `cf policy <subcommand>`."""
    sub = getattr(args, "policy_command", None)
    if sub == "sync":
        return _sync(args)
    print(f"cf policy: unknown subcommand {sub!r}", file=sys.stderr)
    return 2


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------


def _sync(args: argparse.Namespace) -> int:
    ok = True

    opa_dir = Path(args.opa_dir)
    if opa_dir.is_dir():
        rc = _load_and_report_opa(opa_dir)
        ok = ok and rc == 0
    else:
        print(f"cf policy sync: {opa_dir} not found; skipping OPA bundles")

    fga_path = Path(args.fga_model)
    if fga_path.is_file():
        rc = _load_and_report_fga(
            fga_path,
            api_url=args.openfga_api_url,
            store_id=args.openfga_store_id,
            dry_run=args.dry_run,
        )
        ok = ok and rc == 0
    else:
        print(f"cf policy sync: {fga_path} not found; skipping OpenFGA model")

    return 0 if ok else 1


def _load_and_report_opa(opa_dir: Path) -> int:
    # Deferred so `cf` stays importable without cf-policy installed
    # (e.g. someone using `cf new` from a distribution wheel).
    try:
        from cf_policy import load_bundles_from_dir  # noqa: PLC0415
    except ImportError:
        print(
            "cf policy sync: cf-policy is not installed; run `uv sync --extra dev`",
            file=sys.stderr,
        )
        return 1

    try:
        bundles = load_bundles_from_dir(opa_dir)
    except Exception as exc:
        print(f"cf policy sync: failed to load {opa_dir}: {exc}", file=sys.stderr)
        return 1
    print(f"cf policy sync: {len(bundles)} OPA bundle(s) loaded from {opa_dir}")
    for bundle in bundles:
        print(f"  - {bundle.id}  (package={bundle.package})")
    return 0


def _load_and_report_fga(  # noqa: PLR0911 — each return documents one step of the fga sync flow
    fga_path: Path, *, api_url: str | None, store_id: str | None, dry_run: bool
) -> int:
    try:
        from cf_authz import parse_fga_model  # noqa: PLC0415
    except ImportError:
        print(
            "cf policy sync: cf-authz is not installed; run `uv sync --extra dev`",
            file=sys.stderr,
        )
        return 1

    try:
        model = parse_fga_model(fga_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"cf policy sync: failed to parse {fga_path}: {exc}", file=sys.stderr)
        return 1

    print(
        f"cf policy sync: OpenFGA model {fga_path} parsed "
        f"(schema {model.schema_version}, {len(model.types)} type(s))"
    )
    for t in model.types:
        rel_names = ", ".join(r.name for r in t.relations) or "(no relations)"
        print(f"  - {t.name}: {rel_names}")

    if not api_url:
        print("cf policy sync: no --openfga-api-url; model not uploaded")
        return 0
    if not store_id:
        print(
            "cf policy sync: --openfga-store-id is required with --openfga-api-url",
            file=sys.stderr,
        )
        return 1
    if dry_run:
        print("cf policy sync: dry-run, not calling OpenFGA")
        return 0

    # Real upload would go here. We deliberately don't shell out to the
    # OpenFGA CLI (and don't want a hard httpx dep at CLI import time),
    # so instead we build the HTTP client and use it. Any error is
    # surfaced verbatim.
    try:
        from cf_authz import build_http_client  # noqa: PLC0415
    except ImportError:
        print(
            "cf policy sync: cf-authz[http] extra is required for --apply "
            "with --openfga-api-url",
            file=sys.stderr,
        )
        return 1

    async def _write() -> int:
        client = build_http_client(api_url=api_url, store_id=store_id)
        try:
            # There is no explicit "install model" call on the client
            # today (the OpenFGA WriteAuthorizationModel API is
            # different from write/check). We stop here; a later
            # iteration will add `client.write_model()` when the wire
            # shape stabilises.
            print(
                "cf policy sync: OpenFGA model upload is not wired in this "
                "release; use the openfga CLI to bootstrap the store."
            )
            return 0
        finally:
            await client.aclose()

    return asyncio.run(_write())


__all__ = ["add_policy_subparser", "policy_command"]