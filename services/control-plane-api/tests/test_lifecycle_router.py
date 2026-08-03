"""``/v1/packages/{name}/versions/{version}/lifecycle`` router tests."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from cf_core import (
    Capability,
    CapabilityMode,
    ConfigField,
    ConfigSchema,
    ConnectorPackage,
    DeliverySemantic,
    PackageLifecycle,
)
from control_plane_api.records import PackageRecord, PackageVersionRecord


def _manifest(name: str = "acme-crm", version: str = "1.0.0") -> ConnectorPackage:
    return ConnectorPackage(
        name=name,
        version=version,
        display_name="ACME CRM",
        description="Test.",
        vendor="ACME",
        config_schema=ConfigSchema(fields=(ConfigField(name="base_url", type="string", required=True),)),
        capabilities=(
            Capability(
                name="list",
                display_name="List",
                description="List things.",
                mode=CapabilityMode.BATCH,
                delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
            ),
        ),
        min_sdk_version="0.1.0",
    )


@pytest.fixture
async def seeded(app, repository) -> str:
    await repository.upsert_package(
        PackageRecord(name="acme-crm", vendor="ACME", display_name="ACME CRM"),
    )
    await repository.create_version(
        PackageVersionRecord(
            package_name="acme-crm",
            version="1.0.0",
            lifecycle=PackageLifecycle.DRAFT,
            manifest=_manifest(),
        ),
    )
    return "acme-crm"


# ---------------------------------------------------------------------------
# GET /v1/packages/{name}/versions/{version}
# ---------------------------------------------------------------------------


async def test_get_version_returns_row(client: AsyncClient, seeded: str) -> None:
    resp = await client.get(f"/v1/packages/{seeded}/versions/1.0.0")
    assert resp.status_code == 200
    body = resp.json()
    assert body["package_name"] == seeded
    assert body["version"] == "1.0.0"
    assert body["lifecycle"] == "draft"


async def test_get_version_404_when_missing(client: AsyncClient) -> None:
    resp = await client.get("/v1/packages/unknown/versions/9.9.9")
    assert resp.status_code == 404


async def test_get_retired_version_410(
    client: AsyncClient, repository, seeded: str
) -> None:
    await repository.update_version_lifecycle(
        seeded, "1.0.0", PackageLifecycle.RETIRED
    )
    resp = await client.get(f"/v1/packages/{seeded}/versions/1.0.0")
    assert resp.status_code == 410
    assert "retired" in resp.json()["detail"].lower()


async def test_get_deprecated_version_sets_header(
    client: AsyncClient, repository, seeded: str
) -> None:
    await repository.update_version_lifecycle(
        seeded, "1.0.0", PackageLifecycle.DEPRECATED
    )
    resp = await client.get(f"/v1/packages/{seeded}/versions/1.0.0")
    assert resp.status_code == 200
    assert resp.headers.get("Deprecation") == "true"


# ---------------------------------------------------------------------------
# POST /v1/packages/{name}/versions/{version}/lifecycle
# ---------------------------------------------------------------------------


async def test_transition_forward_ok(client: AsyncClient, seeded: str) -> None:
    resp = await client.post(
        f"/v1/packages/{seeded}/versions/1.0.0/lifecycle",
        json={"target": "verified"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["previous"] == "draft"
    assert body["current"] == "verified"


async def test_transition_rejects_illegal_move(
    client: AsyncClient, seeded: str
) -> None:
    # DRAFT -> PUBLISHED is illegal (must go through VERIFIED).
    resp = await client.post(
        f"/v1/packages/{seeded}/versions/1.0.0/lifecycle",
        json={"target": "published"},
    )
    assert resp.status_code == 409


async def test_transition_writes_audit_row(
    client: AsyncClient, seeded: str
) -> None:
    await client.post(
        f"/v1/packages/{seeded}/versions/1.0.0/lifecycle",
        json={"target": "verified"},
    )
    resp = await client.get("/v1/audit")
    rows = resp.json()["items"]
    matching = [r for r in rows if r["action"] == "package.lifecycle"]
    assert matching, rows
    entry = matching[-1]
    assert entry["resource_type"] == "package.version"
    assert entry["resource_id"] == f"{seeded}@1.0.0"
    assert entry["detail"] == {"previous": "draft", "current": "verified"}


async def test_transition_404_when_version_missing(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/packages/unknown/versions/9.9.9/lifecycle",
        json={"target": "verified"},
    )
    assert resp.status_code == 404


async def test_retired_is_terminal_via_api(
    client: AsyncClient, repository, seeded: str
) -> None:
    await repository.update_version_lifecycle(
        seeded, "1.0.0", PackageLifecycle.RETIRED
    )
    for target in ("draft", "verified", "published", "deprecated", "retired"):
        resp = await client.post(
            f"/v1/packages/{seeded}/versions/1.0.0/lifecycle",
            json={"target": target},
        )
        assert resp.status_code == 409, f"{target} should be illegal from RETIRED"
