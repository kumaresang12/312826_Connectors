"""ORM models for dlq-replay durable state.

Design notes
------------

- ``dlq_items`` mirrors :class:`dlq_replay.models.DLQEntry` field-for-
  field. The nested ``RunRequest`` / ``RunResult`` payloads are stored
  as JSON blobs (portable across SQLite/Postgres); the store round-trips
  them through their Pydantic models so callers still get typed access.
- ``dlp_data_classes`` is a JSON array (mirrors the model's tuple).
- Timestamps are ``DateTime(timezone=True)``; SQLite drops the tz on
  write so the store re-attaches UTC on read.
- Indexed on ``tenant``, ``connector``, ``status`` (the ``list()``
  filters) and ``received_at`` (the list ordering).

The roadmap sketched a separate ``dlq_replay_attempts`` table, but the
domain model records a single replay outcome (``replay_count`` /
``replay_run_id`` / ``replayed_at``), not a series — a per-attempt table
would have no writer, so it's omitted. The retention/audit requirement
is met by the ``dlq_items`` row itself surviving with ``status`` and
``replayed_at`` set (no capacity eviction on the SQL backend).

TODO(phase-10-envelope-encrypt): ``request`` / ``result`` can carry
sensitive payloads; Phase 10 will envelope-encrypt these JSON columns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base whose ``metadata`` is what Alembic diffs against."""


class DlqItemRow(Base):
    """One dead-lettered runtime envelope + its lifecycle state."""

    __tablename__ = "dlq_items"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    connector: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)

    request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    replayed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    replay_run_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    replay_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discarded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    discard_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    dlp_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dlp_data_classes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)


__all__ = ["Base", "DlqItemRow"]
