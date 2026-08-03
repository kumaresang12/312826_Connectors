"""AWS Compute (EC2 + EventBridge) connector package.

Exposes :class:`AwsComputeConnector` (the 9-method canonical contract impl)
and the injectable backend types used by its tests. The entry point
``connector_framework.plugins:aws-compute`` points at ``AwsComputeConnector``
so the runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_aws_compute.connector import (
    POISON_MARKER,
    AwsComputeBackend,
    AwsComputeConnector,
    AwsCredentials,
    AwsError,
    InstancePage,
    PutEventsResult,
    RulePage,
)

__all__ = [
    "POISON_MARKER",
    "AwsComputeBackend",
    "AwsComputeConnector",
    "AwsCredentials",
    "AwsError",
    "InstancePage",
    "PutEventsResult",
    "RulePage",
]
