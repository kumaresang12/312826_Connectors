"""Microsoft Teams connector package.

Exposes :class:`MicrosoftTeamsConnector` (the 9-method canonical contract impl)
and the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:microsoft-teams`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_microsoft_teams.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    MicrosoftTeamsConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "MicrosoftTeamsConnector",
]
