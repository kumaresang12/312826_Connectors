"""Pipeline run durability: reconcile_attempts + next_reconcile_at

Revision ID: 20250722_0010
Revises: 20250721_0009
Create Date: 2025-07-22 12:00:00

Bookkeeping for the stall reconciler (docs/connectors/pipelines.md §4.6). A
pipeline run could previously be stranded at ``running`` forever: the fan-out
swallows every exception so it can never kill the Kafka consume loop, and the
results consumer auto-commits offsets on a timer rather than after the handler,
so a failure between "source run recorded terminal" and "sink outcomes written"
left the run with no second chance and no retry.

``next_reconcile_at`` is both a backoff and a lease. A reconciler claims work by
advancing it with a compare-and-set on the value it read — the same trick
``pipelines.next_run_at`` uses for the schedule trigger — so two control-plane
replicas sweeping the same instant cannot both re-drive one run. NULL means
"eligible now", which is what every existing row should mean, hence no backfill.

``reconcile_attempts`` bounds recovery. Without a counter a permanently broken
run would be retried on every tick forever; with it the reconciler can give up
and mark the run ``failed`` so it surfaces to an operator instead of churning
silently. ``server_default="0"`` so existing rows read as "never attempted".

The index is on ``next_reconcile_at`` because the claim query is "runs in state
X eligible now"; unindexed it degrades into a scan of all run history, which is
the one table guaranteed to grow without bound.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250722_0010"
down_revision: str | Sequence[str] | None = "20250721_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_runs",
        sa.Column(
            "reconcile_attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "pipeline_runs",
        sa.Column("next_reconcile_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_pipeline_runs_next_reconcile_at",
        "pipeline_runs",
        ["next_reconcile_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_next_reconcile_at", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "next_reconcile_at")
    op.drop_column("pipeline_runs", "reconcile_attempts")
