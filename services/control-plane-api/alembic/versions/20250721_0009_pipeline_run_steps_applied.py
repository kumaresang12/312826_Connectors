"""Pipeline plane P5: pipeline_runs.steps_applied (governed step audit)

Revision ID: 20250721_0009
Revises: 20250720_0008
Create Date: 2025-07-21 12:00:00

Adds the per-step audit the governed steps write (P5 of
docs/connectors/pipelines.md §4.3): what each ``dlp`` / ``classify`` step saw,
how many records it refused or redacted, and how the survivors were classified.

Recorded rather than merely logged because a governance step *removes data*. A
pipeline that refused 3 of 12 records is indistinguishable, from the sink side,
from a source that produced 9 — so without this column "why is yesterday
missing from my corpus?" has no answer, and neither does an auditor asking what
DLP actually did.

Nullable, and deliberately not backfilled to ``[]``: runs that predate P5 have
no step record at all, and an empty list would assert they ran zero steps
rather than that nobody was looking. JSON (not JSONB) to match every other
nested column in this schema, which keeps SQLite and Postgres identical.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20250721_0009"
down_revision: str | Sequence[str] | None = "20250720_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_runs",
        sa.Column("steps_applied", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("pipeline_runs", "steps_applied")
