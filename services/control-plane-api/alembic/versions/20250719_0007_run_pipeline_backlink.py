"""Pipeline plane P2: runs.pipeline_run_id back-link

Revision ID: 20250719_0007
Revises: 20250718_0006
Create Date: 2025-07-19 12:00:00

Adds the back-link a completed source run needs to find the pipeline run it
belongs to, so the results consumer can fan out to that pipeline's sinks
(P2 of docs/connectors/pipelines.md).

``pipeline_runs.run_ids`` is the forward list, but resolving it in the other
direction would need a JSON-array containment query, whose syntax differs
between SQLite and Postgres — the two backends this schema keeps identical.
An indexed nullable column is portable and O(1). Null for ordinary
``:execute`` runs, which have no sinks.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250719_0007"
down_revision: str | Sequence[str] | None = "20250718_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("pipeline_run_id", sa.String(length=36), nullable=True),
    )
    op.create_index("ix_runs_pipeline_run_id", "runs", ["pipeline_run_id"])


def downgrade() -> None:
    op.drop_index("ix_runs_pipeline_run_id", table_name="runs")
    op.drop_column("runs", "pipeline_run_id")
