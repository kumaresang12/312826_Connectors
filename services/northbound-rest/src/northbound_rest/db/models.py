"""ORM models for the northbound-rest connection registry.

One table: ``connections``. A row is the durable form of a
:class:`northbound_rest.dispatcher.ResolvedConnection` keyed by its
``connection_id`` (the ``name`` column). The runtime plane reads this
to turn a ``connection_id`` in a request path into a concrete
``(connector, connector_version, config, secret_refs)`` tuple.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class ConnectionRow(Base):
    __tablename__ = "connections"

    #: The ``connection_id`` used in ``/v1/connections/{id}/...`` paths.
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    connector: Mapped[str] = mapped_column(String(128), nullable=False)
    connector_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Tenant-supplied config the runtime feeds to the connector. Secret
    # aliases (``vault://…``) travel inside here per the framework
    # convention, so this can hold sensitive references.
    # TODO(phase-10): envelope-encrypt at rest instead of storing plain JSON.
    config_values: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    # Explicit secret-ref map (``{"api_key": "vault://…"}``). Pointers,
    # not secret material.
    secret_refs: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
