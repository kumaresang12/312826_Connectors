"""Initial dlq-replay schema: dlq_items

Revision ID: 0001_initial
Revises:
Create Date: 2025-07-16 12:00:00

Creates the ``dlq_items`` table backing ``SQLAlchemyDlqStore``. Before
this revision the DLQ lived only in an in-memory LRU, so poison
payloads were silently evicted once capacity was hit and every entry
(and its replay/discard state) evaporated on restart — the opposite of
what compliance retention needs.

The nested runtime ``request`` / ``result`` are stored as JSON blobs
(the store round-trips them through their Pydantic models). Indexed on
the columns the admin ``list()`` filters and orders by.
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
        "dlq_items",
        sa.Column("id", sa.String(length=256), primary_key=True, nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("connector", sa.String(length=128), nullable=False),
        sa.Column("capability", sa.String(length=64), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("replayed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replay_run_id", sa.String(length=255), nullable=True),
        sa.Column("replay_count", sa.Integer(), nullable=False),
        sa.Column("discarded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("discard_reason", sa.Text(), nullable=True),
        sa.Column("dlp_action", sa.String(length=32), nullable=True),
        sa.Column("dlp_data_classes", sa.JSON(), nullable=False),
    )
    op.create_index("ix_dlq_items_tenant", "dlq_items", ["tenant"])
    op.create_index("ix_dlq_items_connector", "dlq_items", ["connector"])
    op.create_index("ix_dlq_items_status", "dlq_items", ["status"])
    op.create_index("ix_dlq_items_received_at", "dlq_items", ["received_at"])


def downgrade() -> None:
    op.drop_index("ix_dlq_items_received_at", table_name="dlq_items")
    op.drop_index("ix_dlq_items_status", table_name="dlq_items")
    op.drop_index("ix_dlq_items_connector", table_name="dlq_items")
    op.drop_index("ix_dlq_items_tenant", table_name="dlq_items")
    op.drop_table("dlq_items")
