"""SharePoint connector package.

Exposes :class:`SharePointConnector` (the 9-method canonical contract
impl) and the injectable HTTP transport types used by its tests. The
entry point ``connector_framework.plugins:sharepoint`` points at
``SharePointConnector`` so the runtime worker's plugin loader discovers
it at boot.
"""

from __future__ import annotations

from cf_connector_sharepoint.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    SharePointConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SharePointConnector",
]
