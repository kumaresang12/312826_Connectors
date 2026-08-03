"""Add runs.external_run_id for runtime-plane run correlation

Revision ID: 20250717_0005
Revises: 20250716_0004
Create Date: 2025-07-17 12:00:00

The control plane creates a ``runs`` row with its own ``id`` on
``:execute`` and forwards the action to northbound-rest, which mints a
*different* runtime ``run_id``. The runtime worker keys its
``cf.results.{connector}`` completion messages by that runtime id, so
without a stored mapping there is no way to flip the console-facing run
from ``pending`` to ``succeeded``/``failed`` when the work finishes.

This revision adds a nullable, indexed ``external_run_id`` column that
holds the runtime ``run_id``; the new results consumer looks a row up by
it and calls ``update_run``. Additive and backfill-free — existing rows
simply carry ``NULL`` (they predate the correlation and stay as-is).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250717_0005"
down_revision: str | Sequence[str] | None = "20250716_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("external_run_id", sa.String(length=128), nullable=True),
    )
    op.create_index(
        "ix_runs_external_run_id", "runs", ["external_run_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_runs_external_run_id", table_name="runs")
    op.drop_column("runs", "external_run_id")
