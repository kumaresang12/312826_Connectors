"""ORM models for northbound-webhooks durable state.

Design notes
------------

- ``subscriptions`` mirrors the :class:`northbound_webhooks.models.Subscription`
  Pydantic model one-for-one; the row<->record mapping in
  ``SQLAlchemySubscriptionStore`` is a trivial field copy.
- ``secret_ciphertext`` is named for the end state (Phase 10 envelope
  encryption). For now it stores the HMAC key verbatim — flagged
  ``TODO(phase-10-envelope-encrypt)`` so the migration doesn't need to
  change when encryption lands, only the store's read/write path.
- Timestamps are ``DateTime(timezone=True)``. SQLite drops the tz on
  write, so the store re-attaches UTC on read to keep the record shape
  consistent (same convention as control-plane-api).
- ``tenant_id`` is indexed because ``matching()`` always filters on it.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base whose ``metadata`` is what Alembic diffs against."""


class SubscriptionRow(Base):
    """A tenant's HMAC-signed webhook subscription."""

    __tablename__ = "subscriptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    connector: Mapped[str | None] = mapped_column(String(128), nullable=True)
    capability: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # TODO(phase-10-envelope-encrypt): stores the raw HMAC key today;
    # will hold envelope-encrypted ciphertext once KMS wiring lands.
    secret_ciphertext: Mapped[str] = mapped_column(String(256), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


__all__ = ["Base", "SubscriptionRow"]
