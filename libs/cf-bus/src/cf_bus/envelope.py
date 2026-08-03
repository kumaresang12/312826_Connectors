"""On-the-wire event envelope shared across every ``Bus`` backend.

The envelope is intentionally minimal:

- ``subject``  — the routing key (``cf.runs.{connector}`` on Kafka,
  ``conn.{connector}.{event}`` on JetStream). The bus never parses it.
- ``payload``  — the raw bytes; callers own serialisation. Every
  existing runtime-worker helper (``encode_request`` etc.) already
  returns bytes, so this stays wire-compatible.
- ``msg_id``   — used for deduplication on the receive side. JetStream
  honours this via the ``Nats-Msg-Id`` header (2-minute window per the
  connector-requirements doc). Kafka backends use it as the record key
  when no other key is supplied.
- ``headers``  — free-form string map (trace context, tenant id, etc.).
- ``timestamp`` — server-assigned; producers may leave it None and let
  the backend fill it in.

Everything is a plain Pydantic model with ``extra="forbid"`` (the CFModel
convention) so a drifting producer is caught at parse time, not at 3am.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field


class EventEnvelope(BaseModel):
    """One message flowing through the bus."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str = Field(..., min_length=1, max_length=256)
    payload: bytes
    msg_id: str | None = Field(default=None, max_length=128)
    headers: dict[str, str] = Field(default_factory=dict)
    timestamp: datetime | None = None

    def with_timestamp(self, ts: datetime | None = None) -> EventEnvelope:
        """Return a copy with ``timestamp`` set (defaults to now, UTC)."""
        return self.model_copy(update={"timestamp": ts or datetime.now(UTC)})


__all__ = ["EventEnvelope"]
