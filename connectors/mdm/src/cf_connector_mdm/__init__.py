"""MDM (Mobile Device Management) connector package.

Exposes :class:`MdmConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:mdm`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_mdm.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    MdmConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "MdmConnector",
]
