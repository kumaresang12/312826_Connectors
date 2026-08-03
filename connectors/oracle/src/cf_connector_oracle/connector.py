"""OracleConnector — 9-method canonical contract impl (Database lane).

Design notes
------------

* An **Oracle Database** connector over SQL — the landscape's Oracle row (499
  instances, "DB verify → ops", privileged-access-controlled). Like the MS SQL
  connector, this W2 posture is deliberately **read-only / verify**: SELECT
  queries and catalog enumeration only; write/ops graduate to W3.
* **Guardrail**: :func:`ensure_read_only` rejects anything that isn't a single
  ``SELECT`` / ``WITH`` statement — DML/DDL/PLSQL/multi-statement batches all
  raise ``ConfigError`` in ``plan`` before any I/O.
* All DB I/O flows through the injectable :class:`SqlBackend` Protocol so unit
  tests inject a fake and never open a socket or need a driver. The
  ``_OracledbBackend`` fallback (lazy ``oracledb`` import, run on a worker
  thread) is used only when the runtime hasn't wired an alternative —
  ``oracledb`` is an optional extra.
* **Auth** is an Oracle schema login: ``username`` in config + a Vault-held
  ``password``; the target is addressed by ``host`` / ``port`` / ``service_name``.
* ``query`` is BATCH (paginates via the backend's OFFSET/FETCH wrapper, Oracle
  12c+); ``list_tables`` enumerates ``all_tables``.
* Backend failures map onto the SDK error taxonomy (ADR-0003) in
  :func:`classify_db_error` (ORA-01017 → auth, ORA-00942 → not-found, …).
* ``POISON_MARKER`` in an emitted row trips ``TerminalError``.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    PlanPartition,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    NotFoundError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""Rows that contain this marker key trip TerminalError in ``execute``."""

DEFAULT_PORT = 1521
DEFAULT_PAGE_SIZE = 500
MAX_PAGE_SIZE = 10000
DEFAULT_TIMEOUT_SECONDS = 30.0
_MIN_PORT = 1
_MAX_PORT = 65535
# Whole-word tokens that must never appear in a read-only query.
_FORBIDDEN_SQL = frozenset(
    {
        "INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "DROP", "ALTER",
        "CREATE", "TRUNCATE", "GRANT", "REVOKE", "BEGIN", "DECLARE", "CALL",
        "COMMIT", "ROLLBACK",
    }
)
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# ---------------------------------------------------------------------------
# Value objects + injectable SQL backend
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SqlConnection:
    """Connection parameters the backend needs to reach the database."""

    host: str
    port: int
    service_name: str
    username: str
    password: str
    timeout_seconds: float


@runtime_checkable
class SqlBackend(Protocol):
    """Async SQL backend Protocol so tests can inject a fake."""

    async def fetch(
        self,
        connection: SqlConnection,
        sql: str,
        *,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]: ...

    async def list_tables(
        self, connection: SqlConnection, schema: str | None
    ) -> list[dict[str, Any]]: ...


