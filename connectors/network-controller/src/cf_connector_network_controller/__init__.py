"""Network management / controller connector package.

Exposes :class:`NetworkControllerConnector` (the 9-method canonical contract
impl) and the injectable HTTP transport types used by its tests. The entry
point ``connector_framework.plugins:network-controller`` points at the connector
so the runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_network_controller.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    NetworkControllerConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "NetworkControllerConnector",
]
