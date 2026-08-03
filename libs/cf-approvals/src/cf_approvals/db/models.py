"""ORM models for the approval plane.

Two tables mirror the domain records:

- ``approval_requests`` <- :class:`cf_approvals.ApprovalRequest`
- ``approval_decisions`` <- :class:`cf_approvals.ApprovalDecision`

``approval_decisions.request_id`` is both the primary key and a foreign
key onto ``approval_requests.request_id`` (one decision per request),
so the pair form a complete, referentially-intact audit trail of who
approved what and when.

Timestamps are ``DateTime(timezone=True)``; SQLite drops the tz on
write so the store re-attaches UTC on read. ``sod_tags_evaluated`` and
``context`` are JSON (portable across SQLite/Postgres).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base whose ``metadata`` is what Alembic diffs against."""


class ApprovalRequestRow(Base):
    """A pending/decided approval request."""

    __tablename__ = "approval_requests"

    request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(128), nullable=False)
    connector: Mapped[str] = mapped_column(String(128), nullable=False)
    capability: Mapped[str] = mapped_column(String(255), nullable=False)
    gate: Mapped[str] = mapped_column(String(32), nullable=False)
    requester_subject: Mapped[str] = mapped_column(String(512), nullable=False)
    sod_tags_evaluated: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    payload_digest: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class ApprovalDecisionRow(Base):
    """The terminal decision for one request (audit row)."""

    __tablename__ = "approval_decisions"

    request_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("approval_requests.request_id"),
        primary_key=True,
    )
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    approver_subject: Mapped[str | None] = mapped_column(String(512), nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


__all__ = ["ApprovalDecisionRow", "ApprovalRequestRow", "Base"]
