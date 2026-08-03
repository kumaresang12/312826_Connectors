"""Checkpoint — opaque progress token persisted by the runtime.

Checkpoints are how the platform makes at-least-once retries safe: the
runtime writes a checkpoint after each successfully processed batch,
and on retry the connector resumes from the last persisted one.

The `token` payload is opaque to the platform; it's whatever the
connector needs (a cursor, a Kafka offset, an LSN, a resume link).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from cf_core._base import CFModel


class Checkpoint(CFModel):
    """Per-partition progress marker."""

    plan_id: str = Field(..., min_length=1, max_length=128)
    partition_key: str = Field(..., min_length=1, max_length=256)

    # Bounded to keep the checkpoints table cheap; connectors that need
    # more state should stash it in object storage and reference it here.
    token: str = Field(..., max_length=8192)

    records_emitted: int = Field(default=0, ge=0)
    created_at: datetime
    # Monotonic sequence within (plan_id, partition_key); the runtime
    # rejects out-of-order writes.
    sequence: int = Field(..., ge=0)
