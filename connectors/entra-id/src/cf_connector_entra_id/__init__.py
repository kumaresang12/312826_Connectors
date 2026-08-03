"""Microsoft Entra ID connector package.

Exposes :class:`EntraIdConnector` (the 9-method canonical contract impl) and
the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:entra-id`` points at ``EntraIdConnector`` so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_entra_id.connector import (
    POISON_MARKER,
    EntraIdConnector,
    HTTPClient,
    HTTPResponse,
)

__all__ = [
    "POISON_MARKER",
    "EntraIdConnector",
    "HTTPClient",
    "HTTPResponse",
]
