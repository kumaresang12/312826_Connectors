"""Confluence connector package.

Exposes :class:`ConfluenceConnector` (the 9-method canonical contract impl)
and the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:confluence`` points at ``ConfluenceConnector``
so the runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_confluence.connector import (
    POISON_MARKER,
    ConfluenceConnector,
    HTTPClient,
    HTTPResponse,
)

__all__ = [
    "POISON_MARKER",
    "ConfluenceConnector",
    "HTTPClient",
    "HTTPResponse",
]
