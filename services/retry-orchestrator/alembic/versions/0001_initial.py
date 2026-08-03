"""Initial retry-orchestrator schema: retry_runs

Revision ID: 0001_initial
Revises:
Create Date: 2026-07-20 08:00:00

Creates the ``retry_runs`` table backing ``SQLAlchemyRetryStore`` (A-P2).
Each row is a dispatched run the orchestrator is tracking: the original
``RunRequest`` (JSON) so a retryable failure can be re-enqueued, plus the
retry schedule (``status`` / ``next_attempt_at``) so a pending retry
survives a restart instead of living in an in-memory ``asyncio.sleep``.

Indexed on the columns the due-retry poll filters/orders by
(``status`` + ``next_attempt_at``) and on ``updated_at`` for the orphan
sweep.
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
        "retry_runs",
        sa.Column("run_id", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("connector", sa.String(length=128), nullable=False),
        sa.Column("capability", sa.String(length=64), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_type", sa.String(length=128), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_retry_runs_tenant", "retry_runs", ["tenant"])
    op.create_index("ix_retry_runs_connector", "retry_runs", ["connector"])
    op.create_index("ix_retry_runs_status", "retry_runs", ["status"])
    op.create_index("ix_retry_runs_next_attempt_at", "retry_runs", ["next_attempt_at"])
    op.create_index("ix_retry_runs_updated_at", "retry_runs", ["updated_at"])


def downgrade() -> None:
    op.drop_index("ix_retry_runs_updated_at", table_name="retry_runs")
    op.drop_index("ix_retry_runs_next_attempt_at", table_name="retry_runs")
    op.drop_index("ix_retry_runs_status", table_name="retry_runs")
    op.drop_index("ix_retry_runs_connector", table_name="retry_runs")
    op.drop_index("ix_retry_runs_tenant", table_name="retry_runs")
    op.drop_table("retry_runs")
