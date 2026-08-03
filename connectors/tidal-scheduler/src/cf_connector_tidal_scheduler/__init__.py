"""Tidal job-scheduler connector package.

Exposes :class:`TidalSchedulerConnector` (the 9-method canonical contract impl)
and the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:tidal-scheduler`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_tidal_scheduler.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    TidalSchedulerConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "TidalSchedulerConnector",
]
