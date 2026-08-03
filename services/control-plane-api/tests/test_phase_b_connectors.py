"""Phase B (web-console API plan) \u2014 connector-instance CRUD + lifecycle.

Covers the surface promised in ``docs/web-console/web-console-api-plan.md`` \u00a75.

* Create requires the tenant and package version to exist.
* Get / list / patch / delete round-trip.
* ``:validate`` / ``:discover`` / ``:plan`` / ``:execute`` / ``:upgrade``
  / ``:teardown`` return 503 when ``northbound-rest`` isn't wired, and
  a ``ProblemDetail`` body (via the shared handler) that names the
  missing setting so the operator can fix it without reading logs.
* ``:execute`` still writes a ``pending`` run row locally even when
  the runtime plane is unreachable \u2014 the console has to see queued
  work regardless of downstream health.
* Checkpoints are read-only from the console.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cf_core import Capability, CapabilityMode, Classification, Gate
from httpx import AsyncClient

from control_plane_api.records import (
    ConnectorInstanceRecord,
    PackageRecord,
    PackageVersionRecord,
    TenantRecord,
)
from control_plane_api.repository import Repository


async def _seed_tenant_and_package(
    repository: Repository,
    sample_manifest_factory,
    *,
    tenant_id: str = "acme",
    pkg_name: str = "acme-crm",
    version: str = "1.0.0",
) -> None:
    """Minimum fixture: a tenant + a published package version.

    Every connector-instance test needs both because ``create_instance``
    enforces the FKs at the router boundary (405 vs. 404).
    """

    await repository.create_tenant(
        TenantRecord(id=tenant_id, display_name="ACME Corp")
    )
    await repository.upsert_package(
        PackageRecord(name=pkg_name, vendor="ACME", display_name="ACME CRM")
    )
    manifest = sample_manifest_factory(name=pkg_name, version=version)
    await repository.create_version(
        PackageVersionRecord(
            package_name=pkg_name,
            version=version,
            manifest=manifest,
        )
    )


@pytest.mark.asyncio
async def test_create_instance_requires_existing_tenant(
    client: AsyncClient,
    sample_manifest_factory,
) -> None:
    resp = await client.post(
        "/v1/connectors",
        json={
            "tenant_id": "ghost",
            "name": "crm-primary",
            "package_name": "acme-crm",
            "package_version": "1.0.0",
        },
    )
    assert resp.status_code == 404
    body = resp.json()
    # ProblemDetail shape: title + detail + code fields.
    assert body["title"] == "Not Found"
    assert "tenant" in body["detail"].lower()


@pytest.mark.asyncio
async def test_create_instance_requires_published_version(
    client: AsyncClient,
    repository: Repository,
) -> None:
    await repository.create_tenant(
        TenantRecord(id="acme", display_name="ACME")
    )
    resp = await client.post(
        "/v1/connectors",
        json={
            "tenant_id": "acme",
            "name": "crm-primary",
            "package_name": "acme-crm",
            "package_version": "1.0.0",
        },
    )
    assert resp.status_code == 404
    assert "package" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_create_list_get_instance_round_trip(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)

    resp = await client.post(
        "/v1/connectors",
        json={
            "tenant_id": "acme",
            "name": "crm-primary",
            "package_name": "acme-crm",
            "package_version": "1.0.0",
            "display_name": "Primary CRM",
            "default_capability": "list_contacts",
            "config": {"base_url": "https://api.example.com"},
        },
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["state"] == "active"
    assert created["default_capability"] == "list_contacts"
    instance_id = created["id"]

    # List filters by tenant.
    resp_list = await client.get("/v1/connectors", params={"tenant_id": "acme"})
    assert resp_list.status_code == 200
    items = resp_list.json()
    assert len(items) == 1
    assert items[0]["id"] == instance_id

    # List filters by package_name (the connector-detail page relies on
    # this so it only shows instances of the connector being viewed).
    resp_pkg = await client.get(
        "/v1/connectors", params={"package_name": "acme-crm"}
    )
    assert resp_pkg.status_code == 200
    assert [i["id"] for i in resp_pkg.json()] == [instance_id]

    # A different package_name must not leak this instance.
    resp_other = await client.get(
        "/v1/connectors", params={"package_name": "some-other-connector"}
    )
    assert resp_other.status_code == 200
    assert resp_other.json() == []

    # State filter narrows to matching lifecycle state.
    resp_state = await client.get("/v1/connectors", params={"state": "active"})
    assert any(i["id"] == instance_id for i in resp_state.json())
    resp_paused = await client.get("/v1/connectors", params={"state": "paused"})
    assert all(i["id"] != instance_id for i in resp_paused.json())

    # Get by id.
    resp_get = await client.get(f"/v1/connectors/{instance_id}")
    assert resp_get.status_code == 200
    assert resp_get.json()["name"] == "crm-primary"


@pytest.mark.asyncio
async def test_patch_and_delete_instance(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)

    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
            },
        )
    ).json()

    resp = await client.patch(
        f"/v1/connectors/{created['id']}",
        json={"state": "paused", "display_name": "Paused CRM"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "paused"
    assert body["display_name"] == "Paused CRM"

    # Delete returns 204.
    resp_del = await client.delete(f"/v1/connectors/{created['id']}")
    assert resp_del.status_code == 204
    # Follow-up get is 404.
    assert (
        await client.get(f"/v1/connectors/{created['id']}")
    ).status_code == 404


@pytest.mark.asyncio
async def test_execute_persists_pending_run_when_runtime_plane_unavailable(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    """The console must see a queued run even when the runtime plane is offline.

    ``northbound-rest`` isn't wired in the test app, so the router
    persists a ``pending`` ``RunRecord`` and returns it. The runtime
    plane will later flip status through a separate update path.
    """
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
                "default_capability": "list_contacts",
            },
        )
    ).json()

    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute",
        json={"input": {"page_size": 50}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "pending"
    assert body["capability"] == "list_contacts"
    # No upstream when northbound-rest isn't configured.
    assert body["upstream"] is None

    # Confirm the run is listable.
    resp_runs = await client.get("/v1/runs", params={"tenant_id": "acme"})
    assert resp_runs.status_code == 200
    page = resp_runs.json()
    assert page["next_cursor"] is None
    assert len(page["items"]) == 1
    assert page["items"][0]["id"] == body["run_id"]


@pytest.mark.asyncio
async def test_execute_requires_capability_when_no_default(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
            },
        )
    ).json()
    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute",
        json={"input": {}},
    )
    assert resp.status_code == 400
    assert "capability" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# `:execute` refuses a capability whose manifest demands a human approval
# ---------------------------------------------------------------------------


def _gated_capability(*, gate: Gate, name: str = "create_incident") -> Capability:
    return Capability(
        name=name,
        display_name="Create incident",
        description="File a new incident.",
        mode=CapabilityMode.REQUEST_RESPONSE,
        classification=Classification.WRITE,
        gate=gate,
    )


async def _instance_with_gate(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
    *,
    gate: Gate,
) -> dict:
    await _seed_tenant_and_package(
        repository,
        lambda **kw: sample_manifest_factory(
            capabilities=(_gated_capability(gate=gate),), **kw
        ),
    )
    return (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
                "default_capability": "create_incident",
            },
        )
    ).json()


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", [Gate.HUMAN, Gate.JIT])
async def test_execute_refuses_a_capability_needing_approval(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
    gate: Gate,
) -> None:
    """Nothing on the `:execute` path can obtain the approval the gate names.

    The runtime ``GateResolver`` is unwired and no producer populates
    ``gate_requirement``, so running this here would ignore the gate
    entirely. Refusing points the caller at the pipeline write sink, which
    has a durable gate.
    """
    created = await _instance_with_gate(
        client, repository, sample_manifest_factory, gate=gate
    )
    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute",
        json={"input": {"short_description": "Payments down"}},
    )
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert gate.value in detail
    assert "pipeline" in detail.lower()


@pytest.mark.asyncio
async def test_refused_execute_leaves_no_pending_run(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    """A refusal must not strand a `pending` row nobody will ever finish."""
    created = await _instance_with_gate(
        client, repository, sample_manifest_factory, gate=Gate.HUMAN
    )
    await client.post(
        f"/v1/connectors/{created['id']}:execute", json={"input": {}}
    )
    page = (await client.get("/v1/runs", params={"tenant_id": "acme"})).json()
    assert page["items"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", [Gate.AUTO, Gate.POLICY])
async def test_execute_allows_an_ungated_capability(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
    gate: Gate,
) -> None:
    """Only HUMAN/JIT are refused; the policy plane owns AUTO and POLICY."""
    created = await _instance_with_gate(
        client, repository, sample_manifest_factory, gate=gate
    )
    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute", json={"input": {}}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "pending"


@pytest.mark.asyncio
async def test_execute_allows_a_capability_absent_from_the_manifest(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    """An unknown capability's gate is unknowable, so the check stays out.

    Dispatch is the wrong place to relitigate whether a capability exists —
    the runtime plane refuses it with a reason of its own.
    """
    created = await _instance_with_gate(
        client, repository, sample_manifest_factory, gate=Gate.HUMAN
    )
    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute",
        json={"input": {}, "capability": "not_in_manifest"},
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_execute_allows_an_unpublished_version(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    """An instance may pin a version this control plane never published.

    Refusing then would block a working deployment over missing metadata,
    so the gate check is skipped — which is also the limit of how good the
    refusal can be.
    """
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
                "default_capability": "list_contacts",
            },
        )
    ).json()
    # Repoint the instance at a version with no published manifest.
    inst = await repository.get_connector_instance(created["id"])
    await repository.update_connector_instance(
        inst.model_copy(update={"package_version": "9.9.9"})
    )
    resp = await client.post(
        f"/v1/connectors/{created['id']}:execute", json={"input": {}}
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_package_version_surfaces_the_gate_on_each_capability(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    """A picker has to be able to see that a capability cannot be run directly.

    Without the gate on the wire the console lists an approval-gated write
    like any other, and the operator only learns otherwise from the 403.
    """
    await _seed_tenant_and_package(
        repository,
        lambda **kw: sample_manifest_factory(
            capabilities=(_gated_capability(gate=Gate.HUMAN),), **kw
        ),
    )
    body = (await client.get("/v1/packages/acme-crm/versions/1.0.0")).json()
    cap = next(c for c in body["capabilities"] if c["name"] == "create_incident")
    assert cap["classification"] == "write"
    assert cap["gate"] == "human"


@pytest.mark.asyncio
async def test_health_local_report_when_runtime_absent(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
            },
        )
    ).json()
    resp = await client.get(f"/v1/connectors/{created['id']}/health")
    assert resp.status_code == 200
    body = resp.json()
    # Local-only health: repository ok, runtime not_configured.
    assert body["state"] == "active"
    assert body["checks"]["runtime"] == "not_configured"


@pytest.mark.asyncio
async def test_checkpoints_list_empty_by_default(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
            },
        )
    ).json()
    resp = await client.get(f"/v1/connectors/{created['id']}/checkpoints")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_upgrade_refuses_unknown_target_version(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
) -> None:
    await _seed_tenant_and_package(repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/connectors",
            json={
                "tenant_id": "acme",
                "name": "crm-primary",
                "package_name": "acme-crm",
                "package_version": "1.0.0",
            },
        )
    ).json()
    resp = await client.post(
        f"/v1/connectors/{created['id']}:upgrade",
        params={"target_version": "9.9.9"},
    )
    assert resp.status_code == 404
    assert "9.9.9" in resp.json()["detail"]
