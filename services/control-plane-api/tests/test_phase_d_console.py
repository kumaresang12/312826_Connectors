"""Tests for Phase D of the web-console API plan.

Coverage
--------

* Residency rules:
  - CRUD round-trip (create/read/list/update/delete).
  - Duplicate-scope conflict (409 on second create for same
    tenant/package/capability tuple).
  - Bad region name -> 400.
  - Capability without package -> 400.

* Lineage:
  - ``POST /v1/lineage/events`` records an event.
  - ``GET /v1/lineage?dataset=`` returns one-hop upstream/downstream.
  - ``GET /v1/lineage/dataset/{ns}/{name}`` matches the query variant.
  - ``GET /v1/lineage/run/{id}`` aggregates inputs+outputs across
    every event for that run.
  - Unknown dataset / unknown run -> 404.

* Quarantine:
  - Push + list + read round-trip.
  - Same-digest push is idempotent (returns the existing row).
  - ``:release`` transitions the entry to ``released`` and writes
    an audit row when a repository is wired.
  - ``:purge`` transitions to ``purged``.
  - ``:release`` on an already-terminal entry -> 409.
  - Filter by tenant/state narrows the list.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from control_plane_api.app import create_app
from control_plane_api.repository import InMemoryRepository, Repository


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def repository() -> Repository:
    return InMemoryRepository()


@pytest.fixture
def client(repository: Repository) -> TestClient:
    app = create_app(repository=repository)
    return TestClient(app)


def _digest(payload: str) -> str:
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Residency rules
# ---------------------------------------------------------------------------


def test_residency_rule_crud_round_trip(client: TestClient) -> None:
    # Create.
    r = client.post(
        "/v1/residency/rules",
        json={
            "tenant": "acme",
            "package": "salesforce-orders",
            "allowed_regions": ["eu-west-1", "eu-west-2"],
            "deny_reason": None,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["tenant"] == "acme"
    assert body["allowed_regions"] == ["eu-west-1", "eu-west-2"]
    rule_id = body["id"]

    # Read.
    r = client.get(f"/v1/residency/rules/{rule_id}")
    assert r.status_code == 200
    assert r.json()["package"] == "salesforce-orders"

    # List.
    r = client.get("/v1/residency/rules")
    assert r.status_code == 200
    assert len(r.json()) == 1

    # Update (PUT).
    r = client.put(
        f"/v1/residency/rules/{rule_id}",
        json={
            "tenant": "acme",
            "package": "salesforce-orders",
            "allowed_regions": ["eu-west-1"],
            "active": False,
        },
    )
    assert r.status_code == 200
    assert r.json()["allowed_regions"] == ["eu-west-1"]
    assert r.json()["active"] is False

    # Delete.
    r = client.delete(f"/v1/residency/rules/{rule_id}")
    assert r.status_code == 204
    r = client.get(f"/v1/residency/rules/{rule_id}")
    assert r.status_code == 404


def test_residency_rule_duplicate_scope_is_conflict(client: TestClient) -> None:
    body = {
        "tenant": "acme",
        "package": "salesforce-orders",
        "allowed_regions": ["eu-west-1"],
    }
    r1 = client.post("/v1/residency/rules", json=body)
    assert r1.status_code == 201
    r2 = client.post("/v1/residency/rules", json=body)
    assert r2.status_code == 409


def test_residency_rule_rejects_bad_region(client: TestClient) -> None:
    r = client.post(
        "/v1/residency/rules",
        json={
            "tenant": "acme",
            "allowed_regions": ["US-EAST-1"],  # uppercase not allowed
        },
    )
    assert r.status_code == 400


def test_residency_rule_capability_without_package_is_400(
    client: TestClient,
) -> None:
    r = client.post(
        "/v1/residency/rules",
        json={
            "tenant": "acme",
            "capability": "post_order",  # missing package -> dead rule
            "allowed_regions": ["eu-west-1"],
        },
    )
    assert r.status_code == 400
    assert "package" in r.json()["detail"].lower()


def test_residency_rule_put_on_missing_id_is_404(client: TestClient) -> None:
    r = client.put(
        "/v1/residency/rules/does-not-exist",
        json={
            "tenant": "acme",
            "allowed_regions": ["eu-west-1"],
        },
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Lineage
# ---------------------------------------------------------------------------


def _ingest_event(
    client: TestClient,
    *,
    run_id: str,
    job_name: str,
    inputs: list[tuple[str, str]],
    outputs: list[tuple[str, str]],
    event_type: str = "COMPLETE",
) -> dict:
    r = client.post(
        "/v1/lineage/events",
        json={
            "event_type": event_type,
            "job": {"namespace": "cf", "name": job_name},
            "run_id": run_id,
            "inputs": [{"namespace": ns, "name": nm} for ns, nm in inputs],
            "outputs": [{"namespace": ns, "name": nm} for ns, nm in outputs],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_lineage_ingest_and_query_one_hop(client: TestClient) -> None:
    # Ingest one event: job "etl-orders" reads warehouse:raw_orders,
    # writes warehouse:orders_fact.
    _ingest_event(
        client,
        run_id="run-1",
        job_name="etl-orders",
        inputs=[("warehouse", "raw_orders")],
        outputs=[("warehouse", "orders_fact")],
    )

    # Query the output -> upstream is the input.
    r = client.get("/v1/lineage", params={"dataset": "warehouse:orders_fact"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["node"] == {"namespace": "warehouse", "name": "orders_fact"}
    assert body["upstream"] == [{"namespace": "warehouse", "name": "raw_orders"}]
    assert body["downstream"] == []

    # Query the input -> downstream is the output.
    r = client.get("/v1/lineage", params={"dataset": "warehouse:raw_orders"})
    assert r.status_code == 200
    body = r.json()
    assert body["downstream"] == [
        {"namespace": "warehouse", "name": "orders_fact"}
    ]
    assert body["upstream"] == []


def test_lineage_path_style_matches_query(client: TestClient) -> None:
    _ingest_event(
        client,
        run_id="run-2",
        job_name="etl-orders",
        inputs=[("warehouse", "raw_orders")],
        outputs=[("warehouse", "orders_fact")],
    )
    r1 = client.get("/v1/lineage", params={"dataset": "warehouse:orders_fact"})
    r2 = client.get("/v1/lineage/dataset/warehouse/orders_fact")
    assert r1.status_code == r2.status_code == 200
    assert r1.json() == r2.json()


def test_lineage_run_view_aggregates_events(client: TestClient) -> None:
    # Two events for the same run: one START (no outputs yet),
    # one COMPLETE (with outputs). The run view should union both.
    _ingest_event(
        client,
        run_id="run-3",
        job_name="etl-orders",
        inputs=[("warehouse", "raw_orders")],
        outputs=[],
        event_type="START",
    )
    _ingest_event(
        client,
        run_id="run-3",
        job_name="etl-orders",
        inputs=[("warehouse", "raw_orders")],
        outputs=[("warehouse", "orders_fact")],
        event_type="COMPLETE",
    )
    r = client.get("/v1/lineage/run/run-3")
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] == "run-3"
    assert body["inputs"] == [{"namespace": "warehouse", "name": "raw_orders"}]
    assert body["outputs"] == [
        {"namespace": "warehouse", "name": "orders_fact"}
    ]
    assert len(body["events"]) == 2
    types = {e["event_type"] for e in body["events"]}
    assert types == {"START", "COMPLETE"}


def test_lineage_unknown_dataset_is_404(client: TestClient) -> None:
    r = client.get("/v1/lineage", params={"dataset": "warehouse:nope"})
    assert r.status_code == 404


def test_lineage_unknown_run_is_404(client: TestClient) -> None:
    r = client.get("/v1/lineage/run/does-not-exist")
    assert r.status_code == 404


def test_lineage_query_rejects_malformed_dataset(client: TestClient) -> None:
    # No ``:`` separator -> 400.
    r = client.get("/v1/lineage", params={"dataset": "no-colon"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Quarantine
# ---------------------------------------------------------------------------


def test_quarantine_push_list_read_round_trip(client: TestClient) -> None:
    digest = _digest("payload-1")
    r = client.post(
        "/v1/quarantine",
        json={
            "source": "dlp",
            "tenant": "acme",
            "run_id": "run-q1",
            "connector": "salesforce-orders",
            "reason": "phi detected",
            "data_classes": ["phi"],
            "digest": digest,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    entry_id = body["id"]
    assert body["state"] == "quarantined"
    assert body["digest"] == digest

    # Read.
    r = client.get(f"/v1/quarantine/{entry_id}")
    assert r.status_code == 200
    assert r.json()["reason"] == "phi detected"

    # List.
    r = client.get("/v1/quarantine")
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_quarantine_same_digest_is_idempotent(client: TestClient) -> None:
    digest = _digest("payload-2")
    body = {
        "source": "dlq",
        "tenant": "acme",
        "reason": "poison record",
        "digest": digest,
    }
    r1 = client.post("/v1/quarantine", json=body)
    r2 = client.post("/v1/quarantine", json=body)
    assert r1.status_code == r2.status_code == 201
    # Second push returns the same row -- no duplicate spawned.
    assert r1.json()["id"] == r2.json()["id"]
    # Only one row in the list.
    r = client.get("/v1/quarantine")
    assert len(r.json()) == 1


def test_quarantine_release_transitions_state_and_audits(
    client: TestClient, repository: Repository
) -> None:
    digest = _digest("payload-3")
    r = client.post(
        "/v1/quarantine",
        json={"source": "dlp", "reason": "pii", "digest": digest},
    )
    entry_id = r.json()["id"]

    r = client.post(
        f"/v1/quarantine/{entry_id}:release",
        json={"actor": "alice@acme", "note": "reviewed with legal"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "released"
    assert body["released_by"] == "alice@acme"
    assert body["released_at"] is not None

    # Audit row is fanned out to the repository.
    import asyncio

    rows = asyncio.run(repository.list_audit())
    actions = [row.action for row in rows]
    assert "quarantine.released" in actions


def test_quarantine_purge_transitions_state(client: TestClient) -> None:
    digest = _digest("payload-4")
    r = client.post(
        "/v1/quarantine",
        json={"source": "dlp", "reason": "phi", "digest": digest},
    )
    entry_id = r.json()["id"]

    r = client.post(
        f"/v1/quarantine/{entry_id}:purge",
        json={"actor": "carol@acme"},
    )
    assert r.status_code == 200
    assert r.json()["state"] == "purged"
    assert r.json()["purged_by"] == "carol@acme"


def test_quarantine_release_on_terminal_is_409(client: TestClient) -> None:
    digest = _digest("payload-5")
    r = client.post(
        "/v1/quarantine",
        json={"source": "dlp", "reason": "phi", "digest": digest},
    )
    entry_id = r.json()["id"]

    # First release succeeds.
    r = client.post(
        f"/v1/quarantine/{entry_id}:release",
        json={"actor": "alice@acme"},
    )
    assert r.status_code == 200

    # Second release fails.
    r = client.post(
        f"/v1/quarantine/{entry_id}:release",
        json={"actor": "alice@acme"},
    )
    assert r.status_code == 409


def test_quarantine_filters_narrow_list(client: TestClient) -> None:
    # Two acme dlp rows, one widget dlq row, one acme dlp row released.
    for payload, source, tenant in [
        ("a1", "dlp", "acme"),
        ("a2", "dlp", "acme"),
        ("w1", "dlq", "widget"),
    ]:
        client.post(
            "/v1/quarantine",
            json={
                "source": source,
                "tenant": tenant,
                "reason": "x",
                "digest": _digest(payload),
            },
        )
    # Release one acme row.
    acme_rows = client.get("/v1/quarantine?tenant=acme").json()
    assert len(acme_rows) == 2
    to_release = acme_rows[0]["id"]
    r = client.post(
        f"/v1/quarantine/{to_release}:release",
        json={"actor": "alice"},
    )
    assert r.status_code == 200

    # Filter by tenant.
    r = client.get("/v1/quarantine?tenant=widget")
    assert len(r.json()) == 1
    assert r.json()[0]["source"] == "dlq"

    # Filter by state.
    r = client.get("/v1/quarantine?state=released")
    assert len(r.json()) == 1
    assert r.json()[0]["id"] == to_release

    r = client.get("/v1/quarantine?state=quarantined")
    # 2 remaining quarantined (one acme + one widget).
    assert len(r.json()) == 2

    # Filter by source.
    r = client.get("/v1/quarantine?source=dlp")
    assert len(r.json()) == 2  # both acme rows, released + quarantined


def test_quarantine_release_missing_entry_is_404(client: TestClient) -> None:
    r = client.post(
        "/v1/quarantine/does-not-exist:release",
        json={"actor": "alice"},
    )
    assert r.status_code == 404


def test_quarantine_rejects_bad_digest(client: TestClient) -> None:
    r = client.post(
        "/v1/quarantine",
        json={
            "source": "dlp",
            "reason": "phi",
            "digest": "not-a-sha256-digest",
        },
    )
    assert r.status_code == 422  # pydantic pattern mismatch


# ---------------------------------------------------------------------------
# OpenAPI wiring
# ---------------------------------------------------------------------------


def test_phase_d_paths_appear_in_openapi(client: TestClient) -> None:
    schema = client.app.openapi()
    paths = schema.get("paths", {})
    for expected in (
        "/v1/residency/rules",
        "/v1/residency/rules/{rule_id}",
        "/v1/lineage",
        "/v1/lineage/events",
        "/v1/lineage/run/{run_id}",
        "/v1/quarantine",
        "/v1/quarantine/{entry_id}",
        "/v1/quarantine/{entry_id}:release",
        "/v1/quarantine/{entry_id}:purge",
    ):
        assert expected in paths, f"missing Phase D path {expected!r} in OpenAPI"