"""Initial northbound-webhooks schema: subscriptions

Revision ID: 0001_initial
Revises:
Create Date: 2025-07-16 12:00:00

Creates the ``subscriptions`` table backing
``SQLAlchemySubscriptionStore``. Before this revision the webhook plane
kept subscriptions (and their HMAC secrets) only in process memory, so
a restart silently dropped every subscriber and broke signature
verification for downstream consumers.

``secret_ciphertext`` stores the raw HMAC key for now; the column is
named for the Phase 10 envelope-encryption end state so encryption can
land without a schema change (see db/models.py).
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
        "subscriptions",
        sa.Column("id", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("connector", sa.String(length=128), nullable=True),
        sa.Column("capability", sa.String(length=64), nullable=True),
        sa.Column("secret_ciphertext", sa.String(length=256), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_subscriptions_tenant_id", "subscriptions", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_subscriptions_tenant_id", table_name="subscriptions")
    op.drop_table("subscriptions")
