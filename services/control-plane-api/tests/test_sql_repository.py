"""End-to-end tests for `SQLAlchemyRepository`.

Runs the full control-plane HTTP surface against a SQLite database
whose schema was created by our Alembic migrations. Skipped when the
`[sql]` extra isn't installed.
"""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="control-plane-api[sql] extra not installed",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def sql_repository() -> AsyncIterator[Any]:
    """A `SQLAlchemyRepository` whose schema is created by Alembic.

    Uses a temp-file SQLite DB (Alembic + async engines don't share an
    in-memory `:memory:` connection cleanly). The temp file is deleted
    on teardown.
    """

    from alembic import command
    from alembic.config import Config
    from control_plane_api.db.repository import SQLAlchemyRepository
    from control_plane_api.db.session import build_engine, build_sessionmaker

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"cp-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"

        # Run Alembic upgrade -> head against the same URL.
        alembic_ini = (
            Path(__file__).resolve().parents[1] / "alembic.ini"
        )
        cfg = Config(str(alembic_ini))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")

        engine = build_engine(url)
        sm = build_sessionmaker(engine)
        try:
            yield SQLAlchemyRepository(sm)
        finally:
            await engine.dispose()


@pytest_asyncio.fixture
async def sql_client(sql_repository: Any) -> AsyncIterator[Any]:
    from control_plane_api.app import create_app
    from control_plane_api.opa import AllowAllOPAClient
    from httpx import ASGITransport, AsyncClient

    app = create_app(repository=sql_repository, opa_client=AllowAllOPAClient())
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


# ---------------------------------------------------------------------------
# Repository-level tests
# ---------------------------------------------------------------------------


pytestmark_asyncio = pytest.mark.asyncio


async def test_sql_tenant_lifecycle(sql_repository: Any) -> None:
    from control_plane_api.records import TenantRecord
    from control_plane_api.repository import DuplicateError

    t = TenantRecord(id="acme", display_name="ACME")
    created = await sql_repository.create_tenant(t)
    assert created.id == "acme"
    assert created.created_at.tzinfo is not None  # UTC re-attached on read

    fetched = await sql_repository.get_tenant("acme")
    assert fetched is not None and fetched.display_name == "ACME"

    with pytest.raises(DuplicateError):
        await sql_repository.create_tenant(t)

    listed = await sql_repository.list_tenants()
    assert [x.id for x in listed] == ["acme"]


async def test_sql_package_versions_round_trip(
    sql_repository: Any, sample_manifest_factory: Any
) -> None:
    from control_plane_api.records import PackageRecord, PackageVersionRecord
    from control_plane_api.repository import DuplicateError

    manifest = sample_manifest_factory(version="1.0.0")
    await sql_repository.upsert_package(
        PackageRecord(
            name=manifest.name,
            vendor=manifest.vendor,
            display_name=manifest.display_name,
        )
    )
    v1 = PackageVersionRecord(
        package_name=manifest.name, version="1.0.0", manifest=manifest
    )
    await sql_repository.create_version(v1)

    # Duplicate insert is caught + translated to DuplicateError.
    with pytest.raises(DuplicateError):
        await sql_repository.create_version(v1)

    # Manifest round-trips as a real ConnectorPackage (not a raw dict).
    fetched = await sql_repository.get_version(manifest.name, "1.0.0")
    assert fetched is not None
    assert fetched.manifest.name == manifest.name
    assert fetched.manifest.capabilities[0].name == "list_contacts"

    latest = await sql_repository.latest_version(manifest.name)
    assert latest is not None and latest.version == "1.0.0"


async def test_sql_binding_unique_triplet(sql_repository: Any) -> None:
    from control_plane_api.records import RoleBindingRecord, RoleRecord, TenantRecord
    from control_plane_api.repository import DuplicateError

    await sql_repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    await sql_repository.create_role(RoleRecord(id="op"))
    b = RoleBindingRecord(tenant_id="acme", principal="spiffe://x", role_id="op")
    await sql_repository.create_binding(b)

    with pytest.raises(DuplicateError):
        await sql_repository.create_binding(
            RoleBindingRecord(tenant_id="acme", principal="spiffe://x", role_id="op")
        )


