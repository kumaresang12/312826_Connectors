"""Pipeline plane P3: pipelines.next_run_at (schedule trigger)

Revision ID: 20250720_0008
Revises: 20250719_0007
Create Date: 2025-07-20 12:00:00

Adds the due-time the schedule trigger fires on (P3 of
docs/connectors/pipelines.md §3.1).

The schedule expression itself already lives in the ``trigger`` JSON, but the
firing loop needs to ask "which pipelines are due?" every tick. Answering that
from JSON would mean a backend-specific extraction predicate — the syntax
differs between SQLite and Postgres, which this schema keeps identical — and it
could not be indexed. So the computed due-time is denormalised into an indexed
nullable column, making the query a range scan.

Nullable is load-bearing beyond "unset": only schedule-driven pipelines ever
carry a value, so ``next_run_at IS NOT NULL`` *is* the "is this scheduled?"
filter, and the loop never has to read the JSON. It also gives the claim a
place to disown a pipeline whose schedule has become unparseable, instead of
retrying it forever.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250720_0008"
down_revision: str | Sequence[str] | None = "20250719_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipelines",
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pipelines_next_run_at", "pipelines", ["next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_pipelines_next_run_at", table_name="pipelines")
    op.drop_column("pipelines", "next_run_at")
