"""PostgresCDCConnector — 9-method canonical contract impl + SupportsCDC.

Design notes
------------

* All I/O flows through the injectable ``ReplicationClient`` Protocol. The
  connector never instantiates a real ``psycopg`` connection except in
  ``_PsycopgReplicationClient``, which is only used when the runtime hasn't
  wired an alternative and the ``[postgres]`` extra is installed. Unit tests
  build a ``FakeReplicationClient`` and never touch a live database.
* The CDC trait is implemented via the standard ``ChangeEvent`` / ``SupportsCDC``
  seam so downstream consumers (schema-registry-proxy, northbound-events) see
  the same shape they get from every other CDC connector.
* Checkpoint tokens are LSN strings (e.g. ``"0/16B3728"``). The runtime
  persists them via the injected ``CheckpointHandle``; on retry the connector
  resumes from the last confirmed LSN — at-least-once semantics.
* A change event whose primary key value equals ``POISON_PK_VALUE`` is turned
  into ``TerminalError`` so the runtime routes it to the DLQ. This mirrors
  ``salesforce-orders`` and lets the e2e replay harness exercise this plugin
  without a real database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable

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
    ChangeEvent,
    ChangeOp,
    ConfigError,
    ConnectorPlugin,
    RunContext,
    SupportsCDC,
    TerminalError,
    TransientTargetError,
)


POISON_PK_VALUE = "__cf_poison__"
"""Primary key sentinel that trips TerminalError in ``execute``.

