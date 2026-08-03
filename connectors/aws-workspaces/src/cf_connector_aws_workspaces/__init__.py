"""AWS WorkSpaces (VDI) connector package.

Exposes :class:`AwsWorkspacesConnector` (the 9-method canonical contract impl)
and the injectable AWS backend types used by its tests. The entry point
``connector_framework.plugins:aws-workspaces`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_aws_workspaces.connector import (
    POISON_MARKER,
    AwsCredentials,
    AwsError,
    AwsWorkspacesBackend,
    AwsWorkspacesConnector,
    PowerActionResult,
    WorkspacePage,
)

__all__ = [
    "POISON_MARKER",
    "AwsCredentials",
    "AwsError",
    "AwsWorkspacesBackend",
    "AwsWorkspacesConnector",
    "PowerActionResult",
    "WorkspacePage",
]