async def test_sql_secret_alias_unique_per_tenant(sql_repository: Any) -> None:
    from control_plane_api.records import SecretRefRecord, TenantRecord
    from control_plane_api.repository import DuplicateError

    await sql_repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    ref = SecretRefRecord(
        tenant_id="acme",
        alias="sf-token",
        uri="vault://kv/data/tenants/acme/salesforce#token",
    )
    await sql_repository.create_secret_ref(ref)
    with pytest.raises(DuplicateError):
        await sql_repository.create_secret_ref(
            SecretRefRecord(
                tenant_id="acme",
                alias="sf-token",
                uri="vault://kv/data/tenants/acme/other#token",
            )
        )


# ---------------------------------------------------------------------------
# HTTP-level smoke against the SQL backend
# ---------------------------------------------------------------------------


async def test_http_full_flow_on_sql_backend(
    sql_client: Any, sample_manifest_factory: Any
) -> None:
    # tenant
    r = await sql_client.post(
        "/v1/tenants", json={"id": "acme", "display_name": "ACME"}
    )
    assert r.status_code == 201, r.text

    # package v1
    manifest = sample_manifest_factory(version="1.0.0")
    r = await sql_client.post(
        "/v1/packages", json={"manifest": manifest.model_dump(mode="json")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["breaking"] is False

    # readyz probes the actual DB and reports ok
    r = await sql_client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["repository"] == "ok"


async def test_readyz_on_inmemory_backend(client: Any) -> None:
    r = await client.get("/readyz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Phase B parity: connector instances, runs, checkpoints, PATs, flags.
#
# Each asserts the SQL backend matches the InMemoryRepository contract
# these routers already depend on.
# ---------------------------------------------------------------------------


async def test_sql_connector_instance_lifecycle(sql_repository: Any) -> None:
    from control_plane_api.records import ConnectorInstanceRecord
    from control_plane_api.repository import DuplicateError, NotFoundError

    inst = ConnectorInstanceRecord(
        tenant_id="acme",
        name="sf-prod",
        package_name="salesforce-orders",
        package_version="0.1.0",
        config={"base_url": "https://acme.my.salesforce.com"},
    )
    created = await sql_repository.create_connector_instance(inst)
    assert created.created_at.tzinfo is not None

    # (tenant_id, name) is unique.
    with pytest.raises(DuplicateError):
        await sql_repository.create_connector_instance(
            ConnectorInstanceRecord(
                tenant_id="acme",
                name="sf-prod",
                package_name="salesforce-orders",
                package_version="0.2.0",
            )
        )

    fetched = await sql_repository.get_connector_instance(created.id)
    assert fetched is not None and fetched.config["base_url"].endswith("salesforce.com")

    listed = await sql_repository.list_connector_instances(tenant_id="acme")
    assert [i.name for i in listed] == ["sf-prod"]

    updated = await sql_repository.update_connector_instance(
        created.model_copy(update={"state": "paused"})
    )
    assert updated.state == "paused"

    with pytest.raises(NotFoundError):
        await sql_repository.update_connector_instance(
            ConnectorInstanceRecord(
                id="does-not-exist",
                tenant_id="acme",
                name="ghost",
                package_name="x",
                package_version="0.0.0",
            )
        )

    assert await sql_repository.delete_connector_instance(created.id) is True
    assert await sql_repository.delete_connector_instance(created.id) is False


async def test_sql_run_pagination_newest_first(sql_repository: Any) -> None:
    from datetime import UTC, datetime, timedelta

    from control_plane_api.records import RunRecord

    base = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(3):
        await sql_repository.create_run(
            RunRecord(
                id=f"run-{i}",
                tenant_id="acme",
                instance_id="inst-1",
                capability="list_orders",
                started_at=base + timedelta(minutes=i),
            )
        )

    page, cursor = await sql_repository.list_runs(tenant_id="acme", limit=2)
    # Newest first.
    assert [r.id for r in page] == ["run-2", "run-1"]
    assert cursor == "run-1"

    page2, cursor2 = await sql_repository.list_runs(
        tenant_id="acme", cursor=cursor, limit=2
    )
    assert [r.id for r in page2] == ["run-0"]
    assert cursor2 is None

    # Update transitions status + terminal fields.
    updated = await sql_repository.update_run(
        page[0].model_copy(
            update={"status": "succeeded", "finished_at": base + timedelta(hours=1)}
        )
    )
    assert updated.status == "succeeded"
    assert updated.finished_at is not None and updated.finished_at.tzinfo is not None


async def test_sql_checkpoint_latest_wins(sql_repository: Any) -> None:
    from control_plane_api.records import CheckpointRecord
    from control_plane_api.repository import DuplicateError

    cp1 = CheckpointRecord(
        tenant_id="acme",
        instance_id="inst-1",
        capability="stream_changes",
        sequence=5,
        payload={"lsn": "0/16B6C50"},
    )
    await sql_repository.upsert_checkpoint(cp1)

    # Advancing is fine (same (instance, capability) key, in-place update).
    cp2 = cp1.model_copy(update={"sequence": 9, "payload": {"lsn": "0/16B7000"}})
    saved = await sql_repository.upsert_checkpoint(cp2)
    assert saved.sequence == 9

    # Going backwards is refused.
    with pytest.raises(DuplicateError):
        await sql_repository.upsert_checkpoint(
            cp1.model_copy(update={"sequence": 1})
        )

    listed = await sql_repository.list_checkpoints(instance_id="inst-1")
    assert len(listed) == 1 and listed[0].sequence == 9


async def test_sql_pat_active_name_unique_then_revoke(sql_repository: Any) -> None:
    from control_plane_api.records import PATRecord
    from control_plane_api.repository import DuplicateError

    hash_hex = "a" * 64
    p = PATRecord(
        tenant_id="acme", subject="spiffe://x", name="ci-token", token_hash=hash_hex
    )
    created = await sql_repository.create_pat(p)

    with pytest.raises(DuplicateError):
        await sql_repository.create_pat(
            PATRecord(
                tenant_id="acme",
                subject="spiffe://x",
                name="ci-token",
                token_hash="b" * 64,
            )
        )

    revoked = await sql_repository.revoke_pat(created.id)
    assert revoked is not None and revoked.revoked_at is not None

    # After revoke, the name frees up.
    await sql_repository.create_pat(
        PATRecord(
            tenant_id="acme",
            subject="spiffe://x",
            name="ci-token",
            token_hash="c" * 64,
        )
    )
    assert await sql_repository.revoke_pat("missing") is None


async def test_sql_feature_flag_upsert(sql_repository: Any) -> None:
    from control_plane_api.records import FeatureFlagRecord

    f = FeatureFlagRecord(tenant_id="acme", key="new-ui", value=False)
    created = await sql_repository.upsert_feature_flag(f)

    # Upsert on the same (tenant, key) updates in place, keeps one row.
    await sql_repository.upsert_feature_flag(
        FeatureFlagRecord(tenant_id="acme", key="new-ui", value=True, description="on")
    )
    flags = await sql_repository.list_feature_flags(tenant_id="acme")
    assert len(flags) == 1
    assert flags[0].value is True and flags[0].description == "on"

    assert await sql_repository.delete_feature_flag(created.id) is True
    assert await sql_repository.list_feature_flags(tenant_id="acme") == []


async def test_sql_connector_instance_survives_reopen(tmp_path: Any) -> None:
    """Durability proof: a row written through one sessionmaker is still
    readable after the engine is disposed and rebuilt (mirrors a pod
    restart against the same database)."""
    import uuid as _uuid

    from alembic import command
    from alembic.config import Config
    from control_plane_api.db.repository import SQLAlchemyRepository
    from control_plane_api.db.session import build_engine, build_sessionmaker
    from control_plane_api.records import ConnectorInstanceRecord

    db_path = tmp_path / f"cp-{_uuid.uuid4().hex}.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")

    engine = build_engine(url)
    repo = SQLAlchemyRepository(build_sessionmaker(engine))
    created = await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id="acme",
            name="durable",
            package_name="salesforce-orders",
            package_version="0.1.0",
        )
    )
    await engine.dispose()

    engine2 = build_engine(url)
    repo2 = SQLAlchemyRepository(build_sessionmaker(engine2))
    try:
        again = await repo2.get_connector_instance(created.id)
        assert again is not None and again.name == "durable"
    finally:
        await engine2.dispose()


