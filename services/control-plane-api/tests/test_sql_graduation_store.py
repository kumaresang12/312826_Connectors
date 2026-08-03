"""Unit tests for the SQLAlchemy-backed graduation store + ring roster.

These tests exercise the store Protocols directly, without the HTTP
layer, to make sure the Postgres backend has the same behaviour as the
in-memory reference used by `test_phase14_exit_criteria.py`.

Skipped when the `[sql]` extra isn't installed.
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


@pytest_asyncio.fixture
async def sm() -> AsyncIterator[Any]:
    from alembic import command
    from alembic.config import Config
    from control_plane_api.db.session import build_engine, build_sessionmaker

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"cp-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
        cfg = Config(str(alembic_ini))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        engine = build_engine(url)
        sessionmaker = build_sessionmaker(engine)
        try:
            yield sessionmaker
        finally:
            await engine.dispose()


# ---------------------------------------------------------------------------
# GraduationStore
# ---------------------------------------------------------------------------


async def test_sql_graduation_store_matches_inmemory_semantics(sm: Any) -> None:
    """Every observable behaviour of `InMemoryGraduationStore` must hold here.

    Covers: propose -> get, apply_decision refuses re-terminal moves,
    latest_approved picks the highest wave (tie-broken by decided_at),
    list_for filters by capability.
    """
    from cf_core import Wave
    from control_plane_api.db.graduation import SQLAlchemyGraduationStore
    from control_plane_api.graduation import (
        GraduationRecord,
        GraduationState,
        InvalidTransitionError,
    )

    store = SQLAlchemyGraduationStore(sm)

    # Propose W1 + W2 for the same (package, capability).
    r1 = GraduationRecord(
        package="acme-crm",
        capability="list_accounts",
        version="1.1.0",
        target_wave=Wave.W1,
        scorecard_hash="a" * 64,
    )
    r2 = GraduationRecord(
        package="acme-crm",
        capability="list_accounts",
        version="1.2.0",
        target_wave=Wave.W2,
        scorecard_hash="b" * 64,
    )
    await store.propose(r1)
    await store.propose(r2)

    # Apply W1, apply W2.
    await store.apply_decision(
        r1.id, state=GraduationState.APPROVED, reviewer="rel"
    )
    await store.apply_decision(
        r2.id, state=GraduationState.APPROVED, reviewer="rel"
    )

    latest = await store.latest_approved("acme-crm", "list_accounts")
    assert latest is not None
    assert latest.target_wave is Wave.W2  # W2 outranks W1.

    # A second apply on r1 is refused.
    with pytest.raises(InvalidTransitionError):
        await store.apply_decision(
            r1.id, state=GraduationState.REJECTED, reviewer="rel"
        )

    # list_for narrows on capability.
    all_for_pkg = await store.list_for("acme-crm")
    only_list_accounts = await store.list_for("acme-crm", "list_accounts")
    assert len(all_for_pkg) == 2
    assert len(only_list_accounts) == 2

    # An unrelated capability isn't included.
    r3 = GraduationRecord(
        package="acme-crm",
        capability="list_contacts",
        version="1.0.0",
        target_wave=Wave.W1,
        scorecard_hash="c" * 64,
    )
    await store.propose(r3)
    only_list_contacts = await store.list_for("acme-crm", "list_contacts")
    assert len(only_list_contacts) == 1


async def test_sql_graduation_store_rejects_re_propose(sm: Any) -> None:
    from cf_core import Wave
    from control_plane_api.db.graduation import SQLAlchemyGraduationStore
    from control_plane_api.graduation import GraduationError, GraduationRecord

    store = SQLAlchemyGraduationStore(sm)
    r = GraduationRecord(
        package="acme-crm",
        capability="list_accounts",
        version="1.1.0",
        target_wave=Wave.W1,
        scorecard_hash="d" * 64,
    )
    await store.propose(r)
    with pytest.raises(GraduationError):
        await store.propose(r)  # same id, should fail


async def test_sql_graduation_store_latest_approved_none_when_no_approvals(
    sm: Any,
) -> None:
    """A PROPOSED-only record is invisible to `latest_approved`."""
    from cf_core import Wave
    from control_plane_api.db.graduation import SQLAlchemyGraduationStore
    from control_plane_api.graduation import GraduationRecord

    store = SQLAlchemyGraduationStore(sm)
    r = GraduationRecord(
        package="acme-crm",
        capability="list_accounts",
        version="1.1.0",
        target_wave=Wave.W1,
        scorecard_hash="e" * 64,
    )
    await store.propose(r)
    # No apply_decision yet.
    latest = await store.latest_approved("acme-crm", "list_accounts")
    assert latest is None


# ---------------------------------------------------------------------------
# RingRoster
# ---------------------------------------------------------------------------


async def test_sql_ring_roster_assign_then_lookup(sm: Any) -> None:
    from cf_core import Wave
    from control_plane_api.db.graduation import SQLAlchemyRingRoster
    from control_plane_api.db.repository import SQLAlchemyRepository
    from control_plane_api.records import TenantRecord
    from control_plane_api.rings import Ring, RingAssignment

    # FK -> tenants; create one.
    repo = SQLAlchemyRepository(sm)
    await repo.create_tenant(TenantRecord(id="acme", display_name="ACME"))

    roster = SQLAlchemyRingRoster(sm)
    await roster.assign(
        RingAssignment(
            tenant_id="acme",
            package="acme-crm",
            capability="list_accounts",
            wave=Wave.W2,
            ring=Ring.CANARY,
        )
    )
    ring = await roster.ring_for(
        tenant_id="acme",
        package="acme-crm",
        capability="list_accounts",
        wave=Wave.W2,
    )
    assert ring is Ring.CANARY

    # Reassignment is idempotent (upsert on natural key).
    await roster.assign(
        RingAssignment(
            tenant_id="acme",
            package="acme-crm",
            capability="list_accounts",
            wave=Wave.W2,
            ring=Ring.BROAD,
        )
    )
    ring2 = await roster.ring_for(
        tenant_id="acme",
        package="acme-crm",
        capability="list_accounts",
        wave=Wave.W2,
    )
    assert ring2 is Ring.BROAD

    # Missing key -> None.
    missing = await roster.ring_for(
        tenant_id="acme",
        package="acme-crm",
        capability="list_accounts",
        wave=Wave.W3,
    )
    assert missing is None


async def test_sql_ring_roster_list_orders_by_wave_then_tenant(sm: Any) -> None:
    from cf_core import Wave
    from control_plane_api.db.graduation import SQLAlchemyRingRoster
    from control_plane_api.db.repository import SQLAlchemyRepository
    from control_plane_api.records import TenantRecord
    from control_plane_api.rings import Ring, RingAssignment

    repo = SQLAlchemyRepository(sm)
    for tid in ("gamma", "alpha", "beta"):
        await repo.create_tenant(TenantRecord(id=tid, display_name=tid.title()))

    roster = SQLAlchemyRingRoster(sm)
    for tid, wave in (
        ("gamma", Wave.W2),
        ("alpha", Wave.W2),
        ("beta", Wave.W1),
    ):
        await roster.assign(
            RingAssignment(
                tenant_id=tid,
                package="acme-crm",
                capability="list_accounts",
                wave=wave,
                ring=Ring.CANARY,
            )
        )
    listing = await roster.list_for(
        package="acme-crm", capability="list_accounts"
    )
    # Ordered by (wave, tenant_id): W1 first, then alpha < gamma at W2.
    assert [(a.wave.value, a.tenant_id) for a in listing] == [
        ("w1", "beta"),
        ("w2", "alpha"),
        ("w2", "gamma"),
    ]
