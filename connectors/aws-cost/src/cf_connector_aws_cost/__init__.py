"""AWS Cost & Billing (Cost Explorer) connector package.

Exposes :class:`AwsCostConnector` (the 9-method canonical contract impl) and
the injectable AWS backend types used by its tests. The entry point
``connector_framework.plugins:aws-cost`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_aws_cost.connector import (
    POISON_MARKER,
    AwsCostBackend,
    AwsCostConnector,
    AwsCredentials,
    AwsError,
    CostPage,
)

__all__ = [
    "POISON_MARKER",
    "AwsCostBackend",
    "AwsCostConnector",
    "AwsCredentials",
    "AwsError",
    "CostPage",
]
