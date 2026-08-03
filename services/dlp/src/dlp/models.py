"""Wire models for the DLP service.

These are the on-the-wire request/response envelopes used by
``POST /v1/scan``. They are *not* re-exports of the ``cf-dlp``
in-process models -- the wire model carries only fields we want to
freeze into the contract (e.g. ``profile`` is a name, not the whole
:class:`DlpProfile` object).
"""

from __future__ import annotations

from pydantic import Field

from cf_core._base import CFModel
from cf_core.residency import DataClass
from cf_dlp import Action, ScanHit


class ScanRequest(CFModel):
    """Body of ``POST /v1/scan``."""

    tenant: str | None = Field(
        default=None,
        description="Tenant id -- selects the per-tenant DLP profile if the app has one wired.",
    )
    payload: str = Field(description="Text to scan. Empty is legal (returns ALLOW).")
    declared: frozenset[DataClass] = Field(
        default_factory=frozenset,
        description="Data classes the caller already knows apply to the payload (e.g. from an ingestion label).",
    )
    profile: str | None = Field(
        default=None,
        description="Named profile override -- falls back to the tenant's default, then the app default.",
    )


class ScanResponse(CFModel):
    """Response of ``POST /v1/scan``.

    Mirrors :class:`cf_dlp.ScanVerdict` but adds two provenance
    fields (``profile_used``, ``tenant``) so audit consumers do not
    need to correlate the response back to the request.
    """

    action: Action
    hits: tuple[ScanHit, ...] = Field(default_factory=tuple)
    data_classes: frozenset[DataClass] = Field(default_factory=frozenset)
    redacted: str = Field(default="")
    reason: str = Field(default="")
    profile_used: str
    tenant: str | None = None


__all__ = ["ScanRequest", "ScanResponse"]
