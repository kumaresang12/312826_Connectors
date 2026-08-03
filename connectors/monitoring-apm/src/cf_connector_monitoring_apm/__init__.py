"""Monitoring / APM connector package.

Exposes :class:`MonitoringApmConnector` (the 9-method canonical contract impl)
and the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:monitoring-apm`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_monitoring_apm.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    MonitoringApmConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "MonitoringApmConnector",
]
