"""ServiceNow connector package.

Exposes :class:`ServiceNowConnector` (the 9-method canonical contract
impl) and the injectable HTTP transport types used by its tests. The
entry point ``connector_framework.plugins:servicenow`` points at
``ServiceNowConnector`` so the runtime worker's plugin loader discovers
it at boot.
"""

from __future__ import annotations

from cf_connector_servicenow.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    ServiceNowConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "ServiceNowConnector",
]
