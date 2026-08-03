"""Data models for DLQ entries."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from cf_core._base import CFModel
from pydantic import ConfigDict, Field
from runtime_worker import RunRequest, RunResult


class DLQStatus(StrEnum):
    """Lifecycle of a single DLQ entry."""

    PENDING = "pending"
    REPLAYED = "replayed"
    DISCARDED = "discarded"


class DLQEntry(CFModel):
    """One envelope, wrapped with server-side lifecycle state.

    ``id`` is deterministic (``{connector}:{run_id}``) so operators can
    reference an entry safely across restarts and across the in-memory
    vs. Kafka backends.
    """

    # The base ``CFModel`` is frozen for cross-async safety, but we
    # need to mutate lifecycle fields (status, replayed_at). Relax the
    # config only for this model — the underlying ``RunRequest`` /
    # ``RunResult`` payloads stay immutable.
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
        frozen=False,
    )

    id: str = Field(..., min_length=3, max_length=256)
    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    capability: str = Field(..., min_length=1, max_length=64)

    request: RunRequest
    result: RunResult

    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: DLQStatus = DLQStatus.PENDING
    replayed_at: datetime | None = None
    replay_run_id: str | None = None
    replay_count: int = Field(default=0, ge=0)
    discarded_at: datetime | None = None
    discard_reason: str | None = None

    # Phase 12 (P-16): DLP verdict computed at ingest time. Empty /
    # ``allow`` means the DLP scan was not run or found nothing;
    # ``redact`` means the persisted ``result.records`` are already
    # the redacted variant; ``refuse`` means the entry is quarantined
    # (records cleared, error_message rewritten) so an accidental
    # replay does not leak the raw payload.
    dlp_action: str | None = None
    dlp_data_classes: tuple[str, ...] = Field(default_factory=tuple)


class ReplayOutcome(CFModel):
    """What ``POST /v1/dlq/{id}/replay`` returns."""

    id: str
    replay_run_id: str
    replay_count: int
    replayed_at: datetime


__all__ = ["DLQEntry", "DLQStatus", "ReplayOutcome"]
