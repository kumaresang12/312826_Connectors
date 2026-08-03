"""``cf run --local`` — resolve and print the local dev harness wiring.

This subcommand is intentionally read-only in round 1/2 of Phase 6: it
parses ``deploy/local/docker-compose.yaml``, extracts the wire-facing
addresses (Postgres DSN, Kafka bootstrap, Vault addr, Jaeger OTLP
endpoint), and prints them. In ``--dry-run`` mode it does not shell out
to Docker at all — perfect for CI environments and for eyeballing the
wiring before you commit to launching containers.

Non-dry mode is scoped to "shell out to ``docker compose up`` and stream
its output"; if the docker binary isn't available, we say so and exit
cleanly rather than crashing.

The connector-name / capability plumbing is a placeholder here: we
print what would be run, but actually driving a connector against the
live harness is a follow-on iteration (needs a runtime-worker image
built from the workspace, which is beyond the doc scaffold this round
ships).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml  # noqa: F401  # imported for real in _load_compose
    _HAS_YAML = True
except ImportError:  # pragma: no cover
    _HAS_YAML = False


DEFAULT_COMPOSE = Path("deploy/local/docker-compose.yaml")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


@dataclass(frozen=True, slots=True)
class HarnessWiring:
    """The dev-harness endpoints ``cf run --local`` advertises."""

    postgres_dsn: str
    kafka_bootstrap: str
    vault_addr: str
    vault_token: str
    otlp_endpoint: str
    jaeger_ui: str

    def as_env(self) -> dict[str, str]:
        """Return the env-var dict a worker/connector needs to talk to the harness."""
        return {
            "CF_RUNTIME_POSTGRES_DSN": self.postgres_dsn,
            "CF_RUNTIME_KAFKA_BOOTSTRAP": self.kafka_bootstrap,
            "CF_RUNTIME_VAULT_ADDR": self.vault_addr,
            "CF_RUNTIME_VAULT_TOKEN": self.vault_token,
            "CF_RUNTIME_OTLP_ENDPOINT": self.otlp_endpoint,
        }


class HarnessError(Exception):
    """Raised when the compose file is missing or malformed."""


def add_run_subparser(subparsers: Any) -> None:
    """Register the ``run`` subcommand on an argparse ``_SubParsersAction``."""
    p = subparsers.add_parser(
        "run",
        help="Run a connector against the local dev harness.",
        description=(
            "Resolve deploy/local/docker-compose.yaml, print the resulting "
            "wiring, and optionally start the compose stack."
        ),
    )
    p.add_argument(
        "--local",
        action="store_true",
        help=(
            "Target the local Docker Compose harness (currently the only "
            "supported target)."
        ),
    )
    p.add_argument(
        "--compose-file",
        default=str(DEFAULT_COMPOSE),
        help=f"Path to the compose file (default: {DEFAULT_COMPOSE}).",
    )
    p.add_argument(
        "--connector",
        help="Connector name to run (informational until the runtime-worker image lands).",
    )
    p.add_argument(
        "--capability",
        help="Capability to invoke on the connector.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved wiring without launching containers.",
    )


def run_command(args: argparse.Namespace) -> int:
    """Entry point invoked by ``cf run``."""
    if not getattr(args, "local", False):
        print("cf run: --local is currently required", file=sys.stderr)
        return EXIT_USAGE

    compose_path = Path(args.compose_file)
    try:
        wiring = load_wiring(compose_path)
    except HarnessError as exc:
        print(f"cf run: {exc}", file=sys.stderr)
        return EXIT_ERROR

    _print_wiring(compose_path, wiring, connector=args.connector, capability=args.capability)

    if args.dry_run:
        print("cf run: --dry-run set; not starting containers.")
        return EXIT_OK

    docker = shutil.which("docker")
    if docker is None:
        print(
            "cf run: `docker` not found on PATH; re-run with --dry-run to just "
            "print the wiring.",
            file=sys.stderr,
        )
        return EXIT_ERROR

    cmd = [docker, "compose", "-f", str(compose_path), "up", "-d"]
    print(f"cf run: exec {' '.join(cmd)}")
    return subprocess.call(cmd)


# ---------------------------------------------------------------------------
# Wiring extraction
# ---------------------------------------------------------------------------


def load_wiring(compose_path: Path) -> HarnessWiring:
    if not compose_path.is_file():
        raise HarnessError(f"compose file not found: {compose_path}")
    if not _HAS_YAML:  # pragma: no cover - deps are in the dev extra
        raise HarnessError("pyyaml is required to parse the compose file")
    import yaml  # noqa: PLC0415

    raw = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("services"), dict):
        raise HarnessError(f"{compose_path}: not a valid compose file")

    services: dict[str, Any] = raw["services"]
    for required in ("postgres", "kafka", "vault", "jaeger"):
        if required not in services:
            raise HarnessError(f"{compose_path}: missing service {required!r}")

    pg_env = _env_of(services["postgres"])
    pg_port = _host_port(services["postgres"], "5432", default="5432")
    postgres_dsn = (
        f"postgresql://{pg_env.get('POSTGRES_USER', 'cf')}"
        f":{pg_env.get('POSTGRES_PASSWORD', 'cf')}"
        f"@localhost:{pg_port}"
        f"/{pg_env.get('POSTGRES_DB', 'cf')}"
    )

    kafka_port = _host_port(services["kafka"], "9092", default="9092")
    kafka_bootstrap = f"localhost:{kafka_port}"

    vault_port = _host_port(services["vault"], "8200", default="8200")
    vault_env = _env_of(services["vault"])
    vault_addr = f"http://localhost:{vault_port}"
    vault_token = str(vault_env.get("VAULT_DEV_ROOT_TOKEN_ID", "cf-dev-token"))

    jaeger_ui_port = _host_port(services["jaeger"], "16686", default="16686")
    jaeger_otlp_port = _host_port(services["jaeger"], "4318", default="4318")
    otlp_endpoint = f"http://localhost:{jaeger_otlp_port}"
    jaeger_ui = f"http://localhost:{jaeger_ui_port}"

    return HarnessWiring(
        postgres_dsn=postgres_dsn,
        kafka_bootstrap=kafka_bootstrap,
        vault_addr=vault_addr,
        vault_token=vault_token,
        otlp_endpoint=otlp_endpoint,
        jaeger_ui=jaeger_ui,
    )


def _env_of(service: dict[str, Any]) -> dict[str, str]:
    env = service.get("environment", {})
    if isinstance(env, list):
        pairs: dict[str, str] = {}
        for item in env:
            if "=" in str(item):
                k, _, v = str(item).partition("=")
                pairs[k] = v
        return pairs
    return {str(k): str(v) for k, v in dict(env).items()}


def _host_port(service: dict[str, Any], target_container_port: str, *, default: str) -> str:
    for mapping in service.get("ports", []):
        s = str(mapping)
        # Accept 'HOST:CONTAINER' and 'HOST:CONTAINER/proto'.
        if ":" not in s:
            continue
        host, _, tail = s.partition(":")
        container = tail.split("/", 1)[0]
        if container == target_container_port:
            return host
    return default


def _print_wiring(
    compose_path: Path,
    wiring: HarnessWiring,
    *,
    connector: str | None,
    capability: str | None,
) -> None:
    print(f"cf run: harness = {compose_path}")
    if connector:
        print(f"cf run: connector = {connector}")
    if capability:
        print(f"cf run: capability = {capability}")
    print("cf run: wiring:")
    for key, value in wiring.as_env().items():
        print(f"  {key}={value}")
    print(f"  # Jaeger UI: {wiring.jaeger_ui}")


__all__ = [
    "DEFAULT_COMPOSE",
    "HarnessError",
    "HarnessWiring",
    "add_run_subparser",
    "load_wiring",
    "run_command",
]