# ---------------------------------------------------------------------------
# Pipeline plane P3: schedule claiming on the SQL backend
# ---------------------------------------------------------------------------


async def _schedule_pipeline(repo: Any, *, name: str, due: Any, **kw: Any) -> Any:
    from control_plane_api.records import PipelineRecord

    return await repo.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name=name,
            trigger={"type": "schedule", "schedule": "15m"},
            next_run_at=due,
            **kw,
        )
    )


async def test_sql_claim_due_pipelines_is_exactly_once(sql_repository: Any) -> None:
    """The compare-and-set claim is what makes multi-replica scheduling safe.

    Exercised against SQL specifically: the in-memory store gets atomicity
    from a single lock, so it cannot show that the guarded ``UPDATE`` is
    doing its job here.
    """

    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    created = await _schedule_pipeline(
        sql_repository, name="due-now", due=now - timedelta(minutes=1)
    )

    first = await sql_repository.claim_due_pipelines(now=now)
    second = await sql_repository.claim_due_pipelines(now=now)

    assert [p.id for p in first] == [created.id]
    assert second == []

    after = await sql_repository.get_pipeline(created.id)
    assert after is not None and after.next_run_at is not None
    assert after.next_run_at > now


async def test_sql_claim_ignores_unscheduled_future_and_paused(
    sql_repository: Any,
) -> None:
    from datetime import UTC, datetime, timedelta

    from control_plane_api.records import PipelineRecord

    now = datetime.now(UTC)
    await _schedule_pipeline(sql_repository, name="later", due=now + timedelta(hours=1))
    await _schedule_pipeline(
        sql_repository, name="paused", due=now - timedelta(minutes=1), state="paused"
    )
    # A manual pipeline has no due-time at all, which is how the loop's
    # ``next_run_at IS NOT NULL`` predicate excludes it without reading JSON.
    await sql_repository.create_pipeline(
        PipelineRecord(tenant_id="acme", name="manual", trigger={"type": "manual"})
    )

    assert await sql_repository.claim_due_pipelines(now=now) == []


