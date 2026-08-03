"""Initial northbound-rest schema: connections

Revision ID: 0001_initial
Revises:
Create Date: 2025-07-16 12:00:00

Creates the ``connections`` table backing
``SQLAlchemyConnectionResolver``. Before this revision connections came
only from a JSON file read at boot (``CF_NR_CONNECTIONS_FILE``), so a
console-created connector instance could not be reached by the runtime
plane until an operator regenerated the file and restarted the service.
Persisting the registry — and exposing ``POST/DELETE /v1/connections``
— closes that gap.

``config_values`` and ``secret_refs`` are JSON blobs (the store
round-trips them through ``ResolvedConnection``). Indexed on ``tenant``
and ``created_at`` for the admin ``list()`` view.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "connections",
        sa.Column("name", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("connector", sa.String(length=128), nullable=False),
        sa.Column("connector_version", sa.String(length=64), nullable=False),
        sa.Column("config_values", sa.JSON(), nullable=False),
        sa.Column("secret_refs", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_connections_tenant", "connections", ["tenant"])
    op.create_index("ix_connections_created_at", "connections", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_connections_created_at", table_name="connections")
    op.drop_index("ix_connections_tenant", table_name="connections")
    op.drop_table("connections")
