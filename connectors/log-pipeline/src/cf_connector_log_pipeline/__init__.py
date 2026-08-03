"""Log / event pipeline connector package.

Exposes :class:`LogPipelineConnector` (the 9-method canonical contract impl) and
the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:log-pipeline`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_log_pipeline.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    LogPipelineConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "LogPipelineConnector",
]
