"""Slack connector package.

Exposes :class:`SlackConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:slack`` points at ``SlackConnector`` so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_slack.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    SlackConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SlackConnector",
]