class _OracledbBackend:
    """Fallback ``SqlBackend`` on ``oracledb`` (run on a worker thread)."""

    async def fetch(
        self,
        connection: SqlConnection,
        sql: str,
        *,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._fetch_blocking, connection, sql, limit, offset)

    async def list_tables(
        self, connection: SqlConnection, schema: str | None
    ) -> list[dict[str, Any]]:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._list_tables_blocking, connection, schema)

    @staticmethod
    def _connect(connection: SqlConnection) -> Any:
        try:
            import oracledb  # noqa: PLC0415
        except ModuleNotFoundError as exc:  # pragma: no cover - env-dependent
            raise TerminalError(
                "the oracle connector's default backend needs 'oracledb' "
                "(install the 'oracle' extra) or an injected SqlBackend"
            ) from exc
        dsn = oracledb.makedsn(
            connection.host, connection.port, service_name=connection.service_name
        )
        try:
            return oracledb.connect(
                user=connection.username, password=connection.password, dsn=dsn
            )
        except Exception as exc:
            raise classify_db_error(exc) from exc

    @classmethod
    def _fetch_blocking(
        cls, connection: SqlConnection, sql: str, limit: int, offset: int
    ) -> list[dict[str, Any]]:
        # Oracle 12c+ row-limiting clause; a stable wrapper keeps the caller's
        # query intact while making it pageable.
        wrapped = (
            f"SELECT * FROM ({sql}) "
            f"OFFSET {int(offset)} ROWS FETCH NEXT {int(limit)} ROWS ONLY"
        )
        conn = cls._connect(connection)
        try:
            cur = conn.cursor()
            cur.execute(wrapped)
            columns = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(columns, row, strict=False)) for row in cur.fetchall()]
        except Exception as exc:
            raise classify_db_error(exc) from exc
        finally:
            conn.close()

    @classmethod
    def _list_tables_blocking(
        cls, connection: SqlConnection, schema: str | None
    ) -> list[dict[str, Any]]:
        sql = (
            'SELECT owner AS "schema", table_name AS "table", '
            "'TABLE' AS \"type\" FROM all_tables"
        )
        if schema:
            sql += f" WHERE owner = '{schema.upper()}'"
        conn = cls._connect(connection)
        try:
            cur = conn.cursor()
            cur.execute(sql)
            columns = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(columns, row, strict=False)) for row in cur.fetchall()]
        except Exception as exc:
            raise classify_db_error(exc) from exc
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class OracleConnector(ConnectorPlugin):
    """Oracle Database connector (read-only query + list_tables, schema login)."""

    def __init__(self, *, backend: SqlBackend | None = None) -> None:
        self._backend = backend
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="oracle",
            version="0.1.0",
            display_name="Oracle Database",
            description=(
                "Oracle Database connector (read-only / verify posture). query "
                "runs a paginated SELECT; list_tables enumerates all_tables. "
                "Only SELECT/WITH statements are allowed — DML/DDL/PLSQL are "
                "refused (W2 verify; ops graduate to W3). Auth is an Oracle "
                "schema login with a Vault-held password."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="host",
                        type="string",
                        required=True,
                        description="Oracle listener hostname.",
                    ),
                    ConfigField(
                        name="port",
                        type="integer",
                        required=False,
                        default=DEFAULT_PORT,
                        description="Oracle listener port (default 1521).",
                    ),
                    ConfigField(
                        name="service_name",
                        type="string",
                        required=True,
                        description="Oracle service name (or PDB).",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="Oracle schema login (least-privilege, read-only).",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Rows requested per page (1..10000).",
                    ),
                    ConfigField(
                        name="timeout_seconds",
                        type="number",
                        required=False,
                        default=DEFAULT_TIMEOUT_SECONDS,
                        description="Connection timeout.",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="Oracle schema password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="query",
                    display_name="Query (SELECT)",
                    description=(
                        "Run a read-only SELECT/WITH query, paging via "
                        "OFFSET/FETCH. DML/DDL/PLSQL are refused."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_tables",
                    display_name="List tables",
                    description="Enumerate tables from all_tables.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset(),
                ),
            ),
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        host = config.values.get("host")
        if not isinstance(host, str) or not host:
            raise ConfigError("host is required")
        port = config.values.get("port", DEFAULT_PORT)
        try:
            p = int(port)
        except (TypeError, ValueError) as exc:
            raise ConfigError("port must be an integer") from exc
        if not (_MIN_PORT <= p <= _MAX_PORT):
            raise ConfigError(f"port must be between {_MIN_PORT} and {_MAX_PORT}")
        service_name = config.values.get("service_name")
        if not isinstance(service_name, str) or not service_name:
            raise ConfigError("service_name is required")
        username = config.values.get("username")
        if not isinstance(username, str) or not username:
            raise ConfigError("username is required")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "password" not in config.secret_refs:
            raise ConfigError("password secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "service_name": str(config.values.get("service_name", "")),
            "objects": [
                {
                    "name": "Table",
                    "capabilities": ["query", "list_tables"],
                    "id_field": None,
                    "cursor_field": None,
                }
            ],
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        if capability == "query":
            sql = input.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                raise ConfigError("query requires a non-empty 'sql'")
            ensure_read_only(sql)
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id=f"oracle-query-{abs(hash(sql)) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(PlanPartition(key="query", bounds={}),),
                batch_size=page_size,
                hints={
                    "sql": sql.strip(),
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )
        if capability == "list_tables":
            schema = input.get("schema")
            return ExecutionPlan(
                plan_id="oracle-list-tables",
                capability=capability,
                partitions=(PlanPartition(key="tables", bounds={}),),
                hints={
                    "schema": schema if isinstance(schema, str) and schema else None,
                    "max_events": input.get("max_events"),
                },
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        connection = await self._connection(context, config)
        backend = self._backend_impl()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "query":
            page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
            cap = _cap(plan.hints.get("max_events"))
            sql = str(plan.hints["sql"])
            offset = 0
            emitted = 0
            while True:
                try:
                    rows = await backend.fetch(
                        connection, sql, limit=page_size, offset=offset
                    )
                except Exception as exc:
                    raise _classified(exc) from exc
                if not rows:
                    return
                for row in rows:
                    record = dict(row)
                    _guard_poison(record)
                    yield record
                    emitted += 1
                    if cap is not None and emitted >= cap:
                        return
                if len(rows) < page_size:
                    return
                offset += len(rows)
            return

        if plan.capability == "list_tables":
            cap = _cap(plan.hints.get("max_events"))
            try:
                rows = await backend.list_tables(connection, plan.hints.get("schema"))
            except Exception as exc:
                raise _classified(exc) from exc
            for emitted, row in enumerate(rows):
                record = dict(row)
                _guard_poison(record)
                yield record
                if cap is not None and emitted + 1 >= cap:
                    return
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"oracle-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "query"
        )
        if context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan_id, partition_key=partition_key
            )
            if latest is not None:
                return latest
        return Checkpoint(
            plan_id=plan_id,
            partition_key=partition_key,
            token="",
            records_emitted=0,
            created_at=datetime.now(UTC),
            sequence=0,
        )

    # ---------------- 7. health ----------------

    async def health(self, config: ConnectionConfig) -> HealthReport:
        try:
            await self.validate(config)
        except Exception as exc:
            return HealthReport(status=HealthStatus.UNHEALTHY, message=str(exc))
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade / 9. teardown ----------------
    # Both use the ConnectorPlugin defaults.

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _backend_impl(self) -> SqlBackend:
        if self._backend is not None:
            return self._backend
        self._backend = _OracledbBackend()
        return self._backend

    async def _connection(
        self, context: RunContext, config: ConnectionConfig
    ) -> SqlConnection:
        ref = config.secret_refs.get("password")
        if ref is None:
            raise AuthError("password secret ref is required")
        if context.secrets is None:
            raise AuthError("password secret_ref supplied but no resolver injected")
        password = await context.secrets.resolve(ref)
        if not isinstance(password, str) or not password:
            raise AuthError("resolved password was empty")
        return SqlConnection(
            host=str(config.values["host"]),
            port=int(config.values.get("port", DEFAULT_PORT)),
            service_name=str(config.values["service_name"]),
            username=str(config.values["username"]),
            password=password,
            timeout_seconds=float(
                config.values.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
            ),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def ensure_read_only(sql: str) -> None:
    """Reject anything that isn't a single read-only SELECT/WITH statement.

    Strips comments, forbids multi-statement batches (a stray ``;`` other than a
    single trailing one), requires the statement to start with SELECT or WITH,
    and rejects any forbidden whole-word token (DML/DDL/PLSQL).
    """
    stripped = _COMMENT_RE.sub(" ", sql).strip()
    if not stripped:
        raise ConfigError("query 'sql' is empty after removing comments")
    body = stripped[:-1] if stripped.endswith(";") else stripped
    if ";" in body:
        raise ConfigError("query 'sql' must be a single statement (no ';' batches)")
    first = body.lstrip("(").split(None, 1)[0].upper() if body.split() else ""
    if first not in {"SELECT", "WITH"}:
        raise ConfigError("query 'sql' must start with SELECT or WITH (read-only)")
    tokens = {w.upper() for w in _WORD_RE.findall(body)}
    forbidden = tokens & _FORBIDDEN_SQL
    if forbidden:
        raise ConfigError(
            f"query 'sql' contains forbidden keyword(s): {sorted(forbidden)}"
        )


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def _classified(exc: Exception) -> Exception:
    """Pass an already-taxonomy error through; classify anything else.

    The default ``_OracledbBackend`` classifies internally, so its errors arrive
    already typed. An injected/naive backend may raise a raw driver exception —
    map it here so the runtime still sees the right taxonomy.
    """
    if isinstance(
        exc, (AuthError, NotFoundError, TransientTargetError, TerminalError, ConfigError)
    ):
        return exc
    return classify_db_error(exc)


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError("poison row encountered")


def classify_db_error(exc: Exception) -> Exception:
    """Map an Oracle / DB-API / socket exception to the SDK error taxonomy.

    Oracle surfaces ``ORA-`` codes in the message; those are matched textually so
    this helper (and the tests) do not require ``oracledb`` to be importable.
    ORA-01017 → ``AuthError``, ORA-00942 → ``NotFoundError``, ORA-01031 /
    permission → ``TerminalError``, TNS/timeout/connect → ``TransientTargetError``.
    """
    name = type(exc).__name__
    msg = str(exc).lower()
    if "ora-01017" in msg or "invalid username" in msg or "authentication" in msg:
        return AuthError(f"oracle auth failed: {exc}")
    if "ora-00942" in msg or "does not exist" in msg or "not found" in msg:
        return NotFoundError(f"oracle object not found: {exc}")
    if (
        isinstance(exc, PermissionError)
        or "ora-01031" in msg
        or "insufficient privileges" in msg
        or "permission" in msg
    ):
        return TerminalError(f"oracle permission denied: {exc}")
    if (
        name in {"OperationalError", "InterfaceError", "DatabaseError"}
        or isinstance(exc, (ConnectionError, TimeoutError, OSError))
        or "ora-12170" in msg
        or "tns" in msg
        or "timeout" in msg
        or "connection" in msg
    ):
        return TransientTargetError(f"oracle connection issue: {exc}")
    return TerminalError(f"oracle error: {exc}")


__all__ = [
    "POISON_MARKER",
    "OracleConnector",
    "SqlBackend",
    "SqlConnection",
    "classify_db_error",
    "ensure_read_only",
]
