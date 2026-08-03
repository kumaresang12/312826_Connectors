"""Initial southbound-events schema: inbound_seen_events

Revision ID: 0001_initial
Revises:
Create Date: 2026-07-26 12:00:00

Creates the ``inbound_seen_events`` table backing ``SqlSeenStore``.

Without it, dedup lives in an in-process LRU: every key is forgotten when
the process restarts, so a redelivery straight after a deploy is
indistinguishable from a first delivery and the event is actioned twice.
Since the inbound path is at-least-once at every hop (a re-fired Business
Rule, an EventBridge target retry, an SQS visibility timeout), that is
not a rare corner.

The table is a dedup ledger, not an archive — no payload is stored, so it
holds no vendor data and stays narrow. Rows are retired by
``SqlSeenStore.prune`` past the retention window; ``first_seen_at`` is
indexed for exactly that sweep.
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
        "inbound_seen_events",
        # The dedup key is the primary key, which is what makes
        # ``remember`` idempotent under a concurrent second writer.
        sa.Column("key", sa.String(length=512), primary_key=True, nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_inbound_seen_events_tenant", "inbound_seen_events", ["tenant"]
    )
    op.create_index(
        "ix_inbound_seen_events_first_seen_at",
        "inbound_seen_events",
        ["first_seen_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_inbound_seen_events_first_seen_at", table_name="inbound_seen_events"
    )
    op.drop_index("ix_inbound_seen_events_tenant", table_name="inbound_seen_events")
    op.drop_table("inbound_seen_events")
