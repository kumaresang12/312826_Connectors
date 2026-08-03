"""Genesys Cloud CX (Platform API) connector package.

Exposes :class:`GenesysConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:genesys`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_genesys.connector import (
    POISON_MARKER,
    GenesysConnector,
    HTTPClient,
    HTTPResponse,
)

__all__ = [
    "POISON_MARKER",
    "GenesysConnector",
    "HTTPClient",
    "HTTPResponse",
]
