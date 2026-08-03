"""Phase 15: persist graduation records and ring assignments

Revision ID: 20250715_0003
Revises: 20250709_0002
Create Date: 2025-07-15 12:00:00

Adds two tables:

- ``graduation_records`` -- wave-graduation state machine rows
  (Phase 14's ``InMemoryGraduationStore`` is now backed here on
  Postgres deployments).
- ``ring_assignments`` -- per-tenant rollout ring for each
  ``(package, capability, wave)`` triple.

Neither table touches existing columns, so the migration is safe
against production data recorded by earlier revisions.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250715_0003"
down_revision: str | Sequence[str] | None = "20250709_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "graduation_records",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("package", sa.String(length=128), nullable=False),
        sa.Column("capability", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("target_wave", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("scorecard_hash", sa.String(length=64), nullable=False),
        sa.Column("reviewer", sa.String(length=512), nullable=True),
        sa.Column(
            "blast_radius_review_uri", sa.String(length=1024), nullable=True
        ),
        sa.Column("ring", sa.String(length=32), nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("proposed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Covering index for the wheel-gate hot path
    # (`latest_approved(package, capability)`): we filter by
    # `state='approved'` and pick the max `target_wave` (tie-broken by
    # `decided_at`).
    op.create_index(
        "ix_graduation_records_lookup",
        "graduation_records",
        ["package", "capability", "state", "target_wave", "decided_at"],
    )
    op.create_index(
        "ix_graduation_records_scorecard_hash",
        "graduation_records",
        ["scorecard_hash"],
    )

    op.create_table(
        "ring_assignments",
        sa.Column(
            "tenant_id",
            sa.String(length=64),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("package", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column(
            "capability", sa.String(length=128), primary_key=True, nullable=False
        ),
        sa.Column("wave", sa.String(length=16), primary_key=True, nullable=False),
        sa.Column("ring", sa.String(length=32), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ring_assignments")
    op.drop_index(
        "ix_graduation_records_scorecard_hash",
        table_name="graduation_records",
    )
    op.drop_index(
        "ix_graduation_records_lookup", table_name="graduation_records"
    )
    op.drop_table("graduation_records")
