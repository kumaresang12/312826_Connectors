"""ORM model for the retry-orchestrator side-store (A-P2).

``retry_runs`` mirrors :class:`retry_orchestrator.store.PendingRun`. The
``RunRequest`` is stored as a JSON blob (portable across SQLite/Postgres);
the store round-trips it through the Pydantic model so callers get typed
access. Indexed on ``status`` + ``next_attempt_at`` — the columns the
due-retry poll filters and orders by — and on ``updated_at`` for the
orphan sweep.

Uses a dedicated ``alembic_version_retry_orchestrator`` bookkeeping table
(see ``alembic/env.py``) because every service in the local harness points
at the same Postgres database and would otherwise collide on the default
``alembic_version`` pointer.

TODO(phase-10-envelope-encrypt): ``request`` can carry sensitive
config/secret refs; Phase 10 will envelope-encrypt this JSON column.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base whose ``metadata`` Alembic diffs against."""


class RetryRunRow(Base):
    """One in-flight run tracked for retry, keyed by ``run_id``."""

    __tablename__ = "retry_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    connector: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)

    request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


__all__ = ["Base", "RetryRunRow"]
