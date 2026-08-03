"""JD Edwards EnterpriseOne (AIS) connector package.

Exposes :class:`JdeConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:jde`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_jde.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    JdeConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "JdeConnector",
]
