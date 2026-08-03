"""Typed errors the runtime and northbound planes raise on DLP hits.

Callers should catch :class:`DlpError` in general handlers and the
specific subclasses when they want to distinguish policy refusals
from residency violations.
"""

from __future__ import annotations

from cf_core.residency import DataClass


class DlpError(Exception):
    """Base class for every DLP-driven refusal."""


class DlpRefusedError(DlpError):
    """The DLP profile refused to let the payload cross a boundary.

    Carries the hit summary so audit sinks can render a meaningful
    row without re-scanning.
    """

    def __init__(self, reason: str, *, data_classes: frozenset[DataClass]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.data_classes = data_classes


class ResidencyViolationError(DlpError):
    """A run cannot be placed onto any residency-compliant pool.

    Raised by the scheduler when
    :attr:`cf_core.residency.ResidencyPolicy.egress_pools` does not
    intersect any known runtime pool for the tenant's region.
    """

    def __init__(
        self,
        *,
        tenant: str,
        connector: str,
        wanted: tuple[str, ...],
        available: tuple[str, ...],
    ) -> None:
        msg = (
            f"residency violation: tenant={tenant} connector={connector} "
            f"wanted_pools={wanted!r} available_pools={available!r}"
        )
        super().__init__(msg)
        self.tenant = tenant
        self.connector = connector
        self.wanted = wanted
        self.available = available


__all__ = ["DlpError", "DlpRefusedError", "ResidencyViolationError"]
