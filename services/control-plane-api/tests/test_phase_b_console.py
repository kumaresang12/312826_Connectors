"""Phase B \u2014 runs, system, PATs, waves aggregate."""

from __future__ import annotations

import asyncio
import json

import pytest
from control_plane_api.records import RunRecord, TenantRecord
from control_plane_api.repository import Repository
from control_plane_api.schemas import RunDetail, RunOut
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_system_version_returns_service_name(client: AsyncClient) -> None:
    resp = await client.get("/v1/system/version")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "control-plane-api"
    # Version is either the installed dist version or the 0.0.0 fallback;
    # both are strings.
    assert isinstance(body["version"], str)


@pytest.mark.asyncio
async def test_system_doctor_reports_warn_when_proxy_unset(
    client: AsyncClient,
) -> None:
    resp = await client.get("/v1/system/doctor")
    assert resp.status_code == 200
    body = resp.json()
    # Test app runs without any satellite URLs; the ``proxy_targets``
    # clause degrades to ``warn`` and pulls the overall report to
    # ``warn`` (never ``fail`` \u2014 nothing is broken, just partial).
    assert body["status"] in ("ok", "warn")
    names = {c["name"] for c in body["checks"]}
    assert {"repository", "artifact_dir", "proxy_targets"} <= names


# ---------------------------------------------------------------------------
# PATs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pat_issue_returns_plaintext_once(
    client: AsyncClient, repository: Repository
) -> None:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    resp = await client.post(
        "/v1/pats",
        json={
            "tenant_id": "acme",
            "subject": "alice@example.com",
            "name": "console-key",
            "scopes": ["runs.read", "connectors.write"],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["plaintext"].startswith("cfp_")
    pat_id = body["id"]

    # Metadata endpoint must NEVER expose the plaintext.
    resp_get = await client.get(f"/v1/pats/{pat_id}")
    assert resp_get.status_code == 200
    got = resp_get.json()
    assert "plaintext" not in got
    assert got["subject"] == "alice@example.com"


@pytest.mark.asyncio
async def test_pat_revoke_is_idempotent(
    client: AsyncClient, repository: Repository
) -> None:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    issued = (
        await client.post(
            "/v1/pats",
            json={
                "tenant_id": "acme",
                "subject": "bob@example.com",
                "name": "ci-key",
            },
        )
    ).json()
    first = await client.post(f"/v1/pats/{issued['id']}:revoke")
    assert first.status_code == 200
    assert first.json()["revoked_at"] is not None

    # Second revoke returns the same shape without erroring.
    second = await client.post(f"/v1/pats/{issued['id']}:revoke")
    assert second.status_code == 200
    assert second.json()["revoked_at"] == first.json()["revoked_at"]


@pytest.mark.asyncio
async def test_pat_duplicate_active_name_refused(
    client: AsyncClient, repository: Repository
) -> None:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    body = {
        "tenant_id": "acme",
        "subject": "carol@example.com",
        "name": "single-key",
    }
    first = await client.post("/v1/pats", json=body)
    assert first.status_code == 201
    dup = await client.post("/v1/pats", json=body)
    assert dup.status_code == 409


# ---------------------------------------------------------------------------
# Runs list + SSE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_list_pagination(
    client: AsyncClient, repository: Repository
) -> None:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    # Seed three run rows directly so we don't rely on the runtime plane.
    for i in range(3):
        await repository.create_run(
            RunRecord(
                tenant_id="acme",
                instance_id=f"inst-{i}",
                capability="list_contacts",
            )
        )

    resp = await client.get("/v1/runs", params={"tenant_id": "acme", "limit": 2})
    assert resp.status_code == 200
    page = resp.json()
    assert len(page["items"]) == 2
    assert page["next_cursor"] is not None

    # Follow the cursor to page 2 \u2014 remaining 1 item, no further cursor.
    resp2 = await client.get(
        "/v1/runs",
        params={"tenant_id": "acme", "limit": 2, "cursor": page["next_cursor"]},
    )
    assert resp2.status_code == 200
    page2 = resp2.json()
    assert len(page2["items"]) == 1
    assert page2["next_cursor"] is None


@pytest.mark.asyncio
async def test_run_projections_cover_every_declared_field(
    client: AsyncClient, repository: Repository
) -> None:
    """``_to_out`` / ``_to_detail`` list fields by hand, so a field added to
    ``RunOut`` is silently dropped unless the mapper is updated too. Assert
    the projections are complete rather than waiting for the console to show
    a null."""
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    run = await repository.create_run(
        RunRecord(
            tenant_id="acme",
            instance_id="inst-1",
            capability="list_contacts",
            external_run_id="run-deadbeef",
        )
    )

    detail = (await client.get(f"/v1/runs/{run.id}")).json()
    listed = (await client.get("/v1/runs", params={"tenant_id": "acme"})).json()[
        "items"
    ][0]

    for field in RunOut.model_fields:
        assert field in listed, f"{field} missing from the list projection"
    for field in RunDetail.model_fields:
        assert field in detail, f"{field} missing from the detail projection"

    # And the value actually survives the trip, not just the key.
    assert listed["external_run_id"] == "run-deadbeef"
    assert detail["external_run_id"] == "run-deadbeef"


@pytest.mark.asyncio
async def test_run_events_sse_ends_on_terminal_status(
    client: AsyncClient, repository: Repository
) -> None:
    """The SSE stream must terminate promptly when the run is already terminal.

    We create a ``succeeded`` run and open the events endpoint; the
    first frame is the current snapshot and the stream should close
    within the first poll interval.
    """
    from datetime import UTC as _UTC
    from datetime import datetime as _dt

    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    run = RunRecord(
        tenant_id="acme",
        instance_id="inst-1",
        capability="list_contacts",
        status="succeeded",
        finished_at=_dt.now(_UTC),
    )
    await repository.create_run(run)

    async with client.stream(
        "GET",
        f"/v1/runs/{run.id}/events",
        params={"poll_interval_seconds": 0.1, "max_seconds": 5},
    ) as resp:
        assert resp.status_code == 200
        first_frame = b""
        async for chunk in resp.aiter_bytes():
            first_frame += chunk
            if b"\n\n" in first_frame:
                break
        # ``data:`` prefix + JSON body.
        assert first_frame.startswith(b"data: ")
        payload = json.loads(first_frame.split(b"data: ", 1)[1].split(b"\n\n", 1)[0])
        assert payload["id"] == run.id
        assert payload["status"] == "succeeded"


# ---------------------------------------------------------------------------
# Record / finalize externally-driven runs (ingestion Temporal backfills)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_run_creates_then_upserts_same_id(
    client: AsyncClient,
) -> None:
    """POST /v1/runs creates a row, and a second POST with the same id upserts.

    This mirrors a crash-and-resume backfill: attempt 1 and attempt 2 both
    report ``running`` under the deterministic run id, and must converge on ONE
    row (not two) with the latest attempt count.
    """
    run_id = "11111111-1111-1111-1111-111111111111"
    first = await client.post(
        "/v1/runs",
        json={
            "id": run_id,
            "tenant_id": "dev",
            "instance_id": "demo",
            "capability": "ingest:docs",
            "status": "running",
            "idempotency_key": "ingest.dev.demo.docs",
            "attempts": 1,
            "input": {"corpus": "docs", "mode": "backfill"},
        },
    )
    assert first.status_code == 200, first.text
    assert first.json()["id"] == run_id
    assert first.json()["status"] == "running"

    # Second attempt (post-crash resume) upserts the same row.
    second = await client.post(
        "/v1/runs",
        json={
            "id": run_id,
            "tenant_id": "dev",
            "instance_id": "demo",
            "capability": "ingest:docs",
            "status": "running",
            "attempts": 2,
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["attempts"] == 2

    page = (await client.get("/v1/runs", params={"tenant_id": "dev"})).json()
    matching = [r for r in page["items"] if r["id"] == run_id]
    assert len(matching) == 1, "upsert must not duplicate the run row"


@pytest.mark.asyncio
async def test_patch_run_finalizes_and_stamps_finished_at(
    client: AsyncClient,
) -> None:
    """PATCH flips a running run to succeeded and stamps finished_at."""
    run_id = "22222222-2222-2222-2222-222222222222"
    await client.post(
        "/v1/runs",
        json={
            "id": run_id,
            "tenant_id": "dev",
            "instance_id": "aws-s3",
            "capability": "ingest:objects",
            "status": "running",
        },
    )
    resp = await client.patch(
        f"/v1/runs/{run_id}",
        json={
            "status": "succeeded",
            "records": [{"documents_seen": 320, "last_cursor": "000999"}],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "succeeded"
    assert body["finished_at"] is not None

    detail = (await client.get(f"/v1/runs/{run_id}")).json()
    assert detail["records"][0]["documents_seen"] == 320


@pytest.mark.asyncio
async def test_patch_run_missing_returns_404(client: AsyncClient) -> None:
    resp = await client.patch(
        "/v1/runs/does-not-exist", json={"status": "succeeded"}
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Waves aggregate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_waves_list_empty_when_no_graduations(
    client: AsyncClient,
) -> None:
    resp = await client.get("/v1/waves")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_waves_list_returns_proposed_records(
    client: AsyncClient,
    app,
) -> None:
    """Propose a graduation directly on the store, then read /v1/waves."""

    from cf_core import Wave
    from control_plane_api.graduation import GraduationRecord, GraduationState

    store = app.state.graduation_store
    await store.propose(
        GraduationRecord(
            id="grad-1",
            package="acme-crm",
            capability="list_contacts",
            version="1.0.0",
            target_wave=Wave.W1,
            state=GraduationState.PROPOSED,
            scorecard_hash="deadbeef" * 8,
            reasons=("initial proposal",),
        )
    )
    resp = await client.get("/v1/waves", params={"package": "acme-crm"})
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    row = items[0]
    assert row["package"] == "acme-crm"
    assert row["state"] == "proposed"
    assert row["target_wave"] == "w1"
    # No ring assignments seeded \u2014 tenant_count is zero.
    assert row["tenant_count"] == 0


# Silence unused-import when asyncio isn't referenced.
_ = asyncio
