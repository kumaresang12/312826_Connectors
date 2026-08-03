"""Domain models for outbound webhook delivery.

Kept separate from :mod:`northbound_webhooks.app` (transport) and
:mod:`northbound_webhooks.worker` (delivery loop) so both surfaces
share a single source of truth for shapes.

Everything here is pure Pydantic — no I/O, no globals — so the models
can be reused from tests without spinning up the FastAPI app.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from cf_core._base import CFModel
from pydantic import Field, HttpUrl, field_validator


class Subscription(CFModel):
    """One tenant's request to receive events on an HTTPS endpoint.

    - ``tenant_id`` scopes the subscription — a subscription only
      matches envelopes whose ``tenant_id`` equals this value.
    - ``connector`` is optional: ``None`` means "any connector for
      this tenant". Same for ``capability``.
    - ``secret`` is the shared HMAC key. The admin route generates a
      fresh 256-bit value if the caller didn't supply one; the raw
      value is returned **once** on creation and never on read.
    """

    id: str = Field(
        default_factory=lambda: f"sub_{uuid.uuid4().hex[:16]}",
        min_length=1,
        max_length=64,
    )
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    url: HttpUrl
    connector: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$",
    )
    capability: str | None = Field(default=None, min_length=1, max_length=64)
    # Kept as ``str`` on the model but treated as bytes on the wire —
    # hex-encoding lets it round-trip through JSON cleanly.
    secret: str = Field(..., min_length=32, max_length=256)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Soft-disable knob; the worker filters on it before signing.
    active: bool = True

    @field_validator("created_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("created_at must be timezone-aware (UTC)")
        return v.astimezone(UTC)

    def matches(self, *, tenant_id: str, connector: str, capability: str) -> bool:
        """True iff an envelope with these coordinates should be delivered here.

        Filter precedence: tenant is mandatory, connector/capability
        are wildcards when ``None``.
        """
        if not self.active:
            return False
        if self.tenant_id != tenant_id:
            return False
        if self.connector is not None and self.connector != connector:
            return False
        # Final wildcard-or-match inlined so ruff (SIM103) stays quiet;
        # semantically identical to the earlier ``if ... return False`` guards.
        return not (self.capability is not None and self.capability != capability)

    def secret_bytes(self) -> bytes:
        """The HMAC key as bytes — encoded UTF-8, matching what admins paste."""
        return self.secret.encode("utf-8")


class DeliveryStatus(StrEnum):
    """Lifecycle states for a single delivery attempt series."""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTERED = "dead_lettered"


class DeliveryAttempt(CFModel):
    """One HTTP attempt within a delivery's retry series."""

    attempt: int = Field(..., ge=1)
    status_code: int | None = None
    error: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    duration_ms: float = Field(default=0.0, ge=0.0)

    @field_validator("started_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("started_at must be timezone-aware (UTC)")
        return v.astimezone(UTC)


class DeliveryRecord(CFModel):
    """The full outcome of trying to deliver one envelope to one subscription."""

    id: str = Field(
        default_factory=lambda: f"del_{uuid.uuid4().hex[:16]}",
        min_length=1,
        max_length=64,
    )
    subscription_id: str
    event_id: str
    status: DeliveryStatus = DeliveryStatus.PENDING
    attempts: list[DeliveryAttempt] = Field(default_factory=list)
    # Populated when the worker gives up. Free-form so operators can
    # correlate DLQ rows with envelope payloads.
    payload: dict[str, Any] | None = None



__all__ = [
    "DeliveryAttempt",
    "DeliveryRecord",
    "DeliveryStatus",
    "Subscription",
]