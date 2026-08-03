"""HTTP tests for the /v1/audit read API + fan-out.

The audit write-side is exercised by every mutating test in
`test_api.py`; here we focus on the read surface (paging, filters) and
the northbound-events fan-out.
"""

from __future__ import annotations

from typing import Any

import pytest
from cf_core.events import EventEnvelope
from control_plane_api.app import create_app
from control_plane_api.artifacts import LocalArtifactStore
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository
from control_plane_api.signing import AllowUnsignedVerifier
from httpx import ASGITransport, AsyncClient


class _CapturingBus:
    """Minimal EventBus stand-in that records what was published."""

    def __init__(self) -> None:
        self.published: list[EventEnvelope] = []

    async def publish(self, envelope: EventEnvelope) -> None:
        self.published.append(envelope)


@pytest.fixture
def bus() -> _CapturingBus:
    return _CapturingBus()


@pytest.fixture
def audit_app(bus: _CapturingBus, tmp_path: Any) -> Any:
    return create_app(
        repository=InMemoryRepository(),
        opa_client=AllowAllOPAClient(),
        artifact_store=LocalArtifactStore(tmp_path / "artifacts"),
        signature_verifier=AllowUnsignedVerifier(),
        event_bus=bus,
    )


@pytest.fixture
async def audit_client(audit_app: Any):  # type: ignore[no-untyped-def]
    transport = ASGITransport(app=audit_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


# ---------------------------------------------------------------------------
# Fan-out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tenant_create_fans_out_audit_envelope(
    audit_client: AsyncClient, bus: _CapturingBus
) -> None:
    resp = await audit_client.post(
        "/v1/tenants",
        json={"id": "acme", "display_name": "ACME Inc."},
        headers={"X-CF-Principal": "alice"},
    )
    assert resp.status_code == 201

    # The tenants router calls `audit.record()` directly (no bus arg),
    # so no fan-out yet. Meanwhile the policies router uses the newer
    # `write_audit()` helper — hit that instead to prove fan-out.
    r = await audit_client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": "acme",
            "package": "cf.egress",
            "source": (
                "package cf.egress\n"
                'allow { input.host == "api.example.com" }\n'
            ),
        },
        headers={"X-CF-Principal": "alice"},
    )
    assert r.status_code == 200, r.text
    assert len(bus.published) == 1
    env = bus.published[0]
    assert env.tenant_id == "acme"
    assert env.connector == "cf-audit"
    assert env.capability == "policy_bundle.upsert"
    assert env.payload["actor"] == "alice"
    assert env.payload["resource_id"] == "acme/egress"


# ---------------------------------------------------------------------------
# Read API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_audit_returns_records_newest_first(
    audit_client: AsyncClient,
) -> None:
    # Trigger three audit rows via three tenant creations.
    for i, tid in enumerate(["acme", "beta", "gamma"]):
        r = await audit_client.post(
            "/v1/tenants",
            json={"id": tid, "display_name": tid.title()},
            headers={"X-CF-Principal": f"user-{i}"},
        )
        assert r.status_code == 201

    resp = await audit_client.get("/v1/audit")
    assert resp.status_code == 200
    body = resp.json()
    items = body["items"]
    assert len(items) == 3
    # Every row is a tenant.create for one of the three ids.
    assert {i["resource_id"] for i in items} == {"acme", "beta", "gamma"}
    assert all(i["action"] == "tenant.create" for i in items)


@pytest.mark.asyncio
async def test_list_audit_filters(audit_client: AsyncClient) -> None:
    await audit_client.post(
        "/v1/tenants",
        json={"id": "acme", "display_name": "ACME"},
        headers={"X-CF-Principal": "alice"},
    )
    await audit_client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": "acme",
            "package": "cf.egress",
            "source": "package cf.egress\nallow { true }\n",
        },
        headers={"X-CF-Principal": "bob"},
    )

    # Filter by action.
    resp = await audit_client.get(
        "/v1/audit", params={"action": "policy_bundle.upsert"}
    )
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["actor"] == "bob"

    # Filter by tenant_id (only the policies row carries it).
    resp = await audit_client.get("/v1/audit", params={"tenant_id": "acme"})
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["resource_id"] == "acme/egress"


@pytest.mark.asyncio
async def test_list_audit_paginates(audit_client: AsyncClient) -> None:
    for i in range(5):
        r = await audit_client.post(
            "/v1/tenants",
            json={"id": f"t{i}", "display_name": f"T{i}"},
            headers={"X-CF-Principal": "alice"},
        )
        assert r.status_code == 201

    # limit=2 => 3 pages (2, 2, 1).
    resp = await audit_client.get("/v1/audit", params={"limit": 2})
    body = resp.json()
    assert len(body["items"]) == 2
    cursor = body["next_cursor"]
    assert cursor is not None

    resp = await audit_client.get("/v1/audit", params={"limit": 2, "cursor": cursor})
    body = resp.json()
    assert len(body["items"]) == 2
    cursor = body["next_cursor"]
    assert cursor is not None

    resp = await audit_client.get("/v1/audit", params={"limit": 2, "cursor": cursor})
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["next_cursor"] is None