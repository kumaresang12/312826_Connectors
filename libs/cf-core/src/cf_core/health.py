"""Health probe result."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from cf_core._base import CFModel


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


class HealthReport(CFModel):
    """Result of ConnectorPlugin.health().

    Must be fast (sub-second) and side-effect-free — no writes, no
    resource creation. The runtime uses this both for readiness gating
    of new runs and for background monitoring of live connections.
    """

    status: HealthStatus
    message: str = Field(default="", max_length=1000)
    # Latency of the probe itself, in milliseconds. Optional so a plugin
    # that can't measure it truthfully can omit it.
    probe_latency_ms: float | None = Field(default=None, ge=0)
    # Small, opaque diagnostic bag. Keep it flat; do not shove logs in.
    details: dict[str, str] = Field(default_factory=dict)
