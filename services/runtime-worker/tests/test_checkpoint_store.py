"""Tests for the SQL-backed checkpoint store (Slice 2.5).

Skipped when the ``[sql]`` extra isn't installed \u2014 matches the
``control-plane-api`` pattern from Phase 1.5. Everything runs against
an in-memory SQLite database so nothing is written to disk.

Coverage:

- ``normalize_url`` maps bare schemes to async drivers and rejects
  unknown ones (same rules as the control-plane DB layer).
- ``SQLCheckpointHandle.load`` returns ``None`` for empty partitions
  and the latest sequence otherwise.
- ``SQLCheckpointHandle.persist`` rejects sequence regression / equal
  sequence with ``ValueError`` (same shape as the in-memory fake).
- Partition and plan isolation \u2014 checkpoints for different partitions
  don't interfere.
- The ``CheckpointHandle`` Protocol is satisfied structurally.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime

import pytest

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None,
    reason="runtime-worker[sql] extra not installed",
)

# Deferred imports so pytest collection doesn't crash without the extra.
from cf_core import Checkpoint  # noqa: E402
from cf_sdk import CheckpointHandle  # noqa: E402
from runtime_worker.checkpoints import (  # noqa: E402
    Base,
    SQLCheckpointHandle,
    build_engine,
    build_sessionmaker,
    normalize_url,
)

# ---------------------------------------------------------------------------
# normalize_url
# ---------------------------------------------------------------------------


def test_normalize_url_maps_sqlite_to_aiosqlite() -> None:
    assert normalize_url("sqlite:///./x.db") == "sqlite+aiosqlite:///./x.db"


def test_normalize_url_maps_postgres_to_asyncpg() -> None:
    assert (
        normalize_url("postgresql://u:p@h/db")
        == "postgresql+asyncpg://u:p@h/db"
    )


def test_normalize_url_passes_through_async_urls() -> None:
    async_url = "sqlite+aiosqlite:///./x.db"
    assert normalize_url(async_url) == async_url


def test_normalize_url_rejects_unknown_scheme() -> None:
    with pytest.raises(ValueError):
        normalize_url("mysql://u:p@h/db")


def test_normalize_url_rejects_missing_scheme() -> None:
    with pytest.raises(ValueError):
        normalize_url("/no/scheme")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def handle() -> SQLCheckpointHandle:
    """A ``SQLCheckpointHandle`` bound to a fresh in-memory SQLite DB."""
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = build_sessionmaker(engine)
    return SQLCheckpointHandle(
        sessionmaker=sessionmaker,
        tenant="acme",
        connector="echo",
        capability="run",
    )


def _cp(sequence: int, *, plan_id: str = "p", partition: str = "part-0") -> Checkpoint:
    return Checkpoint(
        plan_id=plan_id,
        partition_key=partition,
        token=f"tok-{sequence}",
        records_emitted=sequence,
        created_at=datetime.now(UTC),
        sequence=sequence,
    )


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


async def test_sql_handle_satisfies_checkpoint_handle_protocol(
    handle: SQLCheckpointHandle,
) -> None:
    assert isinstance(handle, CheckpointHandle)


# ---------------------------------------------------------------------------
# load / persist happy path
# ---------------------------------------------------------------------------


async def test_load_returns_none_for_empty_partition(
    handle: SQLCheckpointHandle,
) -> None:
    result = await handle.load(plan_id="p", partition_key="part-0")
    assert result is None


async def test_persist_then_load_returns_latest(
    handle: SQLCheckpointHandle,
) -> None:
    await handle.persist(_cp(1))
    await handle.persist(_cp(2))
    await handle.persist(_cp(5))
    latest = await handle.load(plan_id="p", partition_key="part-0")
    assert latest is not None
    assert latest.sequence == 5
    assert latest.token == "tok-5"
    # created_at round-trips as tz-aware.
    assert latest.created_at.tzinfo is not None


# ---------------------------------------------------------------------------
# Sequence monotonicity
# ---------------------------------------------------------------------------


async def test_persist_rejects_equal_sequence(handle: SQLCheckpointHandle) -> None:
    await handle.persist(_cp(3))
    with pytest.raises(ValueError):
        await handle.persist(_cp(3))


async def test_persist_rejects_regressed_sequence(handle: SQLCheckpointHandle) -> None:
    await handle.persist(_cp(5))
    with pytest.raises(ValueError):
        await handle.persist(_cp(3))


# ---------------------------------------------------------------------------
# Partition + plan isolation
# ---------------------------------------------------------------------------


async def test_partitions_are_independent(handle: SQLCheckpointHandle) -> None:
    await handle.persist(_cp(1, partition="a"))
    await handle.persist(_cp(1, partition="b"))
    a = await handle.load(plan_id="p", partition_key="a")
    b = await handle.load(plan_id="p", partition_key="b")
    assert a is not None and b is not None
    assert a.partition_key == "a"
    assert b.partition_key == "b"
    # Same sequence values coexist across partitions.
    assert a.sequence == b.sequence == 1


async def test_plans_are_independent(handle: SQLCheckpointHandle) -> None:
    await handle.persist(_cp(1, plan_id="plan-1"))
    await handle.persist(_cp(1, plan_id="plan-2"))
    assert (await handle.load(plan_id="plan-1", partition_key="part-0")) is not None
    assert (await handle.load(plan_id="plan-2", partition_key="part-0")) is not None
    # And loading a bogus plan returns None.
    assert (await handle.load(plan_id="plan-3", partition_key="part-0")) is None
