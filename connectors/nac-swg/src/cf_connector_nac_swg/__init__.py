"""NAC / secure web gateway connector package.

Exposes :class:`NacSwgConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:nac-swg`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_nac_swg.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    NacSwgConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "NacSwgConnector",
]
