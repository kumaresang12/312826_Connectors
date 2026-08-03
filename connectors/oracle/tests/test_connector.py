"""Unit tests for OracleConnector.

Every test injects a fake ``SqlBackend`` so the connector never opens a socket
or needs a driver. ``TestContract`` exercises the 9-method contract; the
read-only guardrail, schema-login auth, OFFSET/FETCH pagination, list_tables,
the ORA-code error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_oracle import (
    POISON_MARKER,
    OracleConnector,
    SqlConnection,
    classify_db_error,
    ensure_read_only,
)
from cf_core import (
    Capability,
    CapabilityMode,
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
    NotFoundError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

_SECRET_REF = "vault://kv/data/tenants/acme/oracle#password"


class FakeSqlBackend:
    """Deterministic fake: slices a fixed row set to emulate OFFSET/FETCH."""

    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        tables: list[dict[str, Any]] | None = None,
        fetch_error: Exception | None = None,
    ) -> None:
        self._rows = list(rows or [])
        self._tables = list(tables or [])
        self._fetch_error = fetch_error
        self.fetch_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []

    async def fetch(
        self,
        connection: SqlConnection,
        sql: str,
        *,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        self.fetch_calls.append({"sql": sql, "limit": limit, "offset": offset})
        if self._fetch_error is not None:
            raise self._fetch_error
        return [dict(r) for r in self._rows[offset : offset + limit]]

    async def list_tables(
        self, connection: SqlConnection, schema: str | None
    ) -> list[dict[str, Any]]:
        self.list_calls.append({"schema": schema})
        return [dict(t) for t in self._tables]


def _refs() -> dict[str, SecretRef]:
    return {"password": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "host": "ora.example.com",
        "service_name": "ORCLPDB1",
        "username": "cf_ro",
    }
    for key in ("host", "port", "service_name", "username", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="oracle",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, with_resolver: bool = True) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_SECRET_REF, "s3cr3t")
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle(),
    )


async def _drain(
    conn: OracleConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(OracleConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await OracleConnector().spec()
        assert pkg.name == "oracle"
        assert {c.name for c in pkg.capabilities} == {"query", "list_tables"}

    async def test_spec_query_paginates(self) -> None:
        pkg = await OracleConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "query")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await OracleConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_service_name(self) -> None:
        with pytest.raises(ConfigError, match="service_name"):
            await OracleConnector().validate(make_config(service_name=""))

    async def test_validate_rejects_bad_port(self) -> None:
        with pytest.raises(ConfigError, match="port"):
            await OracleConnector().validate(make_config(port=0))

    async def test_validate_accepts_good_config(self) -> None:
        await OracleConnector().validate(make_config(port=1521, page_size=100))

    async def test_discover_objects(self) -> None:
        cat = await OracleConnector().discover(make_config())
        assert cat["objects"][0]["capabilities"] == ["query", "list_tables"]

    async def test_plan_query_requires_sql(self) -> None:
        with pytest.raises(ConfigError, match="sql"):
            await OracleConnector().plan(make_config(), "query", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await OracleConnector().plan(make_config(), "drop_user", {})

    async def test_health(self) -> None:
        assert (await OracleConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await OracleConnector().health(make_config(service_name=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Read-only guardrail
# ---------------------------------------------------------------------------


class TestReadOnlyGuardrail:
    @pytest.mark.parametrize(
        "sql",
        [
            "INSERT INTO t VALUES (1)",
            "UPDATE t SET a=1",
            "DELETE FROM t",
            "DROP TABLE t",
            "TRUNCATE TABLE t",
            "BEGIN proc(); END;",
            "DECLARE x NUMBER; BEGIN NULL; END;",
            "SELECT * FROM t; DROP TABLE t",
            "MERGE INTO t USING s ON (t.id=s.id)",
        ],
    )
    async def test_rejects_non_read_only(self, sql: str) -> None:
        with pytest.raises(ConfigError):
            await OracleConnector().plan(make_config(), "query", {"sql": sql})

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT id, name FROM customers",
            "select * from orders where total > 100",
            "WITH t AS (SELECT 1 AS x FROM dual) SELECT * FROM t",
            "  SELECT 1 FROM dual  ;  ",
        ],
    )
    async def test_accepts_read_only(self, sql: str) -> None:
        ensure_read_only(sql)
        plan = await OracleConnector().plan(make_config(), "query", {"sql": sql})
        assert plan.capability == "query"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_missing_resolver_raises_auth(self) -> None:
        conn = OracleConnector(backend=FakeSqlBackend(rows=[{"id": 1}]))
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_query_paginates_via_offset(self) -> None:
        backend = FakeSqlBackend(rows=[{"id": i} for i in range(5)])
        conn = OracleConnector(backend=backend)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "query", {"sql": "SELECT id FROM t"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == [0, 1, 2, 3, 4]
        assert [c["offset"] for c in backend.fetch_calls] == [0, 2, 4]

    async def test_query_max_events_caps(self) -> None:
        backend = FakeSqlBackend(rows=[{"id": i} for i in range(100)])
        conn = OracleConnector(backend=backend)
        cfg = make_config(page_size=10)
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual", "max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_list_tables(self) -> None:
        backend = FakeSqlBackend(
            tables=[
                {"schema": "APP", "table": "CUSTOMERS", "type": "TABLE"},
                {"schema": "APP", "table": "ORDERS", "type": "TABLE"},
            ]
        )
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_tables", {"schema": "APP"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["table"] for r in rows] == ["CUSTOMERS", "ORDERS"]
        assert backend.list_calls[0]["schema"] == "APP"


# ---------------------------------------------------------------------------
# Error taxonomy + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    async def test_ora_01017_maps_auth(self) -> None:
        backend = FakeSqlBackend(
            fetch_error=RuntimeError("ORA-01017: invalid username/password")
        )
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_ora_00942_maps_not_found(self) -> None:
        backend = FakeSqlBackend(
            fetch_error=RuntimeError("ORA-00942: table or view does not exist")
        )
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_ora_01031_maps_terminal(self) -> None:
        backend = FakeSqlBackend(
            fetch_error=RuntimeError("ORA-01031: insufficient privileges")
        )
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_tns_maps_transient(self) -> None:
        backend = FakeSqlBackend(
            fetch_error=RuntimeError("ORA-12170: TNS:Connect timeout occurred")
        )
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)

    def test_classify_defaults_terminal(self) -> None:
        assert isinstance(classify_db_error(ValueError("weird")), TerminalError)

    async def test_poison_trips_terminal(self) -> None:
        backend = FakeSqlBackend(rows=[{"id": 1, POISON_MARKER: True}])
        conn = OracleConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "query", {"sql": "SELECT 1 FROM dual"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)
