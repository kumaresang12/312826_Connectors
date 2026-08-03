"""Microsoft Intune (Endpoint) connector package.

Exposes :class:`IntuneConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:intune`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_intune.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    IntuneConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "IntuneConnector",
]
