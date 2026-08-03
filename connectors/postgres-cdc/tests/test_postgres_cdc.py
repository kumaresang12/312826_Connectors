"""Unit tests for PostgresCDCConnector.

Every test injects a ``FakeReplicationClient`` so the connector never
touches a live Postgres. The 9-method contract is exercised by
``TestContract``; the streaming + checkpointing + poison paths are
exercised by the execute tests.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    ConnectionConfig,
    ExecutionPlan,
    HealthStatus,
    SecretRef,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    RunContext,
    SupportsCDC,
    TerminalError,
)

from cf_connector_postgres_cdc import (
    POISON_PK_VALUE,
    PostgresCDCConnector,
    RawChange,
    ReplicationClient,
)


# ---------------------------------------------------------------------------
# Test fakes
# ---------------------------------------------------------------------------


class FakeReplicationClient:
    """In-memory ReplicationClient.

    ``queue`` is the list of ``RawChange`` events ``read_changes`` will
    return in FIFO order (truncated by ``max_events``). Every call is
    captured for assertion.
    """

    def __init__(self, queue: list[RawChange] | None = None) -> None:
        self.queue: list[RawChange] = list(queue or [])
        self.started_with: dict[str, Any] | None = None
        self.confirmed: list[str] = []
        self.closed = False

    async def start(
        self,
        *,
        slot_name: str,
        publication: str,
        start_lsn: str | None,
    ) -> None:
        self.started_with = {
            "slot_name": slot_name,
            "publication": publication,
            "start_lsn": start_lsn,
        }

    async def read_changes(self, *, max_events: int) -> list[RawChange]:
        batch = self.queue[:max_events]
        self.queue = self.queue[max_events:]
        return batch

    async def confirm(self, *, lsn: str) -> None:
        self.confirmed.append(lsn)

    async def close(self) -> None:
        self.closed = True


def _raw(
    lsn: str,
    *,
    stream: str = "public.orders",
    op: str = "insert",
    pk: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> RawChange:
    return RawChange(
        lsn=lsn,
        stream=stream,
        op=op,  # type: ignore[arg-type]
        primary_key=pk if pk is not None else {"id": 1},
        before=before,
        after=after,
        occurred_at=datetime(2025, 1, 1, tzinfo=UTC),
    )


def make_config(**overrides: Any) -> ConnectionConfig:
    return ConnectionConfig(
        connector="postgres-cdc",
        connector_version="0.1.0",
        tenant="acme",
        values={
            "host": overrides.pop("host", "db.internal"),
            "port": overrides.pop("port", 5432),
            "database": overrides.pop("database", "app"),
            "user": overrides.pop("user", "replicator"),
            "slot_name": overrides.pop("slot_name", "cf_slot"),
            "publication": overrides.pop("publication", "cf_pub"),
            "streams": overrides.pop("streams", []),
        },
        secret_refs={
            "password": SecretRef(
                uri="vault://kv/data/tenants/acme/postgres-cdc#password"
            ),
        },
        **overrides,
    )


def make_context(*, with_checkpoint: bool = True) -> RunContext:
    resolver = InMemorySecretResolver()
    resolver.register(
        "vault://kv/data/tenants/acme/postgres-cdc#password", "s3cret"
    )
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle() if with_checkpoint else None,
    )


def _make(client: ReplicationClient) -> PostgresCDCConnector:
    return PostgresCDCConnector(client=client)


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(PostgresCDCConnector(), ConnectorPlugin)

    async def test_advertises_cdc_trait(self) -> None:
        assert isinstance(PostgresCDCConnector(), SupportsCDC)

    async def test_spec_declares_stream_changes(self) -> None:
        pkg = await PostgresCDCConnector().spec()
        assert pkg.name == "postgres-cdc"
        assert {cap.name for cap in pkg.capabilities} == {"stream_changes"}
        cap: Capability = next(iter(pkg.capabilities))
        assert cap.mode is CapabilityMode.STREAM
        assert CapabilityTrait.CDC in cap.traits

    async def test_validate_rejects_missing_host(self) -> None:
        c = PostgresCDCConnector()
        cfg = make_config(host="")
        with pytest.raises(ConfigError, match="host"):
            await c.validate(cfg)

    async def test_validate_rejects_bad_port(self) -> None:
        c = PostgresCDCConnector()
        cfg = make_config(port=0)
        with pytest.raises(ConfigError, match="port"):
            await c.validate(cfg)

    async def test_validate_rejects_stream_without_schema_dot(self) -> None:
        c = PostgresCDCConnector()
        cfg = make_config(streams=["orders"])  # no schema.
        with pytest.raises(ConfigError, match="streams"):
            await c.validate(cfg)

    async def test_validate_requires_password_ref(self) -> None:
        c = PostgresCDCConnector()
        cfg = ConnectionConfig(
            connector="postgres-cdc",
            connector_version="0.1.0",
            tenant="acme",
            values={
                "host": "db",
                "database": "app",
                "user": "u",
                "slot_name": "s",
                "publication": "p",
            },
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="password"):
            await c.validate(cfg)

    async def test_validate_accepts_a_good_config(self) -> None:
        await PostgresCDCConnector().validate(make_config())

    async def test_discover_returns_slot_shape(self) -> None:
        cat = await PostgresCDCConnector().discover(
            make_config(streams=["public.orders", "public.users"])
        )
        assert cat["slot_name"] == "cf_slot"
        assert cat["publication"] == "cf_pub"
        assert cat["cursor_kind"] == "postgres-lsn"
        assert cat["streams"] == ["public.orders", "public.users"]

    async def test_plan_stream_changes_defaults_max_events(self) -> None:
        plan = await PostgresCDCConnector().plan(
            make_config(), "stream_changes", {}
        )
        assert isinstance(plan, ExecutionPlan)
        assert plan.capability == "stream_changes"
        assert plan.partitions[0].bounds["max_events"] == 1000

    async def test_plan_rejects_bad_lsn(self) -> None:
        with pytest.raises(ConfigError, match="LSN"):
            await PostgresCDCConnector().plan(
                make_config(), "stream_changes", {"start_lsn": "not-an-lsn"}
            )

    async def test_plan_rejects_non_positive_max_events(self) -> None:
        with pytest.raises(ConfigError, match="max_events"):
            await PostgresCDCConnector().plan(
                make_config(), "stream_changes", {"max_events": 0}
            )

    async def test_plan_unknown_capability_is_config_error(self) -> None:
        with pytest.raises(ConfigError):
            await PostgresCDCConnector().plan(
                make_config(), "delete_all_the_things", {}
            )

    async def test_health_is_healthy_for_good_config(self) -> None:
        report = await PostgresCDCConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_is_unhealthy_for_bad_config(self) -> None:
        report = await PostgresCDCConnector().health(make_config(host=""))
        assert report.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Execute path
# ---------------------------------------------------------------------------


class TestExecuteHappyPath:
    async def test_emits_change_events_in_order(self) -> None:
        client = FakeReplicationClient(
            queue=[
                _raw("0/10", op="insert", pk={"id": 1}, after={"id": 1, "n": "a"}),
                _raw("0/20", op="update", pk={"id": 1},
                     before={"id": 1, "n": "a"}, after={"id": 1, "n": "b"}),
                _raw("0/30", op="delete", pk={"id": 1}, before={"id": 1, "n": "b"}),
            ]
        )
        c = _make(client)
        ctx = make_context()
        plan = await c.plan(make_config(), "stream_changes", {"start_lsn": "0/0"})

        records = [rec async for rec in c.execute(ctx, make_config(), plan)]

        assert [r["op"] for r in records] == ["insert", "update", "delete"]
        assert [r["source_position"] for r in records] == ["0/10", "0/20", "0/30"]
        assert client.started_with == {
            "slot_name": "cf_slot",
            "publication": "cf_pub",
            "start_lsn": "0/0",
        }
        assert client.confirmed == ["0/10", "0/20", "0/30"]
        assert client.closed is True

    async def test_filters_to_declared_streams(self) -> None:
        client = FakeReplicationClient(
            queue=[
                _raw("0/10", stream="public.orders"),
                _raw("0/20", stream="public.users"),
                _raw("0/30", stream="public.orders"),
            ]
        )
        c = _make(client)
        ctx = make_context()
        cfg = make_config(streams=["public.orders"])
        plan = await c.plan(cfg, "stream_changes", {"start_lsn": "0/0"})

        records = [rec async for rec in c.execute(ctx, cfg, plan)]

        assert [r["stream"] for r in records] == ["public.orders", "public.orders"]
        # Only records that were emitted got confirmed.
        assert client.confirmed == ["0/10", "0/30"]

    async def test_checkpoint_persisted_per_event(self) -> None:
        client = FakeReplicationClient(
            queue=[_raw("0/10"), _raw("0/20")]
        )
        c = _make(client)
        ctx = make_context()
        cfg = make_config()
        plan = await c.plan(cfg, "stream_changes", {"start_lsn": "0/0"})

        _ = [rec async for rec in c.execute(ctx, cfg, plan)]

        assert ctx.checkpoint is not None
        latest = await ctx.checkpoint.load(
            plan_id=plan.plan_id, partition_key=plan.partitions[0].key
        )
        assert latest is not None
        assert latest.token == "0/20"
        # The projected sequence is monotonic and matches _lsn_to_sequence.
        assert latest.sequence == (0 << 32) | 0x20

    async def test_resumes_from_persisted_checkpoint(self) -> None:
        client = FakeReplicationClient(queue=[_raw("0/40")])
        c = _make(client)
        ctx = make_context()
        cfg = make_config()
        plan = await c.plan(cfg, "stream_changes", {})  # no start_lsn hint

        # Pre-seed a checkpoint at LSN 0/30.
        assert ctx.checkpoint is not None
        await ctx.checkpoint.persist(
            Checkpoint(
                plan_id=plan.plan_id,
                partition_key=plan.partitions[0].key,
                token="0/30",
                records_emitted=1,
                created_at=datetime.now(UTC),
                sequence=0x30,
            )
        )

        _ = [rec async for rec in c.execute(ctx, cfg, plan)]

        assert client.started_with is not None
        assert client.started_with["start_lsn"] == "0/30"

    async def test_uses_none_start_lsn_when_no_checkpoint(self) -> None:
        client = FakeReplicationClient(queue=[])
        c = _make(client)
        ctx = make_context()
        cfg = make_config()
        plan = await c.plan(cfg, "stream_changes", {})

        _ = [rec async for rec in c.execute(ctx, cfg, plan)]

        assert client.started_with is not None
        assert client.started_with["start_lsn"] is None


# ---------------------------------------------------------------------------
# Error taxonomy
# ---------------------------------------------------------------------------


class TestExecuteErrors:
    async def test_poison_pk_is_terminal(self) -> None:
        client = FakeReplicationClient(
            queue=[_raw("0/50", pk={"id": POISON_PK_VALUE})]
        )
        c = _make(client)
        ctx = make_context()
        cfg = make_config()
        plan = await c.plan(cfg, "stream_changes", {"start_lsn": "0/0"})

        with pytest.raises(TerminalError, match="poison"):
            async for _ in c.execute(ctx, cfg, plan):
                pass

        # The client MUST have been closed even though we raised.
        assert client.closed is True

    async def test_missing_secret_resolver_is_auth_error(self) -> None:
        c = _make(FakeReplicationClient())
        cfg = make_config()
        # A RunContext with no secret resolver.
        ctx = RunContext(
            run_id="r", tenant="t", trace_id="t", idempotency_key="i",
            deadline=datetime.now(UTC) + timedelta(minutes=1),
        )
        plan = await c.plan(cfg, "stream_changes", {"start_lsn": "0/0"})
        with pytest.raises(AuthError):
            async for _ in c.execute(ctx, cfg, plan):
                pass

    async def test_execute_rejects_unknown_capability(self) -> None:
        c = _make(FakeReplicationClient())
        # Hand-craft a plan whose capability is bogus. plan() would reject
        # this, so we build the ExecutionPlan directly.
        from cf_core import PlanPartition
        bad_plan = ExecutionPlan(
            plan_id="x",
            capability="not_a_thing",
            partitions=(PlanPartition(key="slot/cf_slot", bounds={}),),
        )
        with pytest.raises(ConfigError):
            async for _ in c.execute(make_context(), make_config(), bad_plan):
                pass


# ---------------------------------------------------------------------------
# Entry-point discovery — mirrors the salesforce-orders assertion.
# ---------------------------------------------------------------------------


class TestWal2JsonDecode:
    """The wal2json (``format-version=2``) → RawChange projection.

    These exercise the pure decode function the real psycopg client
    feeds each ``pg_logical_slot_peek_changes`` row through, so the
    mapping is covered without a live Postgres.
    """

    def test_insert_maps_columns_to_after_and_pk(self) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        raw = _decode_wal2json(
            "0/16B3728",
            {
                "action": "I",
                "schema": "demo",
                "table": "orders",
                "columns": [
                    {"name": "id", "type": "integer", "value": 7},
                    {"name": "total", "type": "numeric", "value": 9.99},
                ],
                "pk": [{"name": "id", "type": "integer"}],
            },
        )
        assert raw is not None
        assert raw.op == "insert"
        assert raw.stream == "demo.orders"
        assert raw.lsn == "0/16B3728"
        assert raw.after == {"id": 7, "total": 9.99}
        assert raw.before is None
        assert raw.primary_key == {"id": 7}

    def test_update_carries_before_from_identity(self) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        raw = _decode_wal2json(
            "0/20",
            {
                "action": "U",
                "schema": "demo",
                "table": "orders",
                "columns": [{"name": "id", "value": 7}, {"name": "total", "value": 5}],
                "identity": [{"name": "id", "value": 7}, {"name": "total", "value": 1}],
                "pk": [{"name": "id"}],
            },
        )
        assert raw is not None
        assert raw.op == "update"
        assert raw.after == {"id": 7, "total": 5}
        assert raw.before == {"id": 7, "total": 1}
        assert raw.primary_key == {"id": 7}

    def test_delete_uses_identity_for_before_and_pk(self) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        raw = _decode_wal2json(
            "0/30",
            {
                "action": "D",
                "schema": "demo",
                "table": "orders",
                "identity": [{"name": "id", "value": 7}],
                "pk": [{"name": "id"}],
            },
        )
        assert raw is not None
        assert raw.op == "delete"
        assert raw.after is None
        assert raw.before == {"id": 7}
        assert raw.primary_key == {"id": 7}

    @pytest.mark.parametrize("action", ["B", "C", "T", "M"])
    def test_non_row_messages_are_skipped(self, action: str) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        assert _decode_wal2json("0/40", {"action": action}) is None

    def test_timestamp_is_parsed_when_present(self) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        raw = _decode_wal2json(
            "0/50",
            {
                "action": "I",
                "schema": "demo",
                "table": "orders",
                "columns": [{"name": "id", "value": 1}],
                "pk": [{"name": "id"}],
                "timestamp": "2026-07-13 09:00:00.123456+00",
            },
        )
        assert raw is not None
        assert raw.occurred_at.year == 2026
        assert raw.occurred_at.tzinfo is not None

    def test_bad_timestamp_falls_back_to_now(self) -> None:
        from cf_connector_postgres_cdc.connector import _decode_wal2json

        raw = _decode_wal2json(
            "0/60",
            {
                "action": "I",
                "schema": "demo",
                "table": "orders",
                "columns": [{"name": "id", "value": 1}],
                "pk": [{"name": "id"}],
                "timestamp": "not-a-timestamp",
            },
        )
        assert raw is not None
        assert raw.occurred_at.tzinfo is not None


class TestEntryPoint:
    def test_entry_point_registered(self) -> None:
        import importlib.metadata as im

        eps = {
            ep.name: ep
            for ep in im.entry_points(group="connector_framework.plugins")
        }
        assert "postgres-cdc" in eps, (
            "postgres-cdc entry point missing; is the wheel installed editable?"
        )
        cls = eps["postgres-cdc"].load()
        assert cls is PostgresCDCConnector