Used by the Phase 6 e2e/replay harness to drive a controlled poison change
through the runtime -> DLQ -> ``dlq-replay`` loop without needing a live
Postgres. Any change whose primary key contains this value in ANY field is
treated as poison.
"""


# ---------------------------------------------------------------------------
# Injectable replication transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RawChange:
    """One raw logical-replication change, before ChangeEvent projection.

    This is deliberately the smallest shape the plugin needs — a real
    ``psycopg.replication`` implementation projects pgoutput messages into
    this, and tests build them directly.
    """

    lsn: str
    stream: str  # ``"{schema}.{table}"``
    op: ChangeOp
    primary_key: dict[str, Any]
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@runtime_checkable
class ReplicationClient(Protocol):
    """Async client Protocol for a logical-replication cursor.

    Real implementations wrap ``psycopg.Connection.replication_cursor`` or
    equivalent; the fake implementation used in unit tests just yields from
    an in-memory list.
    """

    async def start(
        self,
        *,
        slot_name: str,
        publication: str,
        start_lsn: str | None,
    ) -> None: ...

    async def read_changes(
        self, *, max_events: int
    ) -> "list[RawChange]": ...

    async def confirm(self, *, lsn: str) -> None: ...

    async def close(self) -> None: ...


class _PsycopgReplicationClient:
    """Real ``ReplicationClient`` on top of ``psycopg[binary]`` + wal2json.

    Used when the runtime doesn't inject a client and the ``[postgres]``
    extra is installed. psycopg is imported lazily so this module stays
    importable in a ``psycopg``-free environment (every unit test).

    Rather than driving the streaming-replication protocol (COPY BOTH +
    standby status feedback), we consume the slot through the SQL
    function ``pg_logical_slot_get_changes``:

    * ``read_changes`` calls ``pg_logical_slot_get_changes``, which
      returns the next batch of decoded changes AND advances the slot's
      ``confirmed_flush_lsn`` to a valid transaction boundary as it
      reads. That is what makes resume correct: the *next* run (even
      after a worker restart) starts from the boundary this run reached,
      re-emitting nothing. The slot is the durable cursor, independent
      of the runtime checkpoint store.
    * ``confirm`` is a best-effort ``pg_replication_slot_advance`` — the
      slot has usually already advanced during the read, so this is
      belt-and-suspenders and tolerates the "not a boundary" /
      "already ahead" errors Postgres raises for intra-transaction LSNs.

    Trade-off: because the read consumes, a crash *after* reading a
    batch but *before* the runtime persists it drops that batch
    (at-most-once for the in-flight batch). For a reference/demo
    connector that is an accepted simplification; a production CDC
    connector would drive the streaming protocol and send standby
    feedback only after downstream commit.

    The slot MUST have been created with the ``wal2json`` output plugin
    (``SELECT pg_create_logical_replication_slot('slot','wal2json')``).
    """

    def __init__(self, *, dsn: str, add_tables: str | None = None) -> None:
        self._dsn = dsn
        # Comma-joined ``schema.table`` filter passed to wal2json's
        # ``add-tables`` option; ``None`` streams every table the slot sees.
        self._add_tables = add_tables
        self._slot: str | None = None
        self._conn: Any = None

    async def start(
        self,
        *,
        slot_name: str,
        publication: str,
        start_lsn: str | None,
    ) -> None:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - image always has it
            raise TransientTargetError(
                "psycopg is not installed (install the [postgres] extra)"
            ) from exc

        self._slot = slot_name
        try:
            self._conn = await psycopg.AsyncConnection.connect(
                self._dsn, autocommit=True
            )
        except Exception as exc:  # pragma: no cover - network/dev only
            raise TransientTargetError(
                f"cannot connect to postgres for CDC: {exc}"
            ) from exc

        # Honour an explicit ``start_lsn`` by fast-forwarding the slot.
        #
        # With ``pg_logical_slot_get_changes`` the *slot* is the durable
        # cursor: each read consumes up to a transaction boundary and moves
        # ``confirmed_flush_lsn`` forward. The runtime also persists a
        # checkpoint (the last emitted record's ``source_position``) and
        # replays it here on the next run. That checkpoint is, by
        # construction, an intra-batch LSN that sits *behind* the boundary
        # the slot already reached, so asking Postgres to advance the slot
        # *to* it is a backward move and raises
        # ``ObjectNotInPrerequisiteState`` ("minimum is <boundary>"). That
        # is benign — the slot already encodes correct resume position —
        # so we treat "slot already ahead" as a no-op. We only forward the
        # slot when the checkpoint is genuinely ahead of it.
        if start_lsn:
            async with self._conn.cursor() as cur:
                try:
                    await cur.execute(
                        "SELECT pg_replication_slot_advance(%s, %s::pg_lsn)",
                        (slot_name, start_lsn),
                    )
                except psycopg.errors.ObjectNotInPrerequisiteState:
                    # Slot is already at/ahead of the requested LSN. The
                    # next read resumes from the slot's own position.
                    pass

    async def read_changes(self, *, max_events: int) -> list[RawChange]:
        if self._conn is None or self._slot is None:  # pragma: no cover
            raise TransientTargetError("read_changes called before start()")

        import json as _json

        sql = (
            "SELECT lsn::text, data FROM pg_logical_slot_get_changes("
            "%s, NULL, %s, 'format-version', '2', "
            "'include-pk', 'true', 'include-timestamp', 'true'"
        )
        params: list[Any] = [self._slot, max_events]
        if self._add_tables:
            sql += ", 'add-tables', %s"
            params.append(self._add_tables)
        sql += ")"

        try:
            async with self._conn.cursor() as cur:
                await cur.execute(sql, params)
                rows = await cur.fetchall()
        except Exception as exc:  # pragma: no cover - dev only
            raise TransientTargetError(f"peek_changes failed: {exc}") from exc

        out: list[RawChange] = []
        for lsn, data in rows:
            payload = _json.loads(data) if isinstance(data, str) else data
            raw = _decode_wal2json(str(lsn), payload)
            if raw is not None:
                out.append(raw)
        return out

    async def confirm(self, *, lsn: str) -> None:
        if self._conn is None or self._slot is None:  # pragma: no cover
            return
        # ``pg_replication_slot_advance`` only accepts transaction-boundary
        # LSNs and never moves backwards. Row-level LSNs *inside* a
        # multi-row transaction are therefore not valid advance targets —
        # Postgres raises ``ObjectNotInPrerequisiteState`` ("cannot advance
        # ... minimum is X"). That is benign for at-least-once semantics:
        # the slot stays at the last confirmed boundary and the txn's
        # trailing/commit LSN (or the next run's peek) carries it forward.
        # So we treat that specific case as a no-op and only surface real
        # transport failures.
        try:
            import psycopg

            async with self._conn.cursor() as cur:
                await cur.execute(
                    "SELECT pg_replication_slot_advance(%s, %s::pg_lsn)",
                    (self._slot, lsn),
                )
        except psycopg.errors.ObjectNotInPrerequisiteState:
            return
        except Exception as exc:  # pragma: no cover - dev only
            raise TransientTargetError(f"slot advance failed: {exc}") from exc

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


_ClientFactory = Any  # Callable[[ConnectionConfig, str], ReplicationClient]


class PostgresCDCConnector(ConnectorPlugin, SupportsCDC):
    """Postgres logical-replication CDC connector."""

    def __init__(
        self,
        *,
        client: ReplicationClient | None = None,
        client_factory: _ClientFactory | None = None,
    ) -> None:
        # ``client`` is used as-is when injected. ``client_factory`` is a
        # callable ``(config, password) -> ReplicationClient`` — tests use it
        # to build a fake per-run without touching module state. The runtime
        # instantiates the plugin via the zero-arg constructor, so both are
        # ``None`` in production and ``_default_factory`` wires the psycopg
        # fallback on demand.
        self._client = client
        self._client_factory = client_factory

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="postgres-cdc",
            version="0.1.0",
            display_name="Postgres CDC",
            description=(
                "Reference Postgres logical-replication CDC connector. "
                "Streams row-level INSERT/UPDATE/DELETE from a pgoutput "
                "publication and checkpoints by LSN."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="host",
                        type="string",
                        required=True,
                        description="Postgres host, e.g. 'db.internal'.",
                    ),
                    ConfigField(
                        name="port",
                        type="integer",
                        required=False,
                        default=5432,
                        description="Postgres port; defaults to 5432.",
                    ),
                    ConfigField(
                        name="database",
                        type="string",
                        required=True,
                        description="Logical database name.",
                    ),
                    ConfigField(
                        name="user",
                        type="string",
                        required=True,
                        description="Replication user (must have REPLICATION role).",
                    ),
                    ConfigField(
                        name="slot_name",
                        type="string",
                        required=True,
                        description="Existing logical replication slot (pgoutput).",
                    ),
                    ConfigField(
                        name="publication",
                        type="string",
                        required=True,
                        description="Existing publication scoping the streams.",
                    ),
                    ConfigField(
                        name="streams",
                        type="array",
                        required=False,
                        default=[],
                        description=(
                            "Whitelist of ``schema.table`` names; empty means "
                            "'every table in the publication'."
                        ),
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description=(
                            "Replication password. Minted per-run by the "
                            "Phase 10 auth broker via Vault's dynamic "
                            "database engine; the connector never sees a "
                            "static password."
                        ),
                        auth_profile="vault_dynamic",
                    ),
                                    )
                                ),
            capabilities=(
                Capability(
                    name="stream_changes",
                    display_name="Stream row-level changes",
                    description=(
                        "Consume logical-replication events from the slot, "
                        "emitting one ChangeEvent per row-level change."
                    ),
                    mode=CapabilityMode.STREAM,
                    traits=frozenset({CapabilityTrait.CDC}),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        v = config.values
        for required in ("host", "database", "user", "slot_name", "publication"):
            val = v.get(required)
            if not isinstance(val, str) or not val:
                raise ConfigError(f"missing or empty config field {required!r}")
        port = v.get("port", 5432)
        if not isinstance(port, int) or port <= 0 or port > 65535:
            raise ConfigError("port must be an integer in (0, 65535]")
        streams = v.get("streams", [])
        if not isinstance(streams, list) or not all(
            isinstance(s, str) and "." in s for s in streams
        ):
            raise ConfigError("streams must be a list of 'schema.table' strings")
        if "password" not in config.secret_refs:
            raise ConfigError("missing secret ref 'password'")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        # A real implementation would query pg_publication_tables. We publish
        # a static shape here so ``discover`` is fast, deterministic, and
        # side-effect free — enough to teach the control plane the streams
        # this connection will emit.
        streams = list(config.values.get("streams", []))
        return {
            "slot_name": config.values["slot_name"],
            "publication": config.values["publication"],
            "streams": streams,
            "cursor_field": "lsn",
            "cursor_kind": "postgres-lsn",
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        if capability != "stream_changes":
            raise ConfigError(f"unknown capability {capability!r}")

        start_lsn = input.get("start_lsn")
        if start_lsn is not None and not _looks_like_lsn(start_lsn):
            raise ConfigError(f"start_lsn {start_lsn!r} does not look like a Postgres LSN")

        max_events = input.get("max_events", 1000)
        if not isinstance(max_events, int) or max_events <= 0:
            raise ConfigError("max_events must be a positive integer")

        slot = str(config.values["slot_name"])
        partition_key = f"slot/{slot}"
        return ExecutionPlan(
            plan_id=f"pgcdc-{slot}",
            capability=capability,
            partitions=(
                PlanPartition(
                    key=partition_key,
                    bounds={"start_lsn": start_lsn, "max_events": max_events},
                ),
            ),
            batch_size=max_events,
            hints={"start_lsn": start_lsn},
        )

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        if plan.capability != "stream_changes":
            raise ConfigError(f"unknown capability {plan.capability!r}")

        password = await self._resolve_password(context, config)
        client = self._resolve_client(config, password)

        slot = str(config.values["slot_name"])
        publication = str(config.values["publication"])
        streams_filter = set(config.values.get("streams", []) or [])
        partition = plan.partitions[0]
        max_events = int(partition.bounds.get("max_events", 1000))

        start_lsn = await self._effective_start_lsn(
            context, plan, partition, config
        )

        await client.start(
            slot_name=slot, publication=publication, start_lsn=start_lsn
        )
        try:
            changes = await client.read_changes(max_events=max_events)
            for raw in changes:
                if streams_filter and raw.stream not in streams_filter:
                    continue
                _guard_poison(raw)
                event = ChangeEvent(
                    stream=raw.stream,
                    op=raw.op,
                    primary_key=dict(raw.primary_key),
                    source_position=raw.lsn,
                    occurred_at=raw.occurred_at,
                    before=dict(raw.before) if raw.before is not None else None,
                    after=dict(raw.after) if raw.after is not None else None,
                )
                yield SupportsCDC.emit(event)
                # Confirm progress after each event so a mid-plan crash
                # replays at most one event.
                await client.confirm(lsn=raw.lsn)
                await self._persist_checkpoint(
                    context, plan, partition, raw.lsn
                )
        finally:
            await client.close()

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        # Cheap: return whatever the runtime handle already has for this
        # partition; if there's none, return an empty starting cursor.
        plan_id = context.attributes.get("plan_id", f"pgcdc-{context.run_id}")
        partition_key = context.attributes.get("partition_key", "slot/unknown")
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
        # We could open a probe connection here; keeping it validate-only
        # so health is fast and does NOT consume a replication slot handle.
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade ----------------
    # 9. teardown
    # (both use the ConnectorPlugin defaults.)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _resolve_password(
        self, context: RunContext, config: ConnectionConfig
    ) -> str:
        ref = config.secret_refs.get("password")
        if ref is None:
            raise AuthError("no password secret_ref supplied")
        if context.secrets is None:
            raise AuthError("runtime did not inject a secret resolver")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError("resolved password was empty")
        return value

    def _resolve_client(
        self, config: ConnectionConfig, password: str
    ) -> ReplicationClient:
        if self._client is not None:
            return self._client
        if self._client_factory is not None:
            client = self._client_factory(config, password)
            self._client = client
            return client
        # Fallback: the psycopg-backed client. Requires the [postgres]
        # extra AND a reachable Postgres with a wal2json slot; unit tests
        # inject a fake and never reach this branch.
        dsn = _build_dsn(config, password)
        streams = config.values.get("streams") or []
        add_tables = ",".join(streams) if streams else None
        client = _PsycopgReplicationClient(dsn=dsn, add_tables=add_tables)
        self._client = client
        return client

    async def _effective_start_lsn(
        self,
        context: RunContext,
        plan: ExecutionPlan,
        partition: PlanPartition,
        config: ConnectionConfig,
    ) -> str | None:
        # Priority order:
        # 1. explicit ``start_lsn`` bound in the plan (caller override)
        # 2. persisted checkpoint token (runtime handle)
        # 3. None -> the replication client picks server-side default
        explicit = partition.bounds.get("start_lsn")
        if isinstance(explicit, str) and explicit:
            return explicit
        if context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan.plan_id, partition_key=partition.key
            )
            if latest is not None and latest.token:
                return latest.token
        return None

    async def _persist_checkpoint(
        self,
        context: RunContext,
        plan: ExecutionPlan,
        partition: PlanPartition,
        lsn: str,
    ) -> None:
        if context.checkpoint is None:
            return
        ck = Checkpoint(
            plan_id=plan.plan_id,
            partition_key=partition.key,
            token=lsn,
            records_emitted=1,
            created_at=datetime.now(UTC),
            sequence=_lsn_to_sequence(lsn),
        )
        await context.checkpoint.persist(ck)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _looks_like_lsn(value: object) -> bool:
    """Cheap syntactic check for the Postgres LSN string form ``X/Y``."""
    if not isinstance(value, str) or "/" not in value:
        return False
    left, _, right = value.partition("/")
    try:
        int(left, 16)
        int(right, 16)
    except ValueError:
        return False
    return True


def _lsn_to_sequence(lsn: str) -> int:
    """Project an LSN string to a monotonically increasing int.

    The runtime uses ``Checkpoint.sequence`` to reject out-of-order writes;
    for Postgres the natural monotonic sequence is the LSN itself, packed
    as ``(hi << 32) | lo``.
    """
    if not _looks_like_lsn(lsn):
        return 0
    left, _, right = lsn.partition("/")
    return (int(left, 16) << 32) | int(right, 16)


def _build_dsn(config: ConnectionConfig, password: str) -> str:
    v = config.values
    host = v["host"]
    port = v.get("port", 5432)
    database = v["database"]
    user = v["user"]
    # A plain (non-replication) connection: we consume the slot via the
    # ``pg_logical_slot_*`` SQL functions, not the streaming protocol.
    # The password is embedded here only for this in-process client and
    # never leaves the worker.
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"


def _parse_ts(value: object) -> datetime:
    """Parse a wal2json timestamp best-effort; fall back to ``now(UTC)``.

    wal2json emits Postgres' ``timestamptz`` text form, e.g.
    ``"2026-07-13 09:00:00.123456+00"``. ``fromisoformat`` wants a ``T``
    separator and a ``±HH:MM`` offset, so we normalise both before
    parsing and default to now on anything unexpected.
    """
    if not isinstance(value, str) or not value:
        return datetime.now(UTC)
    text = value.replace(" ", "T", 1)
    # Normalise a bare ``+00`` / ``-05`` offset to ``+00:00`` / ``-05:00``.
    if len(text) >= 3 and text[-3] in "+-":
        text = f"{text}:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime.now(UTC)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _decode_wal2json(lsn: str, payload: dict[str, Any]) -> RawChange | None:
    """Project one wal2json ``format-version=2`` message into a RawChange.

    Returns ``None`` for anything that is not a row-level change so the
    caller can skip it: transaction envelopes (``action`` ``B``/``C``),
    truncates (``T``) and generic logical messages (``M``).

    Column lists are turned into ``{name: value}`` dicts; ``after`` comes
    from ``columns`` (present on INSERT/UPDATE) and ``before`` from
    ``identity`` (present on UPDATE/DELETE when the table has a suitable
    ``REPLICA IDENTITY``). The primary key uses wal2json's ``pk`` name
    list, resolving values from whichever image is available.
    """
    op_map = {"I": "insert", "U": "update", "D": "delete"}
    op = op_map.get(payload.get("action", ""))
    if op is None:
        return None

    stream = f"{payload.get('schema', '')}.{payload.get('table', '')}"

    def _cols_to_dict(cols: object) -> dict[str, Any]:
        if not isinstance(cols, list):
            return {}
        return {c["name"]: c.get("value") for c in cols if "name" in c}

    after = _cols_to_dict(payload.get("columns")) if op in ("insert", "update") else None
    before = _cols_to_dict(payload.get("identity")) if op in ("update", "delete") else None

    pk_cols = payload.get("pk")
    pk_names = (
        [c["name"] for c in pk_cols if "name" in c]
        if isinstance(pk_cols, list)
        else []
    )
    source = after if after else (before or {})
    if pk_names:
        primary_key = {name: source.get(name) for name in pk_names}
    else:
        primary_key = dict(source)

    return RawChange(
        lsn=lsn,
        stream=stream,
        op=op,  # type: ignore[arg-type]
        primary_key=primary_key,
        before=before,
        after=after,
        occurred_at=_parse_ts(payload.get("timestamp")),
    )


def _guard_poison(raw: RawChange) -> None:
    for value in raw.primary_key.values():
        if value == POISON_PK_VALUE:
            raise TerminalError(
                f"poison change on stream {raw.stream!r} at lsn {raw.lsn}"
            )


__all__ = [
    "POISON_PK_VALUE",
    "PostgresCDCConnector",
    "RawChange",
    "ReplicationClient",
]

# Silence unused-import for the ``Literal`` re-export sentinel above.
_ = Literal
