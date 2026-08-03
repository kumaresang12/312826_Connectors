"""SAP (OData) connector package.

Exposes :class:`SapConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:sap`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_sap.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    SapConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SapConnector",
]
