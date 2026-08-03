"""Residency policy and data-class enums.

Introduced by the reconciliation commit that aligned the framework with
``docs/connectors-requirement/connector_build_requirements.md`` §0
"Residency". A connector package declares which egress pools it may use
and which sensitivity classes its data carries; the runtime scheduler
and the P-16 DLP subsystem (delivered in Phase 12) consume this block
to pin GxP / PRC / PHI workloads to residency-compliant pools and to
block cross-border data movement.

Everything here is optional metadata with sane defaults — connectors
authored before this commit continue to load unchanged.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from cf_core._base import CFModel


class DataClass(StrEnum):
    """Sensitivity class attached to a connector's data.

    The upper four values are drawn from the requirements doc's residency
    matrix. ``public`` and ``internal`` are the low-sensitivity defaults;
    everything from ``confidential`` onwards triggers stricter routing.
    """

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"
    PII = "pii"
    PHI = "phi"
    GXP = "gxp"


class ResidencyPolicy(CFModel):
    """Egress-pool and data-class pinning for a connector package.

    - ``data_classes`` labels the sensitivity of records the connector
      moves. Empty means "no classified data" (still runs, but the DLP
      scanner is not required to inspect its outputs).
    - ``egress_pools`` names the residency-pinned runtime pools the
      connector is allowed to schedule on (e.g. ``"eu-west-1"``,
      ``"cn-north-1"``). Empty means "any pool".
    - ``cross_border_block`` when true tells P-16 to refuse any egress
      that would leave the pool's region — used for GxP / PRC flows.
    """

    data_classes: frozenset[DataClass] = Field(default_factory=frozenset)
    egress_pools: tuple[str, ...] = Field(default_factory=tuple)
    cross_border_block: bool = False
