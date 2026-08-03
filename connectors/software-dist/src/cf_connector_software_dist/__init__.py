"""Software distribution / imaging connector package.

Exposes :class:`SoftwareDistConnector` (the 9-method canonical contract impl)
and the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:software-dist`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_software_dist.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    SoftwareDistConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SoftwareDistConnector",
]