async def test_sql_claim_disowns_an_unparseable_schedule(sql_repository: Any) -> None:
    """Otherwise the loop would re-read the same row every tick for ever."""

    from datetime import UTC, datetime, timedelta

    from control_plane_api.records import PipelineRecord

    now = datetime.now(UTC)
    created = await sql_repository.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name="bad-schedule",
            trigger={"type": "schedule", "schedule": "whenever"},
            next_run_at=now - timedelta(minutes=1),
        )
    )

    assert await sql_repository.claim_due_pipelines(now=now) == []
    after = await sql_repository.get_pipeline(created.id)
    assert after is not None and after.next_run_at is None


async def test_sql_pipeline_due_time_survives_reopen(sql_repository: Any) -> None:
    """``next_run_at`` is real schema, so a restart does not lose the schedule."""

    from datetime import UTC, datetime, timedelta

    due = (datetime.now(UTC) + timedelta(minutes=30)).replace(microsecond=0)
    created = await _schedule_pipeline(sql_repository, name="persisted", due=due)

    again = await sql_repository.get_pipeline(created.id)
    assert again is not None and again.next_run_at == due


async def test_sql_pipeline_run_records_governed_steps(sql_repository: Any) -> None:
    """P5: the step audit is persisted, not just logged.

    It is the only durable record that a pipeline dropped records, so it has to
    survive the process that wrote it.
    """

    from control_plane_api.records import PipelineRecord, PipelineRunRecord

    pipeline = await sql_repository.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name="governed",
            steps=[{"type": "dlp", "profile": "strict"}],
        )
    )
    created = await sql_repository.create_pipeline_run(
        PipelineRunRecord(pipeline_id=pipeline.id, tenant_id="acme", status="running")
    )
    # Nothing recorded yet, and a null column reads back as an empty list.
    assert created.steps_applied == []

    await sql_repository.update_pipeline_run(
        created.model_copy(
            update={
                "status": "succeeded",
                "steps_applied": [
                    {
                        "type": "dlp",
                        "records_in": 3,
                        "records_out": 2,
                        "refused": 1,
                        "detail": "profile=strict",
                    }
                ],
            }
        )
    )

    saved = await sql_repository.get_pipeline_run(created.id)
    assert saved is not None
    assert saved.steps_applied[0]["refused"] == 1
    assert saved.steps_applied[0]["detail"] == "profile=strict"
    # And the pipeline's own step list round-trips alongside it.
    assert (await sql_repository.get_pipeline(pipeline.id)).steps[0]["type"] == "dlp"


