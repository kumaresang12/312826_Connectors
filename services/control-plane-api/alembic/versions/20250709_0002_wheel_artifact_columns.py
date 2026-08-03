"""add wheel + signature columns to package_versions

Revision ID: 20250709_0002
Revises: 20250708_0001
Create Date: 2025-07-09 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250709_0002"
down_revision: str | Sequence[str] | None = "20250708_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Columns are all nullable / boolean-with-server-default so the migration is
# safe against existing rows recorded via the JSON-only upload path.
def upgrade() -> None:
    with op.batch_alter_table("package_versions") as batch:
        batch.add_column(sa.Column("wheel_filename", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("wheel_size", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("wheel_uri", sa.String(length=1024), nullable=True))
        batch.add_column(
            sa.Column("signature_bundle_uri", sa.String(length=1024), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "signature_verified",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch.add_column(
            sa.Column("signature_verifier", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("package_versions") as batch:
        batch.drop_column("signature_verifier")
        batch.drop_column("signature_verified")
        batch.drop_column("signature_bundle_uri")
        batch.drop_column("wheel_uri")
        batch.drop_column("wheel_size")
        batch.drop_column("wheel_filename")
