"""Phase B: connector instances, runs, checkpoints, PATs, feature flags

Revision ID: 20250716_0004
Revises: 20250715_0003
Create Date: 2025-07-16 12:00:00

Adds the five Phase B tables that the `Repository` protocol (and the
`InMemoryRepository`) already expose but which never had a SQL backend:

- ``connector_instances`` -- tenant-owned configured connector instances
- ``runs``                -- console-facing run history
- ``checkpoints``         -- latest-wins checkpoint per (instance, capability)
- ``pats``                -- personal access token metadata (never plaintext)
- ``feature_flags``       -- tenant-scoped feature flags

Before this revision, flipping ``CF_CONTROL_DATABASE_URL`` to Postgres
made every console page backed by these tables 500 with
``AttributeError: 'SQLAlchemyRepository' object has no attribute ...``.

All tables are additive; the migration is safe against data recorded by
earlier revisions. No foreign keys (parity with the in-memory backend
and to keep SQLite/Postgres behaviour identical — see db/models.py).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250716_0004"
down_revision: str | Sequence[str] | None = "20250715_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "connector_instances",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("package_name", sa.String(length=128), nullable=False),
        sa.Column("package_version", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("default_capability", sa.String(length=128), nullable=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_connector_instance_name"),
    )
    op.create_index(
        "ix_connector_instances_tenant_id", "connector_instances", ["tenant_id"]
    )

    op.create_table(
        "runs",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("instance_id", sa.String(length=36), nullable=False),
        sa.Column("capability", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("input", sa.JSON(), nullable=False),
        sa.Column("records", sa.JSON(), nullable=False),
        sa.Column("error_type", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_runs_tenant_id", "runs", ["tenant_id"])
    op.create_index("ix_runs_instance_id", "runs", ["instance_id"])

    op.create_table(
        "checkpoints",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("instance_id", sa.String(length=36), nullable=False),
        sa.Column("capability", sa.String(length=128), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "instance_id", "capability", name="uq_checkpoint_instance_capability"
        ),
    )
    op.create_index("ix_checkpoints_tenant_id", "checkpoints", ["tenant_id"])
    op.create_index("ix_checkpoints_instance_id", "checkpoints", ["instance_id"])

    op.create_table(
        "pats",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=512), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pats_tenant_id", "pats", ["tenant_id"])
    op.create_index("ix_pats_token_hash", "pats", ["token_hash"])

    op.create_table(
        "feature_flags",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("description", sa.String(length=1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "key", name="uq_feature_flag_tenant_key"),
    )
    op.create_index("ix_feature_flags_tenant_id", "feature_flags", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_feature_flags_tenant_id", table_name="feature_flags")
    op.drop_table("feature_flags")

    op.drop_index("ix_pats_token_hash", table_name="pats")
    op.drop_index("ix_pats_tenant_id", table_name="pats")
    op.drop_table("pats")

    op.drop_index("ix_checkpoints_instance_id", table_name="checkpoints")
    op.drop_index("ix_checkpoints_tenant_id", table_name="checkpoints")
    op.drop_table("checkpoints")

    op.drop_index("ix_runs_instance_id", table_name="runs")
    op.drop_index("ix_runs_tenant_id", table_name="runs")
    op.drop_table("runs")

    op.drop_index(
        "ix_connector_instances_tenant_id", table_name="connector_instances"
    )
    op.drop_table("connector_instances")
