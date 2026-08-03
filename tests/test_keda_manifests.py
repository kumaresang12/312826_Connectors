"""Structural checks on the KEDA autoscaling manifests (Phase 5.2).

Parses each ``ScaledObject`` under ``deploy/keda/`` and asserts the
contract we rely on to keep the runtime worker fleet correctly sized:

* Target ref points at the runtime-worker deployment.
* Replica bounds are sane and monotonic.
* At least one Prometheus trigger exists.
* The trigger query references ``cf_kafka_consumer_lag``.
* The threshold parses as a positive integer.

The manifests are deliberately environment-agnostic; the shape lives
in-source so overlays can't accidentally drop these guardrails.
"""

from __future__ import annotations

from pathlib import Path

import pytest


yaml = pytest.importorskip("yaml")

DEPLOY = Path(__file__).resolve().parents[1] / "deploy" / "keda"


def test_runtime_worker_scaledobject_shape() -> None:
    doc = yaml.safe_load((DEPLOY / "runtime-worker.scaledobject.yaml").read_text())

    assert doc["kind"] == "ScaledObject"
    assert doc["apiVersion"].startswith("keda.sh/")

    spec = doc["spec"]

    target = spec["scaleTargetRef"]
    assert target["kind"] == "Deployment"
    assert target["name"] == "runtime-worker"

    assert spec["minReplicaCount"] >= 1
    assert spec["maxReplicaCount"] > spec["minReplicaCount"]

    triggers = spec["triggers"]
    assert triggers, "at least one trigger required"
    prom_triggers = [t for t in triggers if t["type"] == "prometheus"]
    assert prom_triggers, "at least one prometheus trigger required"

    trig = prom_triggers[0]
    md = trig["metadata"]
    assert "serverAddress" in md
    assert "cf_kafka_consumer_lag" in md["query"], (
        "worker autoscaler must be driven by cf_kafka_consumer_lag"
    )
    threshold = int(md["threshold"])
    assert threshold > 0


def test_readme_documents_signal_path() -> None:
    readme = (DEPLOY / "README.md").read_text()
    for token in (
        "cf_kafka_consumer_lag",
        "runtime-worker",
        "record_lag",
    ):
        assert token in readme, f"deploy/keda/README.md should mention {token!r}"