# ---------------------------------------------------------------------------
# Pipeline run durability: reconcile claiming on the SQL backend
# ---------------------------------------------------------------------------


async def _stalled_run(repo: Any, *, status: str = "running", **kw: Any) -> Any:
    from control_plane_api.records import PipelineRecord, PipelineRunRecord

    pipeline = await repo.create_pipeline(
        PipelineRecord(tenant_id="acme", name=f"stalled-{status}-{len(kw)}")
    )
    return await repo.create_pipeline_run(
        PipelineRunRecord(
            pipeline_id=pipeline.id, tenant_id="acme", status=status, **kw
        )
    )


async def test_sql_claim_pipeline_run_is_exactly_once(sql_repository: Any) -> None:
    """Two replicas sweeping the same instant must not both recover a run.

    Worth exercising against SQL specifically for the null case: a fresh run has
    ``next_reconcile_at IS NULL``, and because ``NULL = NULL`` is never true a
    single ``== previous`` guard would match no rows and silently claim nothing.
    """

    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    created = await _stalled_run(sql_repository)
    assert created.next_reconcile_at is None

    first = await sql_repository.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )
    second = await sql_repository.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )

    assert [r.id for r in first] == [created.id]
    assert second == []
    # The lease is on the returned record, not just in the database: callers
    # write claimed records back, and a stale value would release the lease.
    assert first[0].next_reconcile_at == now + timedelta(seconds=30)
    after = await sql_repository.get_pipeline_run(created.id)
    assert after is not None and after.next_reconcile_at == now + timedelta(seconds=30)

    # A second claim of an *already leased* row exercises the non-null branch of
    # the same guard.
    assert (
        await sql_repository.claim_pipeline_runs_for_reconcile(
            status="running", now=now + timedelta(seconds=10), lease_seconds=30.0
        )
        == []
    )
    assert await sql_repository.claim_pipeline_runs_for_reconcile(
        status="running", now=now + timedelta(seconds=31), lease_seconds=30.0
    )


async def test_sql_claim_respects_status_and_staleness(sql_repository: Any) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    await _stalled_run(sql_repository, status="succeeded")
    await _stalled_run(sql_repository, status="running", started_at=now)

    assert (
        await sql_repository.claim_pipeline_runs_for_reconcile(
            status="running",
            now=now,
            lease_seconds=30.0,
            stale_before=now - timedelta(minutes=5),
        )
        == []
    ), "a young run is not yet a stall candidate"
    assert (
        await sql_repository.claim_pipeline_runs_for_reconcile(
            status="failed", now=now, lease_seconds=30.0
        )
        == []
    )


async def test_sql_reconcile_attempts_survive_a_restart(sql_repository: Any) -> None:
    """The give-up budget is only a bound if it outlives the process."""

    created = await _stalled_run(sql_repository)
    assert created.reconcile_attempts == 0

    await sql_repository.update_pipeline_run(
        created.model_copy(update={"reconcile_attempts": 3})
    )

    saved = await sql_repository.get_pipeline_run(created.id)
    assert saved is not None and saved.reconcile_attempts == 3


# ---------------------------------------------------------------------------
# Trigger durability: the dedupe index and the claimed-tick stamp
# ---------------------------------------------------------------------------


