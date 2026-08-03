"""Trigger durability: pipeline_runs.trigger_key + pipelines.pending_tick_at

Revision ID: 20250723_0011
Revises: 20250722_0010
Create Date: 2025-07-23 12:00:00

Closes the two *trigger-side* durability windows left by 20250722_0010, which
made an in-flight run recoverable but said nothing about whether a trigger
produced exactly one run (docs/connectors/pipelines.md §4.6).

``pipeline_runs.trigger_key`` names what fired a run in terms of the trigger
rather than the moment of firing — an event's envelope id, or a schedule's
consumed due-time — and is unique per pipeline. That makes both automatic lanes
safe to retry:

* An event redelivered by Kafka (at-least-once, and the bus commits after the
  handler) previously created a *second* pipeline run and delivered the same
  records again. Now it collides.
* A schedule tick re-fired after an interrupted firing cannot double-run.

A unique constraint rather than an in-process cache, because the duplicate
arrives exactly when the process that would have remembered has died, and
because two replicas have to agree. NULL is left unconstrained (NULLs do not
conflict in Postgres or SQLite), which is what keeps manual runs — where a human
asking twice means twice — unaffected.

``pipelines.pending_tick_at`` holds a schedule tick that has been claimed but
whose run does not yet exist. Claiming advances ``next_run_at``, which by itself
destroys the evidence that a tick was owed: a process dying between the claim and
the run insert skipped a scheduled execution with no trace, and no sweep over
*runs* could find it because no run was ever written. Stamping the consumed
due-time here in the same transaction as the claim makes the gap detectable; the
schedule loop clears it once the run exists, so a value outliving the grace
period means firing was interrupted. It doubles as the tick's identity, which is
what lets the re-fire reuse ``trigger_key`` and stay duplicate-safe.

Both columns are nullable with no backfill: existing pipelines owe no tick, and
existing runs have no trigger identity to reconstruct.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250723_0011"
down_revision: str | Sequence[str] | None = "20250722_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_runs",
        sa.Column("trigger_key", sa.String(length=256), nullable=True),
    )
    # A unique *index*, not a UniqueConstraint: adding a constraint to an
    # existing table is an ALTER SQLite does not support, which would force this
    # migration into batch mode's copy-and-move and rewrite the table. A unique
    # index is a plain CREATE on both backends and gives the same guarantee —
    # in Postgres a unique constraint is implemented as one anyway.
    op.create_index(
        "uq_pipeline_run_trigger_key",
        "pipeline_runs",
        ["pipeline_id", "trigger_key"],
        unique=True,
    )
    op.add_column(
        "pipelines",
        sa.Column("pending_tick_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_pipelines_pending_tick_at",
        "pipelines",
        ["pending_tick_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pipelines_pending_tick_at", table_name="pipelines")
    op.drop_column("pipelines", "pending_tick_at")
    op.drop_index("uq_pipeline_run_trigger_key", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "trigger_key")
