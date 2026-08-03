"""Firewall / secure-access connector package.

Exposes :class:`FirewallConnector` (the 9-method canonical contract impl) and
the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:firewall`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_firewall.connector import (
    POISON_MARKER,
    FirewallConnector,
    HTTPClient,
    HTTPResponse,
)

__all__ = [
    "POISON_MARKER",
    "FirewallConnector",
    "HTTPClient",
    "HTTPResponse",
]
