"""Structural validation for the manifests in ``deploy/k8s/manifests``.

Same idea as ``deploy/local/tests/test_compose_shape.py``: the harness itself
cannot run in CI (no cluster, no docker daemon), but its *shape* can be checked
with a stdlib + pyyaml parse. A schema validator would not catch any of the
failures below, because every one of them is a valid-but-wrong manifest:

* a NodePort typo'd onto a port another Service already claims, so whichever
  applies second is rejected;
* a ``nodePort`` that no ``kind`` ``extraPortMapping`` forwards, so the service
  is silently unreachable from the host even though everything is Running;
* a Service selector that matches no pod, so it has no endpoints and callers
  get connection-refused;
* a ``configMapKeyRef``/``secretKeyRef`` naming a key that nothing defines, so
  the pod stays in ``CreateContainerConfigError``;
* an image that ``up.sh`` never builds or loads, so the pod sits in
  ``ErrImageNeverPull``.

The compose file remains the reference for *what* each service is configured
with; this file asserts the parts that are specific to running it on Kubernetes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

K8S_DIR = Path(__file__).resolve().parents[1]
MANIFEST_DIR = K8S_DIR / "manifests"
KIND_CONFIG = K8S_DIR / "kind-cluster.yaml"

NAMESPACE = "connector-framework"

# Images up.sh builds from source and loads into the node. Anything else must
# be pullable from a public registry.
LOCAL_IMAGES = {
    "cf/services:dev",
    "cf/web-console:dev",
    "cf/demo-postgres:dev",
    "cf-local/cognee-bedrock:main",
}

# ConfigMaps and Secrets that up.sh creates imperatively from the compose-era
# files, rather than declaring in a manifest. Referencing one of these is fine;
# referencing anything else undeclared is a typo.
GENERATED_CONFIG = {
    "keycloak-realm",
    "vault-config",
    "vault-bootstrap",
    "demo-postgres-seed",
    "prometheus-config",
    "cognee-bedrock",
}

# Every service that must answer on the host, and the port it answers on. These
# are the compose host ports; the console bundle and Keycloak's `iss` bake them
# in, so they are not free to change.
EXPECTED_HOST_PORTS: dict[str, int] = {
    "control-plane-api": 8080,
    "northbound-rest": 8081,
    "northbound-events": 8082,
    "northbound-webhooks": 8083,
    "northbound-mcp": 8084,
    "approvals": 8085,
    "policy-plane": 8086,
    "dlp": 8087,
    "dlq-replay": 8088,
    "schema-registry-proxy": 8089,
    "scheduler": 8090,
    "web-console": 8091,
    "southbound-events": 8093,
    "keycloak": 8380,
    "vault": 8200,
    "cognee": 8000,
    "postgres": 5432,
    "demo-postgres": 5433,
    "kafka": 9092,
    "prometheus": 9090,
    "alertmanager": 9093,
}

# Services that must NOT be reachable from the host: an endpoint that ingests
# into tenant memory, or triggers a backfill, stays inside the cluster.
CLUSTER_ONLY_SERVICES = {"ingestion-worker", "ingestion-webhook-sink"}

# The Python services and the module each one runs, mirroring the compose
# MODULE build-args. All sixteen share one image, so the module in `args` is
# the only thing that distinguishes them — a copy-paste error here would run
# the wrong service under the right name.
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
    "ingestion-worker": "ingestion",
    "ingestion-webhook-sink": "ingestion.webhook_sink",
}

# Services owning Alembic migrations, and the env var their env.py reads. Each
# must run `alembic upgrade head` in an initContainer before its app starts.
MIGRATED_SERVICES: dict[str, str] = {
    "control-plane-api": "CF_CONTROL_DATABASE_URL",
    "northbound-rest": "CF_NR_DATABASE_URL",
    "northbound-webhooks": "CF_WEBHOOKS_DATABASE_URL",
    "approvals": "CF_APPROVALS_DATABASE_URL",
    "dlq-replay": "CF_DLQ_DATABASE_URL",
    "southbound-events": "CF_SOUTHBOUND_DATABASE_URL",
    "retry-orchestrator": "CF_RETRY_DATABASE_URL",
}


def _load_all() -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for path in sorted(MANIFEST_DIR.glob("*.yaml")):
        docs.extend(d for d in yaml.safe_load_all(path.read_text()) if d)
    return docs


@pytest.fixture(scope="module")
def manifests() -> list[dict[str, Any]]:
    return _load_all()


@pytest.fixture(scope="module")
def by_kind(manifests: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for doc in manifests:
        out.setdefault(doc["kind"], {})[doc["metadata"]["name"]] = doc
    return out


@pytest.fixture(scope="module")
def kind_config() -> dict[str, Any]:
    return yaml.safe_load(KIND_CONFIG.read_text())


class TestNamespace:
    def test_everything_lives_in_one_namespace(
        self, manifests: list[dict[str, Any]]
    ) -> None:
        """One namespace is what lets every CF_* URL be a bare Service name."""
        for doc in manifests:
            if doc["kind"] == "Namespace":
                assert doc["metadata"]["name"] == NAMESPACE
                continue
            assert doc["metadata"].get("namespace") == NAMESPACE, (
                f"{doc['kind']}/{doc['metadata']['name']} is not in {NAMESPACE}"
            )


class TestHostReachability:
    def test_every_service_is_reachable_on_the_compose_host_port(
        self,
        by_kind: dict[str, dict[str, dict[str, Any]]],
        kind_config: dict[str, Any],
    ) -> None:
        """The invariant that matters, end to end: the host port compose
        published must arrive at this Service.

        NodePorts are only legal in 30000-32767, so they cannot equal the host
        port and no single formula survives (30090 would be claimed by both the
        scheduler on 8090 and Prometheus on 9090). Rather than assert the
        naming convention, assert the property it exists to provide.
        """
        node_port_to_host = {
            m["containerPort"]: m["hostPort"]
            for node in kind_config["nodes"]
            for m in node.get("extraPortMappings", [])
        }
        services = by_kind["Service"]
        for name, host_port in EXPECTED_HOST_PORTS.items():
            assert name in services, f"no Service named {name}"
            svc = services[name]
            assert svc["spec"].get("type") == "NodePort", (
                f"{name} must be a NodePort to be reachable on {host_port}"
            )
            reachable_on = {
                node_port_to_host.get(p.get("nodePort")) for p in svc["spec"]["ports"]
            }
            assert host_port in reachable_on, (
                f"{name} is not reachable on host port {host_port}: its "
                f"nodePorts arrive from {sorted(p for p in reachable_on if p)}"
            )

    def test_cluster_only_services_are_not_exposed(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        for name in CLUSTER_ONLY_SERVICES:
            svc = by_kind["Service"][name]
            assert svc["spec"].get("type", "ClusterIP") == "ClusterIP", (
                f"{name} must stay ClusterIP: nothing outside the cluster "
                "should reach it"
            )
            for port in svc["spec"]["ports"]:
                assert "nodePort" not in port

    def test_node_ports_are_unique(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """Two Services claiming one nodePort means the second apply fails."""
        seen: dict[int, str] = {}
        for name, svc in by_kind["Service"].items():
            for port in svc["spec"]["ports"]:
                node_port = port.get("nodePort")
                if node_port is None:
                    continue
                assert node_port not in seen, (
                    f"nodePort {node_port} claimed by both {seen[node_port]} "
                    f"and {name}"
                )
                seen[node_port] = name

    def test_kind_forwards_every_node_port(
        self,
        by_kind: dict[str, dict[str, dict[str, Any]]],
        kind_config: dict[str, Any],
    ) -> None:
        """A NodePort nothing forwards is unreachable however healthy it is."""
        mapped = {
            m["containerPort"]: m["hostPort"]
            for node in kind_config["nodes"]
            for m in node.get("extraPortMappings", [])
        }
        for name, svc in by_kind["Service"].items():
            for port in svc["spec"]["ports"]:
                node_port = port.get("nodePort")
                if node_port is None:
                    continue
                assert node_port in mapped, (
                    f"{name} pins nodePort {node_port} but kind-cluster.yaml "
                    "does not forward it to a host port"
                )

    def test_kind_port_mappings_are_one_to_one_and_in_range(
        self, kind_config: dict[str, Any]
    ) -> None:
        """Duplicates on either side are silent: kind keeps the last mapping,
        so a service ends up answering on a port nobody expects."""
        mappings = [
            (m["hostPort"], m["containerPort"])
            for node in kind_config["nodes"]
            for m in node.get("extraPortMappings", [])
        ]
        hosts = [h for h, _ in mappings]
        node_ports = [c for _, c in mappings]
        assert len(set(hosts)) == len(hosts), "duplicate hostPort in kind config"
        assert len(set(node_ports)) == len(node_ports), (
            "duplicate nodePort in kind config"
        )
        for _, node_port in mappings:
            assert 30000 <= node_port <= 32767, (
                f"{node_port} is outside the legal NodePort range"
            )


class TestSelectors:
    def test_every_service_selects_a_real_pod(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """A selector that matches nothing yields a Service with no endpoints."""
        pod_labels = [
            d["spec"]["template"]["metadata"]["labels"]
            for d in by_kind["Deployment"].values()
        ]
        for name, svc in by_kind["Service"].items():
            selector = svc["spec"]["selector"]
            assert any(
                selector.items() <= labels.items() for labels in pod_labels
            ), f"Service {name} selector {selector} matches no Deployment"

    def test_deployment_selectors_match_their_own_template(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        for name, dep in by_kind["Deployment"].items():
            selector = dep["spec"]["selector"]["matchLabels"]
            labels = dep["spec"]["template"]["metadata"]["labels"]
            assert selector.items() <= labels.items(), (
                f"Deployment {name} selector does not match its pod template"
            )


class TestImages:
    def test_locally_built_images_are_never_pulled(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """`kind load` puts them in the node; a pull would fail and crash-loop."""
        for kind in ("Deployment", "Job"):
            for name, doc in by_kind.get(kind, {}).items():
                spec = doc["spec"]["template"]["spec"]
                containers = spec.get("initContainers", []) + spec["containers"]
                for container in containers:
                    if container["image"] in LOCAL_IMAGES:
                        assert container.get("imagePullPolicy") == "IfNotPresent", (
                            f"{name}/{container['name']} uses the locally built "
                            f"{container['image']} and must not try to pull it"
                        )


class TestConfigReferences:
    def test_every_config_reference_resolves(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """An unresolvable key leaves the pod in CreateContainerConfigError."""
        declared: dict[str, set[str]] = {}
        for kind in ("ConfigMap", "Secret"):
            for name, doc in by_kind.get(kind, {}).items():
                keys = set(doc.get("data", {})) | set(doc.get("stringData", {}))
                declared[name] = keys

        def check(source: str, ref: dict[str, Any], kind_label: str) -> None:
            name = ref["name"]
            if name in GENERATED_CONFIG:
                return
            assert name in declared, (
                f"{source} references {kind_label} '{name}', which no manifest "
                "declares and up.sh does not generate"
            )
            key = ref.get("key")
            if key is not None:
                assert key in declared[name], (
                    f"{source} references key '{key}' of {kind_label} '{name}', "
                    f"which defines {sorted(declared[name])}"
                )

        for kind in ("Deployment", "Job"):
            for name, doc in by_kind.get(kind, {}).items():
                spec = doc["spec"]["template"]["spec"]
                for container in spec.get("initContainers", []) + spec["containers"]:
                    source = f"{name}/{container['name']}"
                    for env in container.get("env", []):
                        value_from = env.get("valueFrom", {})
                        if "configMapKeyRef" in value_from:
                            check(source, value_from["configMapKeyRef"], "ConfigMap")
                        if "secretKeyRef" in value_from:
                            check(source, value_from["secretKeyRef"], "Secret")
                    for env_from in container.get("envFrom", []):
                        if "configMapRef" in env_from:
                            check(source, env_from["configMapRef"], "ConfigMap")
                        if "secretRef" in env_from and not env_from["secretRef"].get(
                            "optional"
                        ):
                            check(source, env_from["secretRef"], "Secret")

    def test_every_mounted_volume_source_resolves(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        claims = set(by_kind.get("PersistentVolumeClaim", {}))
        config_maps = set(by_kind.get("ConfigMap", {})) | GENERATED_CONFIG
        for kind in ("Deployment", "Job"):
            for name, doc in by_kind.get(kind, {}).items():
                for volume in doc["spec"]["template"]["spec"].get("volumes", []):
                    if "configMap" in volume:
                        assert volume["configMap"]["name"] in config_maps, (
                            f"{name} mounts unknown ConfigMap "
                            f"{volume['configMap']['name']}"
                        )
                    if "persistentVolumeClaim" in volume:
                        claim = volume["persistentVolumeClaim"]["claimName"]
                        assert claim in claims, f"{name} mounts unknown PVC {claim}"


class TestWorkloadShape:
    def test_every_python_service_runs_its_own_module(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """All sixteen share one image, so `args` is the only differentiator."""
        for name, module in APP_MODULES.items():
            dep = by_kind["Deployment"][name]
            container = dep["spec"]["template"]["spec"]["containers"][0]
            assert container["image"] == "cf/services:dev"
            args = container.get("args")
            assert args is not None, (
                f"{name} must override `args`, not `command`: `command` would "
                "replace the tini ENTRYPOINT and lose signal forwarding"
            )
            assert "command" not in container
            assert f"-m {module} " in args[-1] or args[-1].endswith(f"-m {module}"), (
                f"{name} should run `python -m {module}`; got {args[-1]!r}"
            )

    def test_services_with_migrations_run_alembic_before_the_app(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        for name, env_var in MIGRATED_SERVICES.items():
            spec = by_kind["Deployment"][name]["spec"]["template"]["spec"]
            init = {c["name"]: c for c in spec.get("initContainers", [])}
            assert "migrate" in init, f"{name} has no migrate initContainer"
            migrate = init["migrate"]
            assert "alembic upgrade head" in migrate["args"][-1]
            assert f"services/{name}" in migrate["args"][-1], (
                "alembic must run from the owning service's directory"
            )
            names = [e["name"] for e in migrate.get("env", [])]
            assert env_var in names, (
                f"{name}'s migrate step must set {env_var}, which its env.py reads"
            )
            # The app container itself must never migrate.
            app = spec["containers"][0]
            assert "alembic" not in app["args"][-1]

    def test_stateful_workloads_never_roll(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """A RollingUpdate on a ReadWriteOnce volume wedges: the new pod cannot
        attach the volume the old one still holds."""
        for name, dep in by_kind["Deployment"].items():
            volumes = dep["spec"]["template"]["spec"].get("volumes", [])
            if not any("persistentVolumeClaim" in v for v in volumes):
                continue
            strategy = dep["spec"].get("strategy", {})
            assert strategy.get("type") == "Recreate", (
                f"{name} mounts a PVC and must use the Recreate strategy"
            )

    def test_every_workload_declares_a_health_signal(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """Without one, `kubectl wait --for=condition=Available` in up.sh would
        return as soon as the process starts, not when it can serve."""
        for name, dep in by_kind["Deployment"].items():
            container = dep["spec"]["template"]["spec"]["containers"][0]
            assert "readinessProbe" in container or "livenessProbe" in container, (
                f"{name} declares no probe"
            )


class TestSeeder:
    def test_the_seeder_publishes_every_package(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        """Each flag defaults to off in package_seeder.settings, so a missing
        one silently drops that connector from the console catalogue."""
        flags = by_kind["ConfigMap"]["package-seeder-flags"]["data"]
        assert all(v == "1" for v in flags.values())
        connectors = by_kind["ConfigMap"]["cf-shared"]["data"]["CONNECTORS"]
        # Every connector the workers subscribe to needs a published package, or
        # a run against it can never be dispatched.
        seeded = {k.removeprefix("CF_SEED_").lower().replace("_", "-") for k in flags}
        # Two names differ between the seeder flag and the connector: the s3
        # flag publishes the `aws-s3` package, and salesforce-orders is the
        # built-in seed the seeder always publishes with no flag of its own.
        seeded |= {"aws-s3", "salesforce-orders"}
        missing = set(connectors.split(",")) - seeded
        assert not missing, f"workers subscribe to unseeded connectors: {missing}"

    def test_the_seeder_waits_for_a_ready_control_plane(
        self, by_kind: dict[str, dict[str, dict[str, Any]]]
    ) -> None:
        spec = by_kind["Job"]["package-seeder"]["spec"]["template"]["spec"]
        assert spec["restartPolicy"] == "OnFailure"
        init = spec["initContainers"][0]
        assert "/readyz" in init["args"][-1], (
            "a listening socket is not enough: the seeder's first call is a "
            "publish, which needs the database behind the API migrated"
        )
