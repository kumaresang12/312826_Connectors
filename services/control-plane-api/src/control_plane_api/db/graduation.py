"""SQLAlchemy-backed graduation store and ring roster (Phase 15).

These are the durable counterparts of the Phase 14 in-memory stores
in :mod:`control_plane_api.graduation` and
:mod:`control_plane_api.rings`. They satisfy the same Protocols so
the routers and wheel gate see no difference between the two
backends -- the choice is made once, in :func:`create_app`.

Contract parity
---------------

The behaviour must match :class:`InMemoryGraduationStore` /
:class:`InMemoryRingRoster` exactly, including:

- ``propose`` refusing an id that already exists.
- ``apply_decision`` raising :class:`InvalidTransitionError` for
  unknown ids or already-terminal records.
- ``latest_approved`` returning the highest-wave APPROVED record,
  tie-broken by ``decided_at`` (most-recent wins).
- ``assign`` on the roster being idempotent-upsert (the natural key
  is the PK, so re-assigning simply overwrites the ring).

Both stores use short-lived sessions via
:func:`control_plane_api.db.session.session_scope`, matching the
FastAPI request lifecycle used by :class:`SQLAlchemyRepository`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from cf_core import Wave
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from control_plane_api.db import models as m
from control_plane_api.db.session import session_scope
from control_plane_api.graduation import (
    GraduationError,
    GraduationRecord,
    GraduationState,
    InvalidTransitionError,
)
from control_plane_api.rings import Ring, RingAssignment

# Wave rank keeps `latest_approved` deterministic across backends.
_WAVE_RANK: dict[Wave, int] = {
    Wave.FOUNDATION: 0,
    Wave.W1: 1,
    Wave.W2: 2,
    Wave.W3: 3,
}


# ---------------------------------------------------------------------------
# Row <-> record converters
# ---------------------------------------------------------------------------


def _utc(dt: datetime) -> datetime:
    """Re-attach UTC to a datetime that lost its tz round-tripping through SQLite."""

    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _graduation_to_record(row: m.GraduationRow) -> GraduationRecord:
    return GraduationRecord(
        id=row.id,
        package=row.package,
        capability=row.capability,
        version=row.version,
        target_wave=Wave(row.target_wave),
        state=GraduationState(row.state),
        scorecard_hash=row.scorecard_hash,
        reviewer=row.reviewer,
        blast_radius_review_uri=row.blast_radius_review_uri,
        ring=row.ring,
        reasons=tuple(row.reasons or ()),
        proposed_at=_utc(row.proposed_at),
        decided_at=_utc(row.decided_at) if row.decided_at is not None else None,
    )


def _ring_to_record(row: m.RingAssignmentRow) -> RingAssignment:
    return RingAssignment(
        tenant_id=row.tenant_id,
        package=row.package,
        capability=row.capability,
        wave=Wave(row.wave),
        ring=Ring(row.ring),
    )


# ---------------------------------------------------------------------------
# Graduation store
# ---------------------------------------------------------------------------


class SQLAlchemyGraduationStore:
    """Persistent ``GraduationStore`` backed by SQLAlchemy async.

    Every call opens its own short-lived session; there is no
    process-wide unit of work that could span requests.
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def propose(self, record: GraduationRecord) -> GraduationRecord:
        async with session_scope(self._sm) as s:
            row = m.GraduationRow(
                id=record.id,
                package=record.package,
                capability=record.capability,
                version=record.version,
                target_wave=record.target_wave.value,
                state=record.state.value,
                scorecard_hash=record.scorecard_hash,
                reviewer=record.reviewer,
                blast_radius_review_uri=record.blast_radius_review_uri,
                ring=record.ring,
                reasons=list(record.reasons),
                proposed_at=record.proposed_at,
                decided_at=record.decided_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                raise GraduationError(
                    f"graduation {record.id!r} already exists"
                ) from e
            return _graduation_to_record(row)

    async def apply_decision(
        self,
        graduation_id: str,
        *,
        state: GraduationState,
        reviewer: str,
        reasons: tuple[str, ...] = (),
    ) -> GraduationRecord:
        if state is GraduationState.PROPOSED:
            raise InvalidTransitionError(
                "apply_decision requires a terminal state (APPROVED, REJECTED, or ROLLED_BACK)"
            )
        async with session_scope(self._sm) as s:
            row = await s.get(m.GraduationRow, graduation_id)
            if row is None:
                raise InvalidTransitionError(
                    f"graduation {graduation_id!r} not found"
                )
            # ROLLED_BACK is the single reversible transition: APPROVED
            # -> ROLLED_BACK. Every other terminal state is final.
            if state is GraduationState.ROLLED_BACK:
                if row.state != GraduationState.APPROVED.value:
                    raise InvalidTransitionError(
                        f"only APPROVED graduations can be rolled back; "
                        f"{graduation_id!r} is {row.state}"
                    )
            elif row.state in (
                GraduationState.APPROVED.value,
                GraduationState.REJECTED.value,
                GraduationState.ROLLED_BACK.value,
            ):
                raise InvalidTransitionError(
                    f"graduation {graduation_id!r} already {row.state}"
                )
            row.state = state.value
            row.reviewer = reviewer
            row.reasons = list(reasons)
            row.decided_at = datetime.now(UTC)
            await s.flush()
            return _graduation_to_record(row)

    async def get(self, graduation_id: str) -> GraduationRecord | None:
        async with self._sm() as s:
            row = await s.get(m.GraduationRow, graduation_id)
            return _graduation_to_record(row) if row else None

    async def latest_approved(
        self, package: str, capability: str
    ) -> GraduationRecord | None:
        """Return the highest-wave APPROVED record for `(package, capability)`.

        The ordering is done in Python because SQLite has no natural
        way to order a `StrEnum` by rank. The candidate set is small
        (bounded by number of waves = 4 * number of versions ever
        promoted) and the covering index at the DB layer already
        narrows the scan to the APPROVED slice.
        """
        async with self._sm() as s:
            stmt = select(m.GraduationRow).where(
                and_(
                    m.GraduationRow.package == package,
                    m.GraduationRow.capability == capability,
                    m.GraduationRow.state == GraduationState.APPROVED.value,
                )
            )
            rows = (await s.execute(stmt)).scalars().all()
        if not rows:
            return None
        # Sort by (wave rank, decided_at). Ties -> most recent wins.
        rows_list = sorted(
            rows,
            key=lambda r: (
                _WAVE_RANK[Wave(r.target_wave)],
                _utc(r.decided_at) if r.decided_at else _utc(r.proposed_at),
            ),
        )
        return _graduation_to_record(rows_list[-1])

    async def list_for(
        self, package: str, capability: str | None = None
    ) -> list[GraduationRecord]:
        async with self._sm() as s:
            stmt = select(m.GraduationRow).where(m.GraduationRow.package == package)
            if capability is not None:
                stmt = stmt.where(m.GraduationRow.capability == capability)
            stmt = stmt.order_by(m.GraduationRow.proposed_at)
            rows = (await s.execute(stmt)).scalars().all()
        return [_graduation_to_record(r) for r in rows]


# ---------------------------------------------------------------------------
# Ring roster
# ---------------------------------------------------------------------------


class SQLAlchemyRingRoster:
    """Persistent ``RingRoster`` backed by SQLAlchemy async.

    ``assign`` is idempotent by design: the natural key
    ``(tenant_id, package, capability, wave)`` is the primary key, so
    re-assigning a tenant simply updates its ring in place.
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def assign(self, assignment: RingAssignment) -> RingAssignment:
        async with session_scope(self._sm) as s:
            key = (
                assignment.tenant_id,
                assignment.package,
                assignment.capability,
                assignment.wave.value,
            )
            existing = await s.get(m.RingAssignmentRow, key)
            now = datetime.now(UTC)
            if existing is None:
                row = m.RingAssignmentRow(
                    tenant_id=assignment.tenant_id,
                    package=assignment.package,
                    capability=assignment.capability,
                    wave=assignment.wave.value,
                    ring=assignment.ring.value,
                    assigned_at=now,
                )
                s.add(row)
            else:
                existing.ring = assignment.ring.value
                existing.assigned_at = now
                row = existing
            await s.flush()
            return _ring_to_record(row)

    async def ring_for(
        self,
        *,
        tenant_id: str,
        package: str,
        capability: str,
        wave: Wave,
    ) -> Ring | None:
        async with self._sm() as s:
            row = await s.get(
                m.RingAssignmentRow,
                (tenant_id, package, capability, wave.value),
            )
            return Ring(row.ring) if row else None

    async def list_for(
        self, package: str, capability: str
    ) -> list[RingAssignment]:
        async with self._sm() as s:
            stmt = (
                select(m.RingAssignmentRow)
                .where(
                    and_(
                        m.RingAssignmentRow.package == package,
                        m.RingAssignmentRow.capability == capability,
                    )
                )
                .order_by(m.RingAssignmentRow.wave, m.RingAssignmentRow.tenant_id)
            )
            rows = (await s.execute(stmt)).scalars().all()
        return [_ring_to_record(r) for r in rows]


__all__ = (
    "SQLAlchemyGraduationStore",
    "SQLAlchemyRingRoster",
)