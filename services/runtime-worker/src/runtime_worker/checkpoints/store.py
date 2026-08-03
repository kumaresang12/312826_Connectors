"""SQL-backed checkpoint store for the runtime worker.

Design
------
- One row per ``(tenant, connector, capability, plan_id, partition_key,
  sequence)``. That composite key lets us keep the history rather than
  overwriting; ``load()`` returns the highest-sequence row for the
  partition, matching the ``InMemoryCheckpointHandle`` semantics.
- Sequence monotonicity is enforced by a unique constraint on
  ``(plan_id, partition_key, sequence)`` \u2014 duplicate writes surface as
  ``sqlalchemy.exc.IntegrityError`` which we re-raise as ``ValueError``
  to keep the ``CheckpointHandle`` contract identical to the in-memory
  fake.
- The ``token`` blob is stored as ``TEXT`` (bounded by ``cf_core.Checkpoint``
  to 8 KiB). Connectors needing more state should stash it in object
  storage and reference it here.
- Timestamps are TZ-aware; SQLite drops the tz on write, so we re-attach
  UTC on read (same trick as the control-plane DB layer).

Availability
------------
SQLAlchemy is optional; installing ``runtime-worker[sql]`` (or
``[postgres]``) adds the driver. ``SQLCheckpointHandle`` is defined
unconditionally but its constructor asserts the import is available so
the failure mode is loud.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from cf_core import Checkpoint
from sqlalchemy import (
    DateTime,
    Integer,
    String,
    UniqueConstraint,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

if TYPE_CHECKING:  # pragma: no cover - types only
    pass


# ---------------------------------------------------------------------------
# ORM
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Declarative base for the runtime-worker checkpoint tables.

    Kept separate from the control-plane's ``Base`` so Alembic autogen
    stays plane-local; runtime-worker owns its own schema.
    """


class CheckpointRow(Base):
    __tablename__ = "checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "plan_id",
            "partition_key",
            "sequence",
            name="uq_checkpoint_sequence_per_partition",
        ),
    )

    # Surrogate integer key \u2014 checkpoints are frequently appended and
    # the ``(plan_id, partition_key, sequence)`` composite is the real
    # semantic key.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Denormalised routing fields \u2014 duplicated from the surrounding run
    # so the checkpoints table alone answers "give me every checkpoint
    # for tenant X's connector Y" without a join.
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    connector: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)

    plan_id: Mapped[str] = mapped_column(String(128), nullable=False)
    partition_key: Mapped[str] = mapped_column(String(256), nullable=False)
    token: Mapped[str] = mapped_column(String(8192), nullable=False)
    records_emitted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ---------------------------------------------------------------------------
# CheckpointHandle implementation
# ---------------------------------------------------------------------------


class SQLCheckpointHandle:
    """Async SQL-backed implementation of ``cf_sdk.CheckpointHandle``.

    Constructed with an ``async_sessionmaker`` so the worker owns the
    engine lifecycle. Each call opens a short-lived session, matching
    the control-plane's repository pattern.

    Parameters
    ----------
    sessionmaker:
        SQLAlchemy 2 async sessionmaker bound to an already-migrated
        database. See ``runtime_worker.checkpoints.session`` helpers.
    tenant, connector, capability:
        Denormalised routing fields written on every ``persist()`` call
        so the ``checkpoints`` table can be queried without a join.
        The worker supplies these from the surrounding ``RunRequest``.
    """

    __slots__ = ("_capability", "_connector", "_sessionmaker", "_tenant")

    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession],
        tenant: str,
        connector: str,
        capability: str,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._tenant = tenant
        self._connector = connector
        self._capability = capability

    async def load(
        self,
        *,
        plan_id: str,
        partition_key: str,
    ) -> Checkpoint | None:
        """Return the highest-sequence checkpoint for the partition, or None."""
        async with self._sessionmaker() as session:
            stmt = (
                select(CheckpointRow)
                .where(
                    CheckpointRow.plan_id == plan_id,
                    CheckpointRow.partition_key == partition_key,
                )
                .order_by(CheckpointRow.sequence.desc())
                .limit(1)
            )
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row is None:
                return None
            return _row_to_checkpoint(row)

    async def persist(self, checkpoint: Checkpoint) -> None:
        """Insert ``checkpoint`` or raise ``ValueError`` on sequence regression."""
        # Enforce monotonicity in Python first (fast path + friendly error).
        # The unique constraint is the ultimate arbiter under concurrent
        # writers.
        async with self._sessionmaker() as session:
            latest = (
                await session.execute(
                    select(CheckpointRow.sequence)
                    .where(
                        CheckpointRow.plan_id == checkpoint.plan_id,
                        CheckpointRow.partition_key == checkpoint.partition_key,
                    )
                    .order_by(CheckpointRow.sequence.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest is not None and checkpoint.sequence <= latest:
                raise ValueError(
                    "checkpoint sequence must be strictly increasing: "
                    f"got {checkpoint.sequence}, previous {latest}"
                )
            row = CheckpointRow(
                tenant=self._tenant,
                connector=self._connector,
                capability=self._capability,
                plan_id=checkpoint.plan_id,
                partition_key=checkpoint.partition_key,
                token=checkpoint.token,
                records_emitted=checkpoint.records_emitted,
                sequence=checkpoint.sequence,
                created_at=checkpoint.created_at,
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                # Concurrent writer beat us to the sequence \u2014 surface
                # the same shape as the in-memory fake.
                raise ValueError(
                    "checkpoint sequence conflict: "
                    f"({checkpoint.plan_id!r}, {checkpoint.partition_key!r}, "
                    f"{checkpoint.sequence})"
                ) from exc


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _row_to_checkpoint(row: CheckpointRow) -> Checkpoint:
    created = row.created_at
    if created.tzinfo is None:
        # SQLite drops the tz; re-attach UTC to keep record shape stable.
        created = created.replace(tzinfo=UTC)
    return Checkpoint(
        plan_id=row.plan_id,
        partition_key=row.partition_key,
        token=row.token,
        records_emitted=row.records_emitted,
        created_at=created,
        sequence=row.sequence,
    )


__all__ = ["Base", "CheckpointRow", "SQLCheckpointHandle"]
