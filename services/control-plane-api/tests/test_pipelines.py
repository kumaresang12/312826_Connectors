"""Pipeline plane P1 — pipeline CRUD + manual ``:run``.

Covers ``docs/connectors/pipelines.md`` §2 (object model) and the P1
deliverable ("POST/GET/DELETE /v1/pipelines + :run; persist trigger +
source + sinks; PipelineRun store"):

* Create validates the tenant, the source connection, and every sink ref
  (against the P0 registry ``GET /v1/sinks/types`` + ``connection.write``).
* Create / get / list / delete round-trip.
* ``:run`` dispatches the source capability (writing a pending RunRecord to
  the shared runs store) and records a PipelineRun linking that run id with
  a per-sink ``pending`` delivery.
"""

from __future__ import annotations

from typing import Any

import pytest
from control_plane_api.records import (
    PackageRecord,
    PackageVersionRecord,
    TenantRecord,
)
from control_plane_api.repository import Repository
from httpx import AsyncClient


async def _seed_source_connection(
    client: AsyncClient,
    repository: Repository,
    sample_manifest_factory,
    *,
    tenant_id: str = "acme",
    pkg_name: str = "acme-crm",
    name: str = "crm-primary",
) -> str:
    """Create a tenant + published package + connector instance; return its id."""

    await repository.create_tenant(TenantRecord(id=tenant_id, display_name="ACME"))
    await repository.upsert_package(
        PackageRecord(name=pkg_name, vendor="ACME", display_name="ACME CRM")
    )
    await repository.create_version(
        PackageVersionRecord(
            package_name=pkg_name,
            version="1.0.0",
            manifest=sample_manifest_factory(name=pkg_name, version="1.0.0"),
        )
    )
    resp = await client.post(
        "/v1/connectors",
        json={
            "tenant_id": tenant_id,
            "name": name,
            "package_name": pkg_name,
            "package_version": "1.0.0",
            "default_capability": "list_contacts",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _pipeline_body(connection_id: str, **overrides) -> dict:
    body = {
        "tenant_id": "acme",
        "name": "crm-to-cognee",
        "trigger": {"type": "manual"},
        "source": {"connection_id": connection_id, "capability": "list_contacts"},
        "sinks": [{"sink_type": "cognee", "config": {"corpus": "acme/crm"}}],
    }
    body.update(overrides)
    return body


@pytest.mark.asyncio
async def test_create_get_list_pipeline_round_trip(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)

    resp = await client.post("/v1/pipelines", json=_pipeline_body(cid))
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["name"] == "crm-to-cognee"
    assert created["source"]["connection_id"] == cid
    assert created["sinks"][0]["sink_type"] == "cognee"
    assert created["state"] == "active"
    pid = created["id"]

    got = await client.get(f"/v1/pipelines/{pid}")
    assert got.status_code == 200
    assert got.json()["id"] == pid

    listed = await client.get("/v1/pipelines")
    assert listed.status_code == 200
    assert any(p["id"] == pid for p in listed.json())


@pytest.mark.asyncio
async def test_create_rejects_unknown_sink_type(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    body = _pipeline_body(cid, sinks=[{"sink_type": "does-not-exist"}])
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 400
    assert "sink_type" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_rejects_missing_source_connection(
    client: AsyncClient, repository: Repository
) -> None:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    body = _pipeline_body("no-such-instance")
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 404
    assert "source connection" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_connection_write_sink_requires_target(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    # connection.write with no config.connection_id -> 400.
    body = _pipeline_body(cid, sinks=[{"sink_type": "connection.write"}])
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 400
    assert "connection.write" in resp.json()["detail"]

    # connection.write pointing at a real connection (the source itself) -> ok.
    body = _pipeline_body(
        cid,
        name="crm-fanout",
        sinks=[
            {
                "sink_type": "connection.write",
                "config": {"connection_id": cid, "capability": "list_contacts"},
            }
        ],
    )
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_connection_write_sink_requires_a_capability(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """P4: a write sink with no capability names nothing to invoke."""

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    body = _pipeline_body(
        cid,
        sinks=[{"sink_type": "connection.write", "config": {"connection_id": cid}}],
    )
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 400
    assert "config.capability" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_connection_write_rejects_a_capability_the_connector_lacks(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """Caught while the operator is still looking at the form, not at 3am.

    The alternative is a pipeline that validates fine and then fails on every
    trigger — or worse, one that writes the wrong thing.
    """

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    body = _pipeline_body(
        cid,
        sinks=[
            {
                "sink_type": "connection.write",
                "config": {"connection_id": cid, "capability": "delete_everything"},
            }
        ],
    )
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "delete_everything" in detail
    # The error names what *is* available, so the fix does not need a doc dive.
    assert "available:" in detail


@pytest.mark.asyncio
async def test_connection_write_rejects_an_out_of_range_max_writes(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    for bad in (0, 10_000):
        body = _pipeline_body(
            cid,
            sinks=[
                {
                    "sink_type": "connection.write",
                    "config": {
                        "connection_id": cid,
                        "capability": "list_contacts",
                        "max_writes": bad,
                    },
                }
            ],
        )
        resp = await client.post("/v1/pipelines", json=body)
        assert resp.status_code == 400, (bad, resp.text)
        assert "max_writes" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_connection_write_rejects_a_non_object_map(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    body = _pipeline_body(
        cid,
        sinks=[
            {
                "sink_type": "connection.write",
                "config": {
                    "connection_id": cid,
                    "capability": "list_contacts",
                    "map": "text={{summary}}",
                },
            }
        ],
    )
    resp = await client.post("/v1/pipelines", json=body)
    assert resp.status_code == 400
    assert "config.map" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_rejects_an_unrunnable_step(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """P5: a governed step is validated at write time, not at trigger time.

    A step the router accepted but the engine rejects would abort the fan-out
    when the pipeline fires — which for a schedule trigger means discovering a
    typo at 3am instead of in the form that made it.
    """

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)

    resp = await client.post(
        "/v1/pipelines",
        json=_pipeline_body(cid, steps=[{"type": "dlp", "profile": "lenient"}]),
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "steps[0]" in detail
    # Names the profiles that do exist, so the fix needs no doc dive.
    assert "strict" in detail

    resp = await client.post(
        "/v1/pipelines",
        json=_pipeline_body(cid, name="bad-step", steps=[{"type": "summarise"}]),
    )
    assert resp.status_code == 400
    assert "unknown step type" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_accepts_and_returns_governed_steps(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)

    resp = await client.post(
        "/v1/pipelines",
        json=_pipeline_body(
            cid,
            steps=[{"type": "classify"}, {"type": "dlp", "profile": "strict"}],
        ),
    )
    assert resp.status_code == 201, resp.text
    assert [s["type"] for s in resp.json()["steps"]] == ["classify", "dlp"]


@pytest.mark.asyncio
async def test_run_pipeline_dispatches_source_and_records_run(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    created = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()
    pid = created["id"]

    run = await client.post(f"/v1/pipelines/{pid}:run")
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["pipeline_id"] == pid
    assert body["trigger_type"] == "manual"
    assert body["status"] == "running"
    # One source run dispatched.
    assert len(body["run_ids"]) == 1
    source_run_id = body["run_ids"][0]
    # Per-sink delivery is recorded as pending (fan-out execution is P2).
    assert body["sink_delivery"] == [
        {"sink": "cognee", "sink_type": "cognee", "status": "pending"}
    ]

    # The source run landed in the shared runs store (console Runs page).
    run_row = await client.get(f"/v1/runs/{source_run_id}")
    assert run_row.status_code == 200
    assert run_row.json()["capability"] == "list_contacts"

    # And the pipeline run is listable + fetchable.
    runs = await client.get(f"/v1/pipelines/{pid}/runs")
    assert runs.status_code == 200
    assert [r["id"] for r in runs.json()] == [body["id"]]

    one = await client.get(f"/v1/pipelines/{pid}/runs/{body['id']}")
    assert one.status_code == 200
    assert one.json()["id"] == body["id"]


@pytest.mark.asyncio
async def test_patch_is_sparse_and_leaves_omitted_fields_alone(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """P6: editing one node must not blank the ones the form did not send."""

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    created = (
        await client.post(
            "/v1/pipelines",
            json=_pipeline_body(cid, steps=[{"type": "classify"}]),
        )
    ).json()
    pid = created["id"]

    resp = await client.patch(
        f"/v1/pipelines/{pid}", json={"display_name": "CRM to graph"}
    )
    assert resp.status_code == 200, resp.text
    patched = resp.json()
    assert patched["display_name"] == "CRM to graph"
    assert patched["source"] == created["source"]
    assert patched["sinks"] == created["sinks"]
    assert patched["steps"] == created["steps"]
    assert patched["trigger"] == created["trigger"]


@pytest.mark.asyncio
async def test_patch_replaces_sinks_and_steps(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]

    resp = await client.patch(
        f"/v1/pipelines/{pid}",
        json={
            "steps": [{"type": "dlp", "profile": "strict"}],
            "sinks": [
                {"sink_type": "cognee", "config": {"corpus": "acme/crm-v2"}},
                {"sink_type": "outbound-webhook", "config": {"url": "https://x/y"}},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [s["type"] for s in body["steps"]] == ["dlp"]
    assert [s["sink_type"] for s in body["sinks"]] == ["cognee", "outbound-webhook"]
    assert body["sinks"][0]["config"]["corpus"] == "acme/crm-v2"


@pytest.mark.asyncio
async def test_patch_revalidates_exactly_like_create(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """A shape create refuses must not be reachable by editing (P6)."""

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]

    unknown_sink = await client.patch(
        f"/v1/pipelines/{pid}", json={"sinks": [{"sink_type": "does-not-exist"}]}
    )
    assert unknown_sink.status_code == 400
    assert "sink_type" in unknown_sink.json()["detail"]

    bad_step = await client.patch(
        f"/v1/pipelines/{pid}", json={"steps": [{"type": "summarise"}]}
    )
    assert bad_step.status_code == 400
    assert "unknown step type" in bad_step.json()["detail"]

    no_sinks = await client.patch(f"/v1/pipelines/{pid}", json={"sinks": []})
    assert no_sinks.status_code == 400
    assert "at least one sink" in no_sinks.json()["detail"]

    bad_source = await client.patch(
        f"/v1/pipelines/{pid}", json={"source": {"connection_id": "nope"}}
    )
    assert bad_source.status_code == 404
    assert "source connection" in bad_source.json()["detail"]

    # None of the rejected patches were applied.
    still = (await client.get(f"/v1/pipelines/{pid}")).json()
    assert [s["sink_type"] for s in still["sinks"]] == ["cognee"]
    assert still["steps"] == []
    assert still["source"]["connection_id"] == cid


@pytest.mark.asyncio
async def test_patching_the_trigger_moves_the_schedule_due_time(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """P6 + P3: the trigger edit is what enrols (or releases) the row.

    ``next_run_at`` is the only thing the schedule loop looks at, so switching
    a schedule to manual has to clear it — otherwise a pipeline the operator
    just made manual keeps firing on the old cadence.
    """

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]
    assert (await client.get(f"/v1/pipelines/{pid}")).json()["next_run_at"] is None

    scheduled = await client.patch(
        f"/v1/pipelines/{pid}",
        json={"trigger": {"type": "schedule", "schedule": "15m"}},
    )
    assert scheduled.status_code == 200, scheduled.text
    assert scheduled.json()["next_run_at"] is not None

    back_to_manual = await client.patch(
        f"/v1/pipelines/{pid}", json={"trigger": {"type": "manual"}}
    )
    assert back_to_manual.status_code == 200
    assert back_to_manual.json()["next_run_at"] is None

    bad = await client.patch(
        f"/v1/pipelines/{pid}",
        json={"trigger": {"type": "schedule", "schedule": "every other tuesday"}},
    )
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_patch_can_pause_a_pipeline(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]

    resp = await client.patch(f"/v1/pipelines/{pid}", json={"state": "paused"})
    assert resp.status_code == 200
    assert resp.json()["state"] == "paused"

    assert (
        await client.patch(f"/v1/pipelines/{pid}", json={"state": "sideways"})
    ).status_code == 422


@pytest.mark.asyncio
async def test_patch_unknown_pipeline_404(client: AsyncClient) -> None:
    resp = await client.patch("/v1/pipelines/nope", json={"display_name": "x"})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_pipeline(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]

    resp = await client.delete(f"/v1/pipelines/{pid}")
    assert resp.status_code == 204
    assert (await client.get(f"/v1/pipelines/{pid}")).status_code == 404


@pytest.mark.asyncio
async def test_run_unknown_pipeline_404(client: AsyncClient) -> None:
    resp = await client.post("/v1/pipelines/nope:run")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_finalizing_a_source_run_over_patch_fans_out(
    app: Any, client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """``PATCH /v1/runs/{id}`` is the *other* completion lane, and must fan out.

    Runs whose orchestration lives elsewhere (the ingestion worker on
    Temporal) finalize here rather than through ``cf.results.*``. If only the
    Kafka consumer fanned out, such a pipeline's deliveries would stay
    ``pending`` for ever.
    """

    from control_plane_api.pipeline_sinks import SinkContext, SinkResolver

    delivered: list[SinkContext] = []

    class _Sink:
        async def deliver(self, ctx: SinkContext) -> int:
            delivered.append(ctx)
            return len(ctx.records)

    resolver = SinkResolver()
    resolver.register("cognee", _Sink())
    app.state.sink_resolver = resolver

    cid = await _seed_source_connection(client, repository, sample_manifest_factory)
    pid = (await client.post("/v1/pipelines", json=_pipeline_body(cid))).json()["id"]
    prun = (await client.post(f"/v1/pipelines/{pid}:run")).json()

    patched = await client.patch(
        f"/v1/runs/{prun['run_ids'][0]}",
        json={"status": "succeeded", "records": [{"id": "1"}]},
    )
    assert patched.status_code == 200, patched.text

    assert len(delivered) == 1
    # The pipeline's own config reached the sink, not the connector's default.
    assert delivered[0].config == {"corpus": "acme/crm"}
    assert delivered[0].records == [{"id": "1"}]

    final = (await client.get(f"/v1/pipelines/{pid}/runs/{prun['id']}")).json()
    assert final["status"] == "succeeded"
    assert final["sink_delivery"][0]["status"] == "ok"
