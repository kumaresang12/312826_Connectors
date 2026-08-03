"""Cross-plane event envelope for the async northbound fan-out.

Runtime workers emit ``RunResult`` messages onto ``cf.results.{connector}``,
but downstream tenant consumers should not couple to that internal
topic or its schema. The northbound-events plane re-publishes selected
runtime outcomes as ``EventEnvelope`` records on tenant-facing topics
(``cf.events.{tenant}.{connector}`` by default). This module defines
the shared envelope so producers and consumers agree on the wire.

Design notes
------------
- ``type`` is versioned (``cf.event.v1``) so schema evolution is
  additive: new fields default, and a v2 envelope will bump the tag.
- ``sequence`` is per-``(tenant, connection, capability)`` and lets
  consumers detect reordering under partition rebalance.
- ``idempotency_key`` is the caller's dedupe token — an idempotent
  consumer uses it as its ``SeenStore`` key, so replays after a
  broker resend collapse to one delivery.
- ``partition_key`` is a *derived* helper (not serialised) that returns
  the value producers should hash on to keep a connection's events on
  the same partition. Keeping the derivation here avoids drift between
  producer and any future consumer that inspects partitioning.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from cf_core._base import CFModel

EVENT_ENVELOPE_TYPE_V1 = "cf.event.v1"


class EventEnvelope(CFModel):
    """One tenant-facing async event emitted by a connector run.

    The envelope is intentionally small: it carries provenance
    (tenant / connection / capability / trace) and a free-form
    ``payload`` whose schema is owned by the capability, not this
    module. Consumers select the right payload decoder by
    ``(capability, type)``.
    """

    # Versioned tag: consumers that see an unknown ``type`` must skip
    # the record rather than misinterpret it.
    type: Literal["cf.event.v1"] = Field(
        default=EVENT_ENVELOPE_TYPE_V1,
        description="Wire schema tag; bump on incompatible changes.",
    )

    # Unique per envelope. Defaults to a UUID4 so producers that don't
    # care about identity still get a stable id for logs/traces.
    id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        min_length=1,
        max_length=128,
    )

    # Provenance — same shape as ``RunRequest`` so joining events back
    # to their originating run is trivial.
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    connection_id: str = Field(..., min_length=1, max_length=128)
    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    capability: str = Field(..., min_length=1, max_length=64)

    # Wall-clock time the *source* observed the event, not the time the
    # broker received it. Producers must set this; the default is only
    # for tests that don't care.
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # Monotonic per ``(tenant_id, connection_id, capability)``. The
    # producer is responsible for allocation; the envelope only carries
    # it. ``0`` means "unsequenced" (fine for one-shot actions).
    sequence: int = Field(default=0, ge=0)

    # Free-form capability-owned body.
    payload: dict[str, Any] = Field(default_factory=dict)

    # Optional correlation ids. ``trace_id`` links back to the run that
    # produced the event; ``idempotency_key`` is the dedupe token.
    trace_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=256)

    @field_validator("occurred_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        """Reject naive datetimes — the wire is UTC-only."""
        if v.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware (UTC)")
        return v.astimezone(UTC)

    @property
    def partition_key(self) -> str:
        """The key producers should hash on for partition affinity.

        Keeping *all* events for one connection on one partition is
        what gives downstream consumers a total order per connection
        — the single guarantee tenants actually rely on.
        """
        return f"{self.tenant_id}:{self.connection_id}"


__all__ = ["EVENT_ENVELOPE_TYPE_V1", "EventEnvelope"]
