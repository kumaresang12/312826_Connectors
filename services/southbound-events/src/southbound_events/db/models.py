"""ORM model for the durable seen-store.

``inbound_seen_events`` holds one row per distinct inbound event the
service has successfully delivered. It is a dedup ledger, not an archive:
the payload is deliberately absent so the table stays narrow and carries
no vendor data, and rows age out via
``SqlSeenStore.prune`` rather than accumulating forever.

The primary key *is* the dedup key, which is what makes ``remember``
idempotent — a concurrent second writer for the same key loses the
insert race and is caught as a duplicate rather than producing two rows.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base whose ``metadata`` is what Alembic diffs against."""


class SeenEventRow(Base):
    """One inbound event that has already been delivered."""

    __tablename__ = "inbound_seen_events"

    #: ``{tenant}:{table}:{sys_id}:{sys_updated_on}`` — see
    #: ``southbound_events.dedup.dedup_key``.
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


__all__ = ["Base", "SeenEventRow"]
