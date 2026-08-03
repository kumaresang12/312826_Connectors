"""Structural validation for ``deploy/local/docker-compose.yaml``.

The harness itself can't run in CI (no docker daemon), but its shape
CAN be validated with a stdlib+pyyaml parse. This test guards against
someone reshuffling services or removing a port that the CLI + the
compose consumers expect.

Two layers of assertion:

1. Infra services — Postgres, Kafka + Zookeeper, Vault, Jaeger — are
   present, expose their well-known host ports, and (except zookeeper
   which is internal) have healthchecks.

2. Application services — the 11 runnable planes in this workspace —
   each build from ``deploy/local/services.Dockerfile`` with matching
   SERVICE + MODULE build-args, expose the port allocated in the
   compose header comment, and (for the ASGI services) advertise a
   host port.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

COMPOSE_PATH = Path(__file__).resolve().parents[1] / "docker-compose.yaml"

INFRA_SERVICES = {
    "postgres",
    "zookeeper",
    "kafka",
    "vault",
    "jaeger",
}

# service_name -> expected SERVICE build-arg (== dir under services/).
APP_SERVICES: dict[str, str] = {
    "control-plane-api": "control-plane-api",
    "scheduler": "scheduler",
    "northbound-rest": "northbound-rest",
    "northbound-events": "northbound-events",
    "northbound-webhooks": "northbound-webhooks",
    "northbound-mcp": "northbound-mcp",
    "approvals": "approvals",
    "policy-plane": "policy-plane",
    "dlp": "dlp",
    "dlq-replay": "dlq-replay",
    "southbound-events": "southbound-events",
    "schema-registry-proxy": "schema-registry-proxy",
    "runtime-worker": "runtime-worker",
    "retry-orchestrator": "retry-orchestrator",
    "package-seeder": "package-seeder",
    # Profile-gated durable ingestion worker (Workstream C). Service name
    # differs from the SERVICE build-arg (dir under services/): ingestion.
    "ingestion-worker": "ingestion",
    }

# service_name -> expected Python module (importable, underscored).
APP_MODULES: dict[str, str] = {
    "control-plane-api": "control_plane_api",
    "scheduler": "scheduler",
    "northbound-rest": "northbound_rest",
    "northbound-events": "northbound_events",
    "northbound-webhooks": "northbound_webhooks",
    "northbound-mcp": "northbound_mcp",
    "approvals": "approvals",
    "policy-plane": "policy_plane",
    "dlp": "dlp",
    "dlq-replay": "dlq_replay",
    "southbound-events": "southbound_events",
    "schema-registry-proxy": "schema_registry_proxy",
    "runtime-worker": "runtime_worker",
    "retry-orchestrator": "retry_orchestrator",
    "package-seeder": "package_seeder",
    "ingestion-worker": "ingestion",
    }

# service_name -> host port. runtime-worker has none (background loop).
APP_PORTS: dict[str, str | None] = {
    "control-plane-api": "8080",
    "northbound-rest": "8081",
    "northbound-events": "8082",
    "northbound-webhooks": "8083",
    "northbound-mcp": "8084",
    "approvals": "8085",
    "policy-plane": "8086",
    "dlp": "8087",
    "dlq-replay": "8088",
    "schema-registry-proxy": "8089",
    "scheduler": "8090",
    "southbound-events": "8093",
    "runtime-worker": None,
    "retry-orchestrator": None,
    "package-seeder": None,
    "ingestion-worker": None,
    }

REQUIRED_INFRA_PORTS = {
    "postgres": {"5432"},
    "kafka": {"9092"},
    "vault": {"8200"},
    "jaeger": {"16686", "4317", "4318"},
}


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


def _host_port(mapping: str) -> str:
    return mapping.split(":", 1)[0]


def _env_map(svc: dict[str, Any]) -> dict[str, str]:
    """Normalise ``environment`` (dict or list-of-KV) into a dict."""
    env = svc.get("environment", {}) or {}
    if isinstance(env, list):
        return dict(item.split("=", 1) for item in env if "=" in item)
    return {str(k): str(v) for k, v in env.items()}


# ---------------------------------------------------------------------------
# Compose-level shape
# ---------------------------------------------------------------------------


class TestComposeShape:
    def test_file_parses(self) -> None:
        assert COMPOSE_PATH.is_file(), COMPOSE_PATH

    def test_services_block_present(self, compose: dict[str, Any]) -> None:
        assert isinstance(compose.get("services"), dict)

    def test_all_infra_services_declared(self, compose: dict[str, Any]) -> None:
        declared = set(compose["services"])
        missing = INFRA_SERVICES - declared
        assert not missing, f"missing infra services: {sorted(missing)}"

    def test_all_app_services_declared(self, compose: dict[str, Any]) -> None:
        declared = set(compose["services"])
        missing = set(APP_SERVICES) - declared
        assert not missing, f"missing app services: {sorted(missing)}"

    @pytest.mark.parametrize("service_name", sorted(REQUIRED_INFRA_PORTS))
    def test_infra_ports_exposed(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        svc = compose["services"][service_name]
        exposed = {_host_port(str(p)) for p in svc.get("ports", [])}
        missing = REQUIRED_INFRA_PORTS[service_name] - exposed
        assert not missing, (
            f"{service_name}: missing host port(s) {sorted(missing)}"
        )


class TestVaultPersistence:
    """Vault must not be in dev mode.

    Dev mode is in-memory, so every restart wiped the KV store while the
    connections in Postgres kept their ``vault://`` refs — every run then
    failed with ``InvalidPath`` until someone re-seeded by hand. Credentials
    entered in the console wizard were lost outright, since nothing mirrors
    them into the seed fixtures.
    """

    def test_not_running_in_dev_mode(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["vault"])
        dev_keys = [k for k in env if k.startswith("VAULT_DEV")]
        assert not dev_keys, f"vault back in dev mode via {dev_keys}"

    def test_data_directory_is_a_named_volume(
        self, compose: dict[str, Any]
    ) -> None:
        mounts = [str(m) for m in compose["services"]["vault"].get("volumes", [])]
        assert any(m.startswith("vault_data:") for m in mounts), mounts

    def test_named_volume_is_declared(self, compose: dict[str, Any]) -> None:
        assert "vault_data" in (compose.get("volumes") or {})

    def test_storage_backend_is_file(self) -> None:
        config = (COMPOSE_PATH.parent / "vault" / "config.hcl").read_text(
            encoding="utf-8"
        )
        assert 'storage "file"' in config
        assert 'path = "/vault/file"' in config


class TestHealthchecks:
    @pytest.mark.parametrize(
        "service_name",
        sorted(INFRA_SERVICES - {"zookeeper"}),
    )
    def test_backend_services_have_healthchecks(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        svc = compose["services"][service_name]
        hc = svc.get("healthcheck")
        assert isinstance(hc, dict), f"{service_name}: missing healthcheck block"
        assert "test" in hc


# ---------------------------------------------------------------------------
# Application services
# ---------------------------------------------------------------------------


class TestApplicationServices:
    @pytest.mark.parametrize("service_name", sorted(APP_SERVICES))
    def test_builds_from_shared_dockerfile(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        svc = compose["services"][service_name]
        build = svc.get("build")
        assert isinstance(build, dict), (
            f"{service_name}: missing 'build' block"
        )
        # Compose merges YAML anchors before parsing; the dockerfile
        # key must point at the shared recipe.
        assert build.get("dockerfile") == "deploy/local/services.Dockerfile", (
            f"{service_name}: unexpected dockerfile {build.get('dockerfile')!r}"
        )

    @pytest.mark.parametrize("service_name", sorted(APP_SERVICES))
    def test_service_and_module_args_match_table(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        svc = compose["services"][service_name]
        args = (svc.get("build") or {}).get("args") or {}
        assert args.get("SERVICE") == APP_SERVICES[service_name], (
            f"{service_name}: SERVICE={args.get('SERVICE')!r}, "
            f"expected {APP_SERVICES[service_name]!r}"
        )
        assert args.get("MODULE") == APP_MODULES[service_name], (
            f"{service_name}: MODULE={args.get('MODULE')!r}, "
            f"expected {APP_MODULES[service_name]!r}"
        )

    @pytest.mark.parametrize(
        "service_name",
        sorted(name for name, port in APP_PORTS.items() if port is not None),
    )
    def test_host_port_matches_table(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        svc = compose["services"][service_name]
        exposed = {_host_port(str(p)) for p in svc.get("ports", [])}
        expected = APP_PORTS[service_name]
        assert expected in exposed, (
            f"{service_name}: expected host port {expected!r}, "
            f"got {sorted(exposed)}"
        )

    def test_runtime_worker_exposes_no_host_port(
        self, compose: dict[str, Any]
    ) -> None:
        svc = compose["services"]["runtime-worker"]
        # Loop-only service; either 'ports' is missing or empty.
        assert not svc.get("ports"), (
            "runtime-worker must not expose a host port"
        )


class TestRuntimeWorkerWiring:
    def test_depends_on_backends(self, compose: dict[str, Any]) -> None:
        worker = compose["services"]["runtime-worker"]
        deps = worker.get("depends_on")
        assert isinstance(deps, dict), deps
        for backend in ("postgres", "kafka", "vault"):
            entry = deps.get(backend)
            assert (
                isinstance(entry, dict)
                and entry.get("condition") == "service_healthy"
            ), f"runtime-worker must gate on {backend} being service_healthy"

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["runtime-worker"])
        required = {
            "CF_WORKER_NODE_ID",
            "CF_WORKER_BUS_BACKEND",
            "CF_WORKER_KAFKA_BOOTSTRAP_SERVERS",
            "CF_WORKER_KAFKA_GROUP_ID",
            "CF_WORKER_KAFKA_CONNECTORS",
            # The worker reads CF_WORKER_-prefixed settings, so these are
            # the names that actually wire the Vault-backed SecretResolver
            # (the old CF_RUNTIME_VAULT_* names were a no-op). Required so
            # the postgres-cdc demo can resolve its DB password from Vault.
            "CF_WORKER_VAULT_BROKER_URL",
            "CF_WORKER_VAULT_BROKER_TOKEN",
        }
        missing = required - env.keys()
        assert not missing, f"runtime-worker env missing {sorted(missing)}"

    def test_runs_via_python_dash_m(self, compose: dict[str, Any]) -> None:
        worker = compose["services"]["runtime-worker"]
        cmd = worker.get("command")
        assert cmd, "runtime-worker must override command to skip --port"
        joined = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert "python -m runtime_worker" in joined, (
            f"runtime-worker command does not invoke python -m runtime_worker: {cmd!r}"
        )


class TestRetryOrchestratorWiring:
    """Self-healing retry loop (A-P2).

    A background loop (no HTTP surface) that consumes cf.results.*/cf.runs.*,
    re-enqueues retryable failures with backoff, and dead-letters on
    exhaustion. Must gate on kafka + postgres being healthy, run via
    ``python -m retry_orchestrator``, and carry the CF_RETRY_* env the
    settings read. A one-shot migrate container gates its boot on the
    retry_runs schema existing.
    """

    def test_declared(self, compose: dict[str, Any]) -> None:
        assert "retry-orchestrator" in compose["services"]
        assert "retry-orchestrator-migrate" in compose["services"]

    def test_exposes_no_host_port(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["retry-orchestrator"]
        assert not svc.get("ports"), "retry-orchestrator must not expose a host port"

    def test_depends_on_backends(self, compose: dict[str, Any]) -> None:
        deps = compose["services"]["retry-orchestrator"].get("depends_on") or {}
        for backend in ("kafka", "postgres"):
            entry = deps.get(backend)
            assert (
                isinstance(entry, dict)
                and entry.get("condition") == "service_healthy"
            ), f"retry-orchestrator must gate on {backend} being service_healthy"
        migrate = deps.get("retry-orchestrator-migrate")
        assert (
            isinstance(migrate, dict)
            and migrate.get("condition") == "service_completed_successfully"
        ), "retry-orchestrator must gate on its migrate completing"

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["retry-orchestrator"])
        required = {
            "CF_RETRY_KAFKA_BOOTSTRAP_SERVERS",
            "CF_RETRY_CONNECTORS",
            "CF_RETRY_DATABASE_URL",
            "CF_RETRY_MAX_ATTEMPTS",
        }
        missing = required - env.keys()
        assert not missing, f"retry-orchestrator env missing {sorted(missing)}"

    def test_runs_via_python_dash_m(self, compose: dict[str, Any]) -> None:
        cmd = compose["services"]["retry-orchestrator"].get("command")
        assert cmd, "retry-orchestrator must override command to skip --port"
        joined = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert "python -m retry_orchestrator" in joined, (
            f"retry-orchestrator command does not invoke python -m "
            f"retry_orchestrator: {cmd!r}"
        )

    def test_migrate_restarts_never(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["retry-orchestrator-migrate"]
        assert str(svc.get("restart")) == "no", (
            f"retry-orchestrator-migrate restart must be 'no', got {svc.get('restart')!r}"
        )


class TestSouthboundEventsWiring:
    """Inbound event intake (landscape row L2).

    Drains vendor events (ServiceNow incidents/alerts) that arrive via the
    client's own AWS ingress, dedups them, and republishes them onto the
    tenant's event topic. A one-shot migrate container gates its boot on
    the inbound_seen_events schema existing.
    """

    def test_declared(self, compose: dict[str, Any]) -> None:
        assert "southbound-events" in compose["services"]
        assert "southbound-events-migrate" in compose["services"]

    def test_migrate_restarts_never(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["southbound-events-migrate"]
        assert str(svc.get("restart")) == "no", (
            f"southbound-events-migrate restart must be 'no', got "
            f"{svc.get('restart')!r}"
        )

    def test_depends_on_backends(self, compose: dict[str, Any]) -> None:
        deps = compose["services"]["southbound-events"].get("depends_on") or {}
        postgres = deps.get("postgres")
        assert (
            isinstance(postgres, dict)
            and postgres.get("condition") == "service_healthy"
        ), "southbound-events must gate on postgres being service_healthy"
        migrate = deps.get("southbound-events-migrate")
        assert (
            isinstance(migrate, dict)
            and migrate.get("condition") == "service_completed_successfully"
        ), "southbound-events must gate on its migrate completing"

    def test_attribution_env_is_set(self, compose: dict[str, Any]) -> None:
        """The service refuses to boot without tenant + connection.

        Inbound payloads carry no reliable attribution, so these are
        configured rather than inferred. Omitting them fails the
        ``--check`` healthcheck, not just the first event — hence the
        assertion here rather than at runtime.
        """
        env = _env_map(compose["services"]["southbound-events"])
        for key in ("CF_SOUTHBOUND_TENANT", "CF_SOUTHBOUND_CONNECTION_ID"):
            assert env.get(key), (
                f"southbound-events env missing {key}; the container will "
                f"never report healthy without it"
            )

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["southbound-events"])
        required = {
            "CF_SOUTHBOUND_EVENTS_HOST",
            "CF_SOUTHBOUND_EVENTS_PORT",
            "CF_SOUTHBOUND_DATABASE_URL",
            "CF_SOUTHBOUND_PUBLISH_BASE_URL",
        }
        missing = required - env.keys()
        assert not missing, f"southbound-events env missing {sorted(missing)}"

    def test_publishes_at_northbound_events(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["southbound-events"])
        assert env["CF_SOUTHBOUND_PUBLISH_BASE_URL"] == "http://northbound-events:8082"

    def test_no_queue_configured_locally(self, compose: dict[str, Any]) -> None:
        """Local runs use the in-memory source, not SQS.

        There is no SQS in the local stack, so leaving the queue URL unset
        is deliberate: the service falls back to an in-memory source and
        the lane is driven through ``/v1/inbound/replay``. If someone sets
        a queue URL here the container will sit in a poll loop against an
        endpoint that does not exist.
        """
        env = _env_map(compose["services"]["southbound-events"])
        assert not env.get("CF_SOUTHBOUND_QUEUE_URL"), (
            "southbound-events must not point at a queue in the local stack"
        )


class TestControlPlaneGatewayWiring:
    """The console reaches every satellite through control-plane-api.

    ``routers/proxy.py`` forwards ``/v1/<prefix>/*`` to the matching
    upstream URL held on ``Settings``. If any URL is unset the console
    surfaces a ProblemDetail 503 ("Upstream for '/v1/X' is not
    configured") for every page backed by that satellite — exactly the
    banner the Phase 5.6 stack must NOT show.

    These assertions guard the compose wiring that ties the six
    reverse-proxied satellites into the gateway.
    """

    #: Env var -> compose service the URL must point at.
    #: Kept in the test so drift on either side is caught.
    _EXPECTED_UPSTREAMS: dict[str, tuple[str, str]] = {
        "CF_CONTROL_APPROVALS_URL":       ("approvals",             "8085"),
        "CF_CONTROL_DLQ_REPLAY_URL":      ("dlq-replay",            "8088"),
        "CF_CONTROL_SCHEMA_PROXY_URL":    ("schema-registry-proxy", "8089"),
        "CF_CONTROL_WEBHOOKS_URL":        ("northbound-webhooks",   "8083"),
        "CF_CONTROL_DLP_URL":             ("dlp",                   "8087"),
        "CF_CONTROL_NORTHBOUND_REST_URL": ("northbound-rest",       "8081"),
    }

    @pytest.mark.parametrize("env_var", sorted(_EXPECTED_UPSTREAMS))
    def test_upstream_env_is_set_and_points_at_the_right_service(
        self, compose: dict[str, Any], env_var: str
    ) -> None:
        env = _env_map(compose["services"]["control-plane-api"])
        assert env_var in env, (
            f"control-plane-api must set {env_var} so the console gateway "
            f"can proxy the matching /v1/* prefix instead of returning 503"
        )
        service, port = self._EXPECTED_UPSTREAMS[env_var]
        expected = f"http://{service}:{port}"
        assert env[env_var] == expected, (
            f"{env_var}={env[env_var]!r}, expected {expected!r} "
            f"(compose service {service!r} on port {port})"
        )


class TestSchedulerWiring:
    def test_depends_on_kafka(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["scheduler"]
        deps = svc.get("depends_on") or {}
        kafka_dep = deps.get("kafka")
        assert isinstance(kafka_dep, dict) and (
            kafka_dep.get("condition") == "service_healthy"
        ), "scheduler must gate on kafka service_healthy"

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["scheduler"])
        for key in (
            "CF_SCHEDULER_HOST",
            "CF_SCHEDULER_PORT",
            "CF_SCHEDULER_BUS_BACKEND",
            "CF_SCHEDULER_KAFKA_BOOTSTRAP_SERVERS",
        ):
            assert key in env, f"scheduler env missing {key}"


class TestEventPlaneWiring:
    """The publish → bus → webhook-delivery chain.

    Both halves need a broker or the chain silently breaks: without a
    bootstrap server northbound-events publishes onto a process-local
    bus (a 202 that reaches nobody) and northbound-webhooks starts no
    delivery consumer (subscriptions that never fire). Neither failure
    is visible in a request log, which is why they're asserted here.
    """

    def test_events_publishes_to_kafka(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["northbound-events"])
        assert env.get("CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS") == "kafka:9092", (
            "northbound-events without a bootstrap server publishes to an "
            "in-memory bus that no other process can read"
        )

    def test_webhooks_consumes_the_same_bus(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["northbound-webhooks"])
        assert env.get("CF_WEBHOOKS_KAFKA_BOOTSTRAP_SERVERS") == "kafka:9092", (
            "northbound-webhooks without a bootstrap server runs as an admin "
            "API only and delivers nothing"
        )

    @pytest.mark.parametrize(
        "service_name", ["northbound-events", "northbound-webhooks"]
    )
    def test_gates_on_kafka(
        self, compose: dict[str, Any], service_name: str
    ) -> None:
        deps = compose["services"][service_name].get("depends_on") or {}
        kafka_dep = deps.get("kafka")
        assert isinstance(kafka_dep, dict) and (
            kafka_dep.get("condition") == "service_healthy"
        ), f"{service_name} must gate on kafka service_healthy"


class TestNorthboundRestWiring:
    def test_depends_on_scheduler(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["northbound-rest"]
        deps = svc.get("depends_on") or {}
        assert "scheduler" in deps, "northbound-rest must depend on scheduler"

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["northbound-rest"])
        for key in ("CF_NR_HOST", "CF_NR_PORT", "CF_NR_CONNECTIONS_FILE"):
            assert key in env, f"northbound-rest env missing {key}"


class TestPackageSeederWiring:
    """One-shot init container that seeds a PUBLISHED package on boot.

    Not a background service like runtime-worker: it must exit 0 after
    the seed and never restart. Not an HTTP surface either, so it has
    no host port. These assertions guard the shape the compose UX
    depends on for Phase 5.6.1.
    """

    def test_exposes_no_host_port(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["package-seeder"]
        assert not svc.get("ports"), (
            "package-seeder must not expose a host port"
        )

    def test_depends_on_control_plane_api_healthy(
        self, compose: dict[str, Any]
    ) -> None:
        deps = compose["services"]["package-seeder"].get("depends_on") or {}
        entry = deps.get("control-plane-api")
        assert (
            isinstance(entry, dict)
            and entry.get("condition") == "service_healthy"
        ), "package-seeder must gate on control-plane-api service_healthy"

    def test_restarts_never(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["package-seeder"]
        # A one-shot must NOT inherit the default restart policy; the
        # container is expected to exit 0 after a successful seed.
        assert str(svc.get("restart")) == "no", (
            f"package-seeder restart policy must be 'no', got {svc.get('restart')!r}"
        )

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["package-seeder"])
        for key in ("CF_SEEDER_CONTROL_PLANE_URL", "CF_SEEDER_PRINCIPAL"):
            assert key in env, f"package-seeder env missing {key}"

    def test_runs_via_python_dash_m(self, compose: dict[str, Any]) -> None:
        cmd = compose["services"]["package-seeder"].get("command")
        assert cmd, "package-seeder must override command to skip --port"
        joined = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert "python -m package_seeder" in joined, (
            f"package-seeder command does not invoke python -m package_seeder: {cmd!r}"
        )


class TestTemporalWiring:
    """Durable ingestion backbone (A-P1).

    The Temporal dev server is optional infra: profile-gated so a default
    ``up`` stays lean, but when present it must expose the gRPC port the
    ingestion worker connects to and carry a healthcheck other services
    can gate on.
    """

    def test_declared(self, compose: dict[str, Any]) -> None:
        assert "temporal" in compose["services"], (
            "temporal (durable ingestion backbone) must appear as a service"
        )

    def test_is_profile_gated(self, compose: dict[str, Any]) -> None:
        profiles = compose["services"]["temporal"].get("profiles") or []
        assert "temporal" in profiles, (
            "temporal must be gated behind the 'temporal' compose profile so "
            "a default `up` does not start it"
        )

    def test_exposes_grpc_port_7233(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["temporal"]
        exposed = {_host_port(str(p)) for p in svc.get("ports", [])}
        assert "7233" in exposed, (
            f"temporal: expected gRPC host port '7233', got {sorted(exposed)}"
        )

    def test_has_healthcheck(self, compose: dict[str, Any]) -> None:
        hc = compose["services"]["temporal"].get("healthcheck")
        assert isinstance(hc, dict) and "test" in hc, (
            "temporal: missing healthcheck block"
        )


class TestIngestionWorkerWiring:
    """Durable ingestion worker (A-P1 + Workstream C, slice C-1b).

    A profile-gated Temporal worker loop (no HTTP surface): it must be gated
    behind the ``temporal`` profile, expose no host port, run ``python -m
    ingestion``, gate on Temporal + the control-plane being healthy, and carry
    the Temporal + control-plane env the bootstrap reads.
    """

    def test_declared(self, compose: dict[str, Any]) -> None:
        assert "ingestion-worker" in compose["services"], (
            "ingestion-worker (durable ingestion worker) must appear as a service"
        )

    def test_is_profile_gated(self, compose: dict[str, Any]) -> None:
        profiles = compose["services"]["ingestion-worker"].get("profiles") or []
        assert "temporal" in profiles, (
            "ingestion-worker must be gated behind the 'temporal' profile — it "
            "requires the Temporal server"
        )

    def test_exposes_no_host_port(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["ingestion-worker"]
        assert not svc.get("ports"), "ingestion-worker must not expose a host port"

    def test_depends_on_temporal_and_control_plane(
        self, compose: dict[str, Any]
    ) -> None:
        deps = compose["services"]["ingestion-worker"].get("depends_on") or {}
        for backend in ("temporal", "control-plane-api"):
            entry = deps.get(backend)
            assert (
                isinstance(entry, dict)
                and entry.get("condition") == "service_healthy"
            ), f"ingestion-worker must gate on {backend} being service_healthy"

    def test_has_expected_env(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["ingestion-worker"])
        for key in ("TEMPORAL_TARGET", "TEMPORAL_NAMESPACE", "CF_CONTROL_PLANE_URL"):
            assert key in env, f"ingestion-worker env missing {key}"

    def test_runs_via_python_dash_m(self, compose: dict[str, Any]) -> None:
        cmd = compose["services"]["ingestion-worker"].get("command")
        assert cmd, "ingestion-worker must override command to skip --port"
        joined = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert "python -m ingestion" in joined, (
            f"ingestion-worker command does not invoke python -m ingestion: {cmd!r}"
        )


class TestWebConsoleWiring:
    """The web console is Node/Nitro, not Python, so it has its own
    Dockerfile at ``web-console/Dockerfile`` rather than the shared
    ``services.Dockerfile``. These assertions guard the shape that the
    ``docker compose up`` UX depends on.
    """

    def test_declared(self, compose: dict[str, Any]) -> None:
        assert "web-console" in compose["services"], (
            "web-console must appear as a compose service"
        )

    def test_uses_own_dockerfile(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["web-console"]
        build = svc.get("build")
        assert isinstance(build, dict), "web-console: missing 'build' block"
        # Own recipe — must NOT use the shared Python Dockerfile.
        assert build.get("dockerfile") == "Dockerfile", (
            f"web-console: unexpected dockerfile {build.get('dockerfile')!r}"
        )
        assert str(build.get("context", "")).endswith("web-console"), (
            f"web-console: build.context must point at web-console/, got "
            f"{build.get('context')!r}"
        )

    def test_bakes_api_base_url_at_build(self, compose: dict[str, Any]) -> None:
        args = (compose["services"]["web-console"].get("build") or {}).get("args") or {}
        assert "VITE_API_BASE_URL" in args, (
            "web-console must receive VITE_API_BASE_URL as a build arg — "
            "Vite bakes it into the client bundle and there is no runtime env "
            "substitution for a static build"
        )

    def test_exposes_host_port_8091(self, compose: dict[str, Any]) -> None:
        svc = compose["services"]["web-console"]
        exposed = {_host_port(str(p)) for p in svc.get("ports", [])}
        assert "8091" in exposed, (
            f"web-console: expected host port '8091', got {sorted(exposed)}"
        )

    def test_depends_on_control_plane_api(self, compose: dict[str, Any]) -> None:
        deps = compose["services"]["web-console"].get("depends_on") or {}
        assert "control-plane-api" in deps, (
            "web-console should gate on control-plane-api being up so the "
            "first page load has an API to reach"
        )

    def test_runtime_env_has_port(self, compose: dict[str, Any]) -> None:
        env = _env_map(compose["services"]["web-console"])
        assert env.get("PORT") == "8091", (
            f"web-console PORT must be '8091' (host<->container match); "
            f"got {env.get('PORT')!r}"
        )
        assert env.get("HOST") == "0.0.0.0", (
            "web-console must bind 0.0.0.0 inside the container"
        )
