"""Pipeline plane: pipelines + pipeline_runs

Revision ID: 20250718_0006
Revises: 20250717_0005
Create Date: 2025-07-18 12:00:00

Adds the two Pipeline-plane tables (P1 of docs/connectors/pipelines.md):

- ``pipelines``     -- a configured, trigger-driven flow that references a
                       connection (source) and fans out to sinks.
- ``pipeline_runs`` -- one execution of a pipeline (mirrors ``runs``);
                       links the source run id(s) and per-sink delivery.

Additive; no foreign keys (parity with the in-memory backend and to keep
SQLite/Postgres behaviour identical — see db/models.py).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250718_0006"
down_revision: str | Sequence[str] | None = "20250717_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pipelines",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("trigger", sa.JSON(), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("sinks", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_pipeline_name"),
    )
    op.create_index("ix_pipelines_tenant_id", "pipelines", ["tenant_id"])

    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("pipeline_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("trigger_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("run_ids", sa.JSON(), nullable=False),
        sa.Column("sink_delivery", sa.JSON(), nullable=False),
        sa.Column("dlq", sa.JSON(), nullable=False),
        sa.Column("error_type", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pipeline_runs_tenant_id", "pipeline_runs", ["tenant_id"])
    op.create_index(
        "ix_pipeline_runs_pipeline_id", "pipeline_runs", ["pipeline_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_pipeline_id", table_name="pipeline_runs")
    op.drop_index("ix_pipeline_runs_tenant_id", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")

    op.drop_index("ix_pipelines_tenant_id", table_name="pipelines")
    op.drop_table("pipelines")
