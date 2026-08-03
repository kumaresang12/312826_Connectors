"""SQL-backed :class:`cf_approvals.ApprovalStore`.

Behavioural parity with ``InMemoryApprovalStore`` is the contract:

- ``create`` is idempotent on ``request_id`` (identical body is a no-op;
  a differing body raises :class:`ApprovalAlreadyDecidedError`).
- ``record_decision`` is atomic: the pending->decided transition takes a
  row lock (``SELECT ... FOR UPDATE`` on Postgres) so two racing
  grant/deny calls resolve to exactly one winner; the loser raises
  :class:`ApprovalAlreadyDecidedError`.
- ``mark_channel_failed`` is idempotent and never clobbers a decided row.
- ``list`` returns newest-first; ``sweep_expired`` times out stale
  pending requests and returns the decisions it recorded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cf_approvals.db.models import ApprovalDecisionRow, ApprovalRequestRow
from cf_approvals.db.session import (
    build_engine,
    build_sessionmaker,
    session_scope,
)
from cf_approvals.errors import (
    ApprovalAlreadyDecidedError,
    ApprovalNotFoundError,
)
from cf_approvals.models import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)


def _utc(value: datetime) -> datetime:
    """Re-attach UTC to a naive timestamp (SQLite drops tzinfo on write)."""

    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _request_to_record(row: ApprovalRequestRow) -> ApprovalRequest:
    return ApprovalRequest(
        request_id=row.request_id,
        tenant=row.tenant,
        run_id=row.run_id,
        connector=row.connector,
        capability=row.capability,
        gate=row.gate,
        requester_subject=row.requester_subject,
        sod_tags_evaluated=tuple(row.sod_tags_evaluated or ()),
        payload_digest=row.payload_digest,
        created_at=_utc(row.created_at),
        expires_at=_utc(row.expires_at),
        status=ApprovalStatus(row.status),
        context=dict(row.context or {}),
    )


def _request_to_row(request: ApprovalRequest) -> ApprovalRequestRow:
    return ApprovalRequestRow(
        request_id=request.request_id,
        tenant=request.tenant,
        run_id=request.run_id,
        connector=request.connector,
        capability=request.capability,
        gate=request.gate,
        requester_subject=request.requester_subject,
        sod_tags_evaluated=list(request.sod_tags_evaluated),
        payload_digest=request.payload_digest,
        created_at=request.created_at,
        expires_at=request.expires_at,
        status=request.status.value,
        context=dict(request.context),
    )


def _decision_to_record(row: ApprovalDecisionRow) -> ApprovalDecision:
    return ApprovalDecision(
        request_id=row.request_id,
        outcome=ApprovalOutcome(row.outcome),
        approver_subject=row.approver_subject,
        decided_at=_utc(row.decided_at),
        reason=row.reason,
    )


def _decision_to_row(decision: ApprovalDecision) -> ApprovalDecisionRow:
    return ApprovalDecisionRow(
        request_id=decision.request_id,
        outcome=decision.outcome.value,
        approver_subject=decision.approver_subject,
        decided_at=decision.decided_at,
        reason=decision.reason,
    )


class SQLAlchemyApprovalStore:
    """Async, SQL-backed implementation of ``ApprovalStore``."""

    __slots__ = ("_sessionmaker",)

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def create(self, request: ApprovalRequest) -> None:
        async with session_scope(self._sessionmaker) as session:
            existing = await session.get(ApprovalRequestRow, request.request_id)
            if existing is not None:
                # Idempotent: identical bodies collide silently; a
                # differing body signals a producer bug and is refused.
                if _request_to_record(existing) == request:
                    return
                raise ApprovalAlreadyDecidedError(
                    f"approval {request.request_id!r} already exists "
                    "with a different body"
                )
            session.add(_request_to_row(request))

    async def get(self, request_id: str) -> ApprovalRequest:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(ApprovalRequestRow, request_id)
            if row is None:
                raise ApprovalNotFoundError(f"approval {request_id!r} not found")
            return _request_to_record(row)

    async def get_decision(self, request_id: str) -> ApprovalDecision | None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(ApprovalDecisionRow, request_id)
            return _decision_to_record(row) if row is not None else None

    async def get_decisions(
        self, request_ids: Sequence[str]
    ) -> Mapping[str, ApprovalDecision]:
        # One statement for the whole page: the list endpoint calls this once
        # per response, so a per-row get_decision would turn a 100-row queue
        # into 101 round-trips.
        ids = list(request_ids)
        if not ids:
            return {}
        stmt = select(ApprovalDecisionRow).where(
            ApprovalDecisionRow.request_id.in_(ids)
        )
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return {r.request_id: _decision_to_record(r) for r in rows}

    async def record_decision(self, decision: ApprovalDecision) -> ApprovalRequest:
        async with session_scope(self._sessionmaker) as session:
            # Lock the request row for the pending->decided transition so
            # a concurrent grant/deny can't both win (no-op on SQLite,
            # which serializes writers anyway).
            stmt = (
                select(ApprovalRequestRow)
                .where(ApprovalRequestRow.request_id == decision.request_id)
                .with_for_update()
            )
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row is None:
                raise ApprovalNotFoundError(
                    f"approval {decision.request_id!r} not found"
                )
            if row.status != ApprovalStatus.PENDING.value:
                raise ApprovalAlreadyDecidedError(
                    f"approval {decision.request_id!r} is already {row.status}"
                )
            session.add(_decision_to_row(decision))
            row.status = ApprovalStatus.DECIDED.value
            return _request_to_record(row)

    async def mark_channel_failed(self, request_id: str) -> ApprovalRequest:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(ApprovalRequestRow, request_id)
            if row is None:
                raise ApprovalNotFoundError(f"approval {request_id!r} not found")
            # CHANNEL_FAILED is idempotent; DECIDED wins over it.
            if row.status in (
                ApprovalStatus.CHANNEL_FAILED.value,
                ApprovalStatus.DECIDED.value,
            ):
                return _request_to_record(row)
            row.status = ApprovalStatus.CHANNEL_FAILED.value
            return _request_to_record(row)

    async def list(
        self,
        *,
        state: ApprovalStatus | None = None,
        tenant: str | None = None,
        limit: int = 100,
    ) -> tuple[ApprovalRequest, ...]:
        if limit <= 0:
            return ()
        stmt = select(ApprovalRequestRow)
        if state is not None:
            stmt = stmt.where(ApprovalRequestRow.status == state.value)
        if tenant is not None:
            stmt = stmt.where(ApprovalRequestRow.tenant == tenant)
        # Newest first — matches how the console renders the queue.
        stmt = stmt.order_by(
            ApprovalRequestRow.created_at.desc(), ApprovalRequestRow.request_id
        ).limit(limit)
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return tuple(_request_to_record(r) for r in rows)

    async def sweep_expired(
        self, now: datetime | None = None
    ) -> tuple[ApprovalDecision, ...]:
        cutoff = now if now is not None else datetime.now(UTC)
        expired: list[ApprovalDecision] = []
        # Filter status in SQL; compare the deadline in Python so the tz
        # handling is identical across SQLite (stores naive) and
        # Postgres (stores tz-aware) — see _utc.
        stmt = select(ApprovalRequestRow).where(
            ApprovalRequestRow.status == ApprovalStatus.PENDING.value
        )
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(stmt)).scalars().all()
            for row in rows:
                if _utc(row.expires_at) > cutoff:
                    continue
                decision = ApprovalDecision(
                    request_id=row.request_id,
                    outcome=ApprovalOutcome.TIMED_OUT,
                    approver_subject=None,
                    decided_at=cutoff,
                    reason="expired before a decision was recorded",
                )
                session.add(_decision_to_row(decision))
                row.status = ApprovalStatus.DECIDED.value
                expired.append(decision)
        return tuple(expired)


def build_sql_store(
    database_url: str,
) -> tuple[SQLAlchemyApprovalStore, AsyncEngine]:
    """Build a SQL store (and its engine) from a database URL.

    The engine is returned so the caller can dispose it on shutdown.
    Engine construction does not open a connection, so this is safe at
    boot time before the database is reachable.
    """

    engine = build_engine(database_url)
    return SQLAlchemyApprovalStore(build_sessionmaker(engine)), engine


__all__ = ["SQLAlchemyApprovalStore", "build_sql_store"]
