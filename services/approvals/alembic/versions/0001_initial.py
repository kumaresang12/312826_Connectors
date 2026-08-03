"""Initial approvals schema: approval_requests + approval_decisions

Revision ID: 0001_initial
Revises:
Create Date: 2025-07-16 12:00:00

Creates the two tables backing ``SQLAlchemyApprovalStore``. Before this
revision the approval plane kept pending requests and recorded
decisions only in process memory, so a pod restart reset the whole
1-of-N approver quorum and lost the audit trail of who approved what.

``approval_decisions.request_id`` is the primary key and a foreign key
onto ``approval_requests.request_id`` (one decision per request), so
the two tables form a referentially-intact audit trail.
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
        "approval_requests",
        sa.Column("request_id", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=128), nullable=False),
        sa.Column("connector", sa.String(length=128), nullable=False),
        sa.Column("capability", sa.String(length=255), nullable=False),
        sa.Column("gate", sa.String(length=32), nullable=False),
        sa.Column("requester_subject", sa.String(length=512), nullable=False),
        sa.Column("sod_tags_evaluated", sa.JSON(), nullable=False),
        sa.Column("payload_digest", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
    )
    op.create_index("ix_approval_requests_tenant", "approval_requests", ["tenant"])
    op.create_index(
        "ix_approval_requests_status", "approval_requests", ["status"]
    )
    op.create_index(
        "ix_approval_requests_created_at", "approval_requests", ["created_at"]
    )

    op.create_table(
        "approval_decisions",
        sa.Column(
            "request_id",
            sa.String(length=128),
            sa.ForeignKey("approval_requests.request_id"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("approver_subject", sa.String(length=512), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("approval_decisions")
    op.drop_index("ix_approval_requests_created_at", table_name="approval_requests")
    op.drop_index("ix_approval_requests_status", table_name="approval_requests")
    op.drop_index("ix_approval_requests_tenant", table_name="approval_requests")
    op.drop_table("approval_requests")
