"""Verdict / hit / action models for the DLP scanner.

The scanner returns a ``ScanVerdict`` describing what it found and
what the caller should do about it. All three types are pydantic
models so they serialize cleanly across the ``services/dlp`` HTTP
boundary without a second DTO layer.

Design notes
------------
* ``ScanHit`` is deliberately structural rather than free-form: it
  names the *rule* that fired, the *data class* it maps to, the
  *span* in the payload, and a redaction *replacement*. That lets an
  audit sink render human-readable rows without re-parsing text.
* ``Action`` is the *decision* the caller must honour; the profile
  (see :mod:`cf_dlp.profiles`) resolves per-tenant which action a
  given data class triggers. Scanners do not encode policy -- they
  encode discovery.
* Spans are half-open ``[start, end)`` in Python string index space,
  matching :mod:`re` conventions, so :func:`cf_dlp.redaction.redact`
  can slice safely.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from cf_core._base import CFModel
from cf_core.residency import DataClass


class Action(StrEnum):
    """What the caller should do with the payload.

    * ``ALLOW`` -- no hit, or the profile classified the hit as safe.
    * ``REDACT`` -- there are hits; the caller must ship the
      redacted variant instead of the original payload.
    * ``REFUSE`` -- there are hits the profile classifies as
      unshippable; the caller must reject the request entirely.
    """

    ALLOW = "allow"
    REDACT = "redact"
    REFUSE = "refuse"


class ScanHit(CFModel):
    """A single rule match inside a scanned payload.

    ``rule`` is a stable identifier (``"us_ssn"``, ``"email"``, ...)
    so dashboards and audit trails can group by it. ``data_class``
    is the sensitivity bucket the rule maps to -- the profile keys
    off this, not off ``rule``, so tenants can be strict about PII
    without listing every rule name.
    """

    rule: str = Field(description="Stable rule identifier, e.g. 'us_ssn'.")
    data_class: DataClass = Field(description="Sensitivity bucket this hit maps to.")
    start: int = Field(ge=0, description="Byte-agnostic start index in the scanned text.")
    end: int = Field(ge=0, description="Half-open end index; end > start.")
    sample: str = Field(
        default="",
        description=(
            "Short, already-partially-masked excerpt suitable for audit "
            "logs. Never the raw match -- avoid leaking PII into logs."
        ),
    )
    replacement: str = Field(
        default="[REDACTED]",
        description="What redact() should substitute in place of the span.",
    )


class ScanVerdict(CFModel):
    """The scanner's overall answer for a single payload.

    ``action`` is authoritative: the caller does not need to look at
    ``hits`` to decide whether to ship the payload. ``redacted``
    contains the safe variant to ship when ``action == REDACT``; it
    equals the input when ``action == ALLOW`` and is empty when
    ``action == REFUSE`` (no shippable payload exists).

    ``data_classes`` lists every distinct :class:`DataClass` that
    appeared in the hit set -- useful for the audit row and for the
    ``cf_dlp_hits_total{data_class,...}`` counter.
    """

    action: Action
    hits: tuple[ScanHit, ...] = Field(default_factory=tuple)
    data_classes: frozenset[DataClass] = Field(default_factory=frozenset)
    redacted: str = Field(default="")
    reason: str = Field(
        default="",
        description=(
            "Short human-readable summary for audit logs. Populated on "
            "REDACT / REFUSE; empty on ALLOW."
        ),
    )

    @property
    def clean(self) -> bool:
        """Convenience: True iff no hits fired."""
        return not self.hits


__all__ = ["Action", "ScanHit", "ScanVerdict"]
