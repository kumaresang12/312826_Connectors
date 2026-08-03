"""Terraform / IaC connector package.

Exposes :class:`TerraformConnector` (the 9-method canonical contract impl) and
the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:terraform`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_terraform.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    TerraformConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "TerraformConnector",
]