async def test_sql_trigger_key_is_unique_per_pipeline(sql_repository: Any) -> None:
    """The schema, not the process, is what stops a replayed trigger re-running.

    Exercised against SQL because this *is* the guarantee: an in-memory check
    cannot survive the crash that produces the duplicate in the first place.
    """

    from control_plane_api.records import PipelineRecord, PipelineRunRecord
    from control_plane_api.repository import DuplicateError

    pipeline = await sql_repository.create_pipeline(
        PipelineRecord(tenant_id="acme", name="dedupe-me")
    )

    async def _run() -> Any:
        return await sql_repository.create_pipeline_run(
            PipelineRunRecord(
                pipeline_id=pipeline.id,
                tenant_id="acme",
                status="running",
                trigger_key="event:evt-1",
            )
        )

    await _run()
    with pytest.raises(DuplicateError):
        await _run()  # a distinct run id, but the same trigger


async def test_sql_trigger_key_is_scoped_to_one_pipeline(sql_repository: Any) -> None:
    """Fan-in: one event legitimately drives every pipeline that matches it."""

    from control_plane_api.records import PipelineRecord, PipelineRunRecord

    for name in ("fan-in-a", "fan-in-b"):
        pipeline = await sql_repository.create_pipeline(
            PipelineRecord(tenant_id="acme", name=name)
        )
        await sql_repository.create_pipeline_run(
            PipelineRunRecord(
                pipeline_id=pipeline.id,
                tenant_id="acme",
                status="running",
                trigger_key="event:shared",
            )
        )


async def test_sql_manual_runs_are_left_unconstrained(sql_repository: Any) -> None:
    """A human asking twice means twice, so NULL keys must not collide.

    The reason this is a SQL test: it depends on NULLs not conflicting in a
    unique index, which is a property of the backend rather than of our code.
    """

    from control_plane_api.records import PipelineRecord, PipelineRunRecord

    pipeline = await sql_repository.create_pipeline(
        PipelineRecord(tenant_id="acme", name="manual-twice")
    )
    for _ in range(3):
        await sql_repository.create_pipeline_run(
            PipelineRunRecord(
                pipeline_id=pipeline.id, tenant_id="acme", status="running"
            )
        )

    runs = await sql_repository.list_pipeline_runs(pipeline_id=pipeline.id)
    assert len(runs) == 3
    assert all(r.trigger_key is None for r in runs)


async def test_sql_claim_stamps_the_tick_and_clearing_releases_it(
    sql_repository: Any,
) -> None:
    """The stamp is what makes an interrupted firing detectable at all."""

    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    due = now - timedelta(minutes=1)
    created = await _schedule_pipeline(sql_repository, name="stamp-me", due=due)

    claimed = await sql_repository.claim_due_pipelines(now=now)
    assert claimed[0].pending_tick_at == due

    # Visible to the recovery sweep, which is the only reason to persist it.
    abandoned = await sql_repository.list_pipelines_with_abandoned_tick(before=now)
    assert [p.id for p in abandoned] == [created.id]

    await sql_repository.clear_pending_tick(created.id)
    assert await sql_repository.list_pipelines_with_abandoned_tick(before=now) == []
    after = await sql_repository.get_pipeline(created.id)
    assert after is not None and after.pending_tick_at is None


async def test_sql_editing_a_pipeline_cannot_drop_a_claimed_tick(
    sql_repository: Any,
) -> None:
    """A PATCH carrying a record read before the claim must not clear the stamp.

    That would lose the scheduled run the stamp exists to protect, so
    ``update_pipeline`` deliberately does not write this column.
    """

    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    stale = await _schedule_pipeline(
        sql_repository, name="patch-race", due=now - timedelta(minutes=1)
    )
    await sql_repository.claim_due_pipelines(now=now)

    await sql_repository.update_pipeline(
        stale.model_copy(update={"display_name": "renamed"})
    )

    after = await sql_repository.get_pipeline(stale.id)
    assert after is not None
    assert after.display_name == "renamed"
    assert after.pending_tick_at is not None
