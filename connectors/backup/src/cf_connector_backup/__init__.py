"""Backup / Data-Protection connector package.

Exposes :class:`BackupConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:backup`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_backup.connector import (
    POISON_MARKER,
    BackupConnector,
    HTTPClient,
    HTTPResponse,
)

__all__ = [
    "POISON_MARKER",
    "BackupConnector",
    "HTTPClient",
    "HTTPResponse",
]
